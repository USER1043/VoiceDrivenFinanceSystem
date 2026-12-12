"""Read the narration of a bank statement line: who was paid, and the UPI reference.

Indian banks write UPI payments in slightly different shapes, for example:

    UPI/DR/412345678901/SWIGGY/YESB/swiggy@yespay/Payment        (SBI, Axis)
    UPI-SWIGGY LIMITED-SWIGGY@YESPAY-YESB0YESUPI-412345678901-PAY  (HDFC)
    UPI/412345678901/Payment from Ph/rameshk@ybl/AXIS BANK       (ICICI)
    UPI/P2M/412345678901/ZOMATO/...                              (Axis)

Rather than one pattern per bank, the narration is split on its separator and each part is
classified: a 12-digit number is the UPI reference (RRN), a part with "@" is the VPA, IFSC
codes and bank names are skipped, and the first remaining part that reads like a name is the
merchant or person.
"""

import re
import string
from dataclasses import dataclass
from typing import Literal

Channel = Literal["upi", "neft", "imps", "rtgs", "card", "atm", "other"]

_IFSC = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
_RRN = re.compile(r"^\d{12}$")
_LONG_NUMBER = re.compile(r"^[\dX*]{6,}$")
_NOISE = {
    "upi",
    "dr",
    "cr",
    "p2a",
    "p2m",
    "p2p",
    "pay",
    "payment",
    "paid",
    "sent",
    "upi intent",
    "collect",
    "payment from ph",
    "payment fr",
    "pay to",
    "paytm",
    "na",
    "neft",
    "imps",
    "rtgs",
    "mmt",
    "inb",
    "trf",
    "transfer",
    "to",
    "by",
    "from",
    "pos",
    "ecom",
    "txn",
    "ref",
    "rev",
    "mob",
    "ib",
    "bil",
    "onl",
    "vps",
    "ach",
    "nach",
    "upi lite",
}
_BANK_WORDS = re.compile(
    r"\b(bank|bnk|banking|state bank|sbin|hdfc|icici|axis|kotak|yes bank|yesb|paytm payments|"
    r"airtel payments|indusind|idfc|federal|canara|pnb|bob|union bank|ubi|iob|boi)\b",
    re.IGNORECASE,
)
_SUFFIXES = re.compile(
    r"\s+(private limited|pvt\.? ltd\.?|pvt|limited|ltd\.?|limi|lim|llp|india)$", re.IGNORECASE
)
_CARD_MASK = re.compile(r"\b\d{4,6}[X*]{4,}\d{0,4}\b", re.IGNORECASE)


@dataclass(frozen=True)
class Narration:
    channel: Channel
    merchant: str | None  # cleaned, title case
    reference: str | None  # UPI RRN or other bank reference
    vpa: str | None
    is_cash_withdrawal: bool = False


def _channel(text: str) -> Channel:
    upper = text.upper()
    if re.search(r"^(REV[-/ ]?)?UPI|\bUPI[-/]", upper):
        return "upi"
    if re.search(r"\b(ATM|ATW|NWD|CASH WDL|CASH WITHDRAWAL|ATM WDL)\b", upper) or upper.startswith(
        ("ATW-", "NWD-")
    ):
        return "atm"
    if upper.startswith("NEFT") or "/NEFT/" in upper or " NEFT " in upper:
        return "neft"
    if upper.startswith(("IMPS", "MMT/IMPS")) or "IMPS" in upper[:12]:
        return "imps"
    if upper.startswith("RTGS"):
        return "rtgs"
    if upper.startswith(("POS", "ECOM", "PCD", "VPS", "IPS", "ME DC", "VIN")) or _CARD_MASK.search(
        upper
    ):
        return "card"
    return "other"


def clean_name(value: str) -> str | None:
    """'SWIGGY  LIMITED' -> 'Swiggy', 'ramesh.k' -> 'Ramesh K'."""
    text = re.sub(r"[._]+", " ", value)
    text = re.sub(r"[^A-Za-z0-9&' ]+", " ", text)
    text = " ".join(text.split())
    for _ in range(2):
        text = _SUFFIXES.sub("", text).strip()
    if len(re.sub(r"[^A-Za-z]", "", text)) < 2:
        return None
    return string.capwords(text.lower())[:120] or None


def _looks_like_name(part: str) -> bool:
    lowered = " ".join(part.lower().split())
    if not lowered or lowered in _NOISE or all(w in _NOISE for w in lowered.split()):
        return False
    if "@" in part or _IFSC.match(part.upper()) or _LONG_NUMBER.match(part.replace(" ", "")):
        return False
    if _BANK_WORDS.fullmatch(lowered) or re.fullmatch(r"[a-z ]*bank( ltd)?", lowered):
        return False
    letters = sum(ch.isalpha() for ch in part)
    return letters >= 2 and letters >= len(part.replace(" ", "")) / 2


def _vpa_name(vpa: str) -> str | None:
    local = vpa.split("@", 1)[0]
    if re.fullmatch(r"[\d.+-]+", local) or len(local) < 3:
        return None  # a phone number, not a name
    local = re.sub(r"\d{4,}", "", local)
    return clean_name(local)


def read_narration(text: str) -> Narration:
    raw = " ".join(text.split())
    channel = _channel(raw)
    body = re.sub(r"^(REV[-/ ]?)", "", raw, flags=re.IGNORECASE)
    if channel == "upi" and (start := re.search(r"\bUPI[-/]", body, re.IGNORECASE)):
        body = body[start.start() :]  # "TO TRANSFER-UPI/DR/..." (SBI)
    if channel == "atm":
        ref = next(iter(re.findall(r"\b\d{12}\b", body)), None)
        return Narration("atm", "ATM cash withdrawal", ref, None, is_cash_withdrawal=True)

    if channel == "card":
        cleaned = _CARD_MASK.sub(" ", body)
        cleaned = re.sub(
            r"^(POS|ECOM|PCD|VPS|IPS|ME DC|VIN)[\s/:-]*(PUR|PURCHASE)?",
            "",
            cleaned,
            flags=re.IGNORECASE,
        )
        parts = [p.strip() for p in re.split(r"[/:]| - ", cleaned) if p.strip()]
        card_name = next((clean_name(p) for p in parts if _looks_like_name(p)), None)
        return Narration("card", card_name, None, None)

    # Split on the separator that follows the channel word, e.g. "UPI/" or "UPI-".
    sep_match = re.search(r"(?:UPI|NEFT|IMPS|RTGS|MMT)\s*([/\-:])", body, re.IGNORECASE)
    fallback_sep = "/" if body.count("/") >= body.count("-") else "-"
    sep = sep_match.group(1) if sep_match else fallback_sep
    parts = [p.strip() for p in body.split(sep) if p.strip()]

    reference = next((p for p in parts if _RRN.match(p)), None)
    if reference is None and channel in ("neft", "imps", "rtgs"):
        reference = next(
            (
                p
                for p in parts
                if re.fullmatch(r"[A-Z0-9]{10,22}", p) and any(c.isdigit() for c in p)
            ),
            None,
        )
    vpa = next((p.lower() for p in parts if re.fullmatch(r"[\w.\-+]+@[\w.\-]+", p)), None)
    name: str | None = None
    for part in parts:
        if part == reference:
            continue
        if _looks_like_name(part):
            name = clean_name(part)
            if name:
                break
    if name is None and vpa:
        name = _vpa_name(vpa)
    if name is None and channel == "other":
        name = clean_name(raw) if _looks_like_name(raw) else None
    return Narration(channel, name, reference, vpa)
