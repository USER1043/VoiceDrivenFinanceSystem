"""Turn a bank or card statement file into dated debit/credit lines.

Supported: CSV/TSV/text exports, Excel (.xlsx and old .xls, including the HTML tables some
banks save as .xls), and text-based PDFs (scanned PDFs have no text to read). Column layouts
are recognised from the header row, so any bank whose export has a date, a description and
debit/credit (or amount) columns works without a per-bank parser.
"""

import csv
import io
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from typing import Literal

from app.money import MAX_AMOUNT_PAISE

Cell = str | int | float | date | datetime | None
Format = Literal["csv", "xlsx", "xls", "html", "pdf"]
MAX_LINES = 3000


class StatementError(ValueError):
    """The file can't be read as a statement; the message is shown to the user."""


@dataclass(frozen=True)
class StatementLine:
    row: int  # 1-based row (or text line) in the file, for the user to find it
    on: date
    kind: Literal["expense", "income"]
    amount_paise: int
    narration: str
    reference: str | None = None


@dataclass
class ParsedStatement:
    format: Format
    lines: list[StatementLine] = field(default_factory=list)
    skipped: int = 0  # rows that looked like transactions but couldn't be read


# ---------- values ----------

_MONTHS = {
    m: i
    for i, m in enumerate(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1
    )
}
_DATE_PATTERNS = [
    # 05/11/2026, 05-11-26, 05.11.2026 (Indian banks write the day first)
    (re.compile(r"^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2}|\d{4})$"), "dmy"),
    # 2026-11-05
    (re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$"), "ymd"),
    # 05-Nov-2026, 05 Nov 26, 05/Nov/2026, 5 November 2026
    (re.compile(r"^(\d{1,2})[\s/\-]?([A-Za-z]{3,9})[\s/\-,]*(\d{2}|\d{4})$"), "dMy"),
    # Nov 05, 2026
    (re.compile(r"^([A-Za-z]{3,9})\s+(\d{1,2}),?\s+(\d{4})$"), "Mdy"),
]
DATE_TOKEN = (
    r"(?:\d{1,2}[/\-.]\d{1,2}[/\-.](?:\d{4}|\d{2})|\d{4}-\d{1,2}-\d{1,2}|"
    r"\d{1,2}[\s/\-]?[A-Za-z]{3}[A-Za-z]{0,6}[\s/\-,]*(?:\d{4}|\d{2}))"
)


def _year(text: str) -> int:
    value = int(text)
    return value + 2000 if value < 100 else value


def parse_date(value: Cell) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    # "05/11/2026 10:42:01" or "2026-11-05T10:42" -> drop the time
    text = re.split(r"[ T](?=\d{1,2}:\d{2})", text)[0].strip()
    for pattern, order in _DATE_PATTERNS:
        match = pattern.match(text)
        if not match:
            continue
        a, b, c = match.groups()
        try:
            if order == "dmy":
                return date(_year(c), int(b), int(a))
            if order == "ymd":
                return date(int(a), int(b), int(c))
            month = _MONTHS.get((b if order == "dMy" else a)[:3].lower())
            if month is None:
                return None
            if order == "dMy":
                return date(_year(c), month, int(a))
            return date(int(c), month, int(b))
        except ValueError:
            return None
    return None


_AMOUNT = re.compile(r"^(-)?\(?(-)?(?:₹|rs\.?|inr)?\s*([\d,]*\d(?:\.\d{1,2})?)\)?\s*(cr|dr|c|d)?$")


def parse_amount(value: Cell) -> tuple[int, Literal["dr", "cr"] | None, bool] | None:
    """(paise, Dr/Cr marker, was negative). Blank, dash or zero-like text gives None."""
    if value is None or isinstance(value, date | datetime):
        return None
    if isinstance(value, int | float):
        number = Decimal(str(value))
        negative = number < 0
        paise = int((abs(number) * 100).to_integral_value())
        return (paise, None, negative) if paise else None
    text = value.strip().lower().replace(" ", "")
    text = text.replace("₹", "").replace("inr", "").replace("rs.", "")
    if not text or text in {"-", "--", "nil", "na"}:
        return None
    match = _AMOUNT.match(text)
    if not match:
        return None
    minus1, minus2, digits, marker = match.groups()
    negative = bool(
        minus1 or minus2 or (value.strip().startswith("(") and value.strip().endswith(")"))
    )
    try:
        paise = int((Decimal(digits.replace(",", "")) * 100).to_integral_value())
    except InvalidOperation:
        return None
    if paise == 0:
        return None
    side: Literal["dr", "cr"] | None = None
    if marker in ("cr", "c"):
        side = "cr"
    elif marker in ("dr", "d"):
        side = "dr"
    return paise, side, negative


def _text(value: Cell) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return " ".join(str(value).split())


def _plausible(day: date, today: date) -> bool:
    return date(2000, 1, 1) <= day <= today + timedelta(days=1)


# ---------- tabular files ----------


@dataclass
class _Columns:
    date: int
    narration: int
    debit: int | None = None
    credit: int | None = None
    amount: int | None = None
    side: int | None = None  # a "Dr/Cr" or "Type" column next to a single amount column
    reference: int | None = None


def _classify(header: str) -> str | None:
    h = " ".join(header.lower().replace("\n", " ").split())
    if not h:
        return None
    if "balance" in h or h in ("bal", "closing bal"):
        return "balance"
    if re.search(
        r"dr\s*/\s*cr|cr\s*/\s*dr|debit\s*/\s*credit|^type$|txn type|transaction type|"
        r"^cr/dr$",
        h,
    ):
        return "side"
    if "date" in h or h in ("dt", "tran dt", "txn dt") or h.endswith(" dt"):
        return "value_date" if "value" in h else "date"
    if re.search(r"withdrawal|debit|^dr\.?$|paid out|money out", h):
        return "debit"
    if re.search(r"deposit|credit|^cr\.?$|paid in|money in", h):
        return "credit"
    if re.search(r"chq|cheque|ref|utr|instrument", h):
        return "reference"
    if re.search(r"amount|amt", h):
        return "amount"
    if re.search(r"narration|description|particulars|remarks|details|merchant|transaction", h):
        return "narration"
    return None


def _find_columns(row: Sequence[Cell]) -> _Columns | None:
    found: dict[str, int] = {}
    value_date: int | None = None
    for index, cell in enumerate(row):
        kind = _classify(_text(cell))
        if kind == "value_date":
            value_date = index if value_date is None else value_date
        elif kind and kind not in found:
            found[kind] = index
    date_col = found.get("date", value_date)
    if date_col is None or "narration" not in found:
        return None
    if not ({"debit", "credit", "amount"} & found.keys()):
        return None
    return _Columns(
        date=date_col,
        narration=found["narration"],
        debit=found.get("debit"),
        credit=found.get("credit"),
        amount=found.get("amount") if not ({"debit", "credit"} & found.keys()) else None,
        side=found.get("side"),
        reference=found.get("reference"),
    )


def _cell(row: Sequence[Cell], index: int | None) -> Cell:
    if index is None or index >= len(row):
        return None
    return row[index]


def parse_grid(rows: Sequence[Sequence[Cell]], today: date) -> tuple[list[StatementLine], int]:
    header_at, columns = next(
        ((i, cols) for i, row in enumerate(rows[:80]) if (cols := _find_columns(row))),
        (None, None),
    )
    if columns is None or header_at is None:
        raise StatementError(
            "Couldn't find the statement's columns. The file needs a header row with a date, "
            "a description and debit/credit (or amount) columns."
        )
    body = rows[header_at + 1 :]
    # A single signed amount column: negative means money out. Without any negatives (card
    # statements), amounts are spending unless marked Cr.
    signed = columns.amount is not None and any(
        (parsed := parse_amount(_cell(r, columns.amount))) and parsed[2] for r in body
    )
    lines: list[StatementLine] = []
    skipped = 0
    for offset, row in enumerate(body, start=header_at + 2):
        narration = _text(_cell(row, columns.narration))
        on = parse_date(_cell(row, columns.date))
        debit = parse_amount(_cell(row, columns.debit))
        credit = parse_amount(_cell(row, columns.credit))
        amount = parse_amount(_cell(row, columns.amount))
        if on is None or not _plausible(on, today):
            has_money = debit or credit or amount
            if not has_money and narration and lines and not _text(_cell(row, columns.date)):
                # Description wrapped onto the next row.
                last = lines[-1]
                lines[-1] = replace(last, narration=f"{last.narration} {narration}"[:500])
            elif has_money and not re.search(
                r"balance|total", f"{narration} {_text(_cell(row, columns.date))}", re.I
            ):
                skipped += 1
            continue
        kind: Literal["expense", "income"]
        if debit and not credit:
            paise, kind = debit[0], "expense"
        elif credit and not debit:
            paise, kind = credit[0], "income"
        elif amount:
            paise = amount[0]
            side = _text(_cell(row, columns.side)).lower()
            if side.startswith(("cr", "c")) or amount[1] == "cr":
                kind = "income"
            elif side.startswith(("dr", "d")) or amount[1] == "dr":
                kind = "expense"
            elif signed:
                kind = "expense" if amount[2] else "income"
            else:
                kind = "expense"
        else:
            if debit and credit:
                skipped += 1
            continue
        if paise > MAX_AMOUNT_PAISE:
            skipped += 1
            continue
        reference = _text(_cell(row, columns.reference)) or None
        if reference and set(reference) <= {"0", "-", " "}:
            reference = None
        lines.append(
            StatementLine(
                row=offset,
                on=on,
                kind=kind,
                amount_paise=paise,
                narration=narration[:500] or "(no description)",
                reference=reference[:40] if reference else None,
            )
        )
    return lines, skipped


# ---------- PDF text ----------

_DATE_START = re.compile(rf"^\s*({DATE_TOKEN})\b\s*")
_MONEY = re.compile(
    r"(?<![\w.,/])(-?\d{1,3}(?:,\d{2,3})*(?:\.\d{2})|-?\d+\.\d{2})(\s*(?:cr|dr)\b)?", re.IGNORECASE
)
_CREDIT_WORDS = re.compile(
    r"\b(upi/cr|/cr/|neft cr|imps cr|by transfer|salary|refund|cashback|reversal|rev[-/]|"
    r"interest|credit|deposit|received)\b",
    re.IGNORECASE,
)


def parse_text(text_lines: Iterable[str], today: date) -> tuple[list[StatementLine], int]:
    """Lines of a text PDF. Each transaction starts with a date; the last two amounts on it are
    the transaction amount and the running balance, and the balance's change gives debit or
    credit when the statement doesn't say."""
    blocks: list[tuple[int, date, list[str]]] = []
    opening: int | None = None
    for number, line in enumerate(text_lines, start=1):
        if not line.strip():
            continue
        if opening is None and not blocks and re.search(r"opening\s+balance", line, re.I):
            money = _MONEY.findall(line)
            if money:
                parsed = parse_amount(money[-1][0])
                opening = parsed[0] if parsed else None
            continue
        match = _DATE_START.match(line)
        on = parse_date(match.group(1)) if match else None
        if match and on and _plausible(on, today):
            rest = line[match.end() :]
            second = _DATE_START.match(rest)  # value date column
            if second and parse_date(second.group(1)):
                rest = rest[second.end() :]
            blocks.append((number, on, [rest]))
        elif (
            blocks
            and len(blocks[-1][2]) < 4
            and not re.search(r"page \d|statement|balance|total|continued", line, re.I)
        ):
            blocks[-1][2].append(line)

    lines: list[StatementLine] = []
    skipped = 0
    previous_balance = opening
    for number, on, parts in blocks:
        money_parts = [
            (m, part_index) for part_index, part in enumerate(parts) for m in _MONEY.finditer(part)
        ]
        if not money_parts:
            skipped += 1
            continue
        values: list[tuple[int, Literal["dr", "cr"] | None]] = []
        for m, _ in money_parts:
            parsed = parse_amount(m.group(1) + (m.group(2) or "").strip())
            values.append((parsed[0], parsed[1]) if parsed else (0, None))
        narration = " ".join(_MONEY.sub(" ", p) for p in parts)
        narration = " ".join(narration.split())[:500] or "(no description)"

        balance: int | None = None
        side: Literal["dr", "cr"] | None = None
        if len(values) >= 3 and (values[-3][0] == 0 or values[-2][0] == 0):
            debit, credit = values[-3][0], values[-2][0]
            amount, side = (debit, "dr") if debit else (credit, "cr")
            balance = values[-1][0]
        elif len(values) >= 2:
            amount, side = values[-2]
            balance = values[-1][0]
        else:
            amount, side = values[0]
        if amount == 0 or amount > MAX_AMOUNT_PAISE:
            skipped += 1
            continue
        kind: Literal["expense", "income"]
        if side == "cr":
            kind = "income"
        elif side == "dr":
            kind = "expense"
        elif balance is not None and previous_balance is not None:
            if previous_balance + amount == balance:
                kind = "income"
            elif previous_balance - amount == balance:
                kind = "expense"
            else:
                kind = "income" if _CREDIT_WORDS.search(narration) else "expense"
        else:
            kind = "income" if _CREDIT_WORDS.search(narration) else "expense"
        if balance is not None:
            previous_balance = balance
        lines.append(StatementLine(number, on, kind, amount, narration))
    return lines, skipped


# ---------- file formats ----------


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", errors="replace")


def _csv_rows(text: str) -> list[list[Cell]]:
    sample = "\n".join(text.splitlines()[:50])
    try:
        dialect: type[csv.Dialect] | csv.Dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    return [list(row) for row in csv.reader(io.StringIO(text), dialect)]


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[Cell]] = []
        self._row: list[Cell] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._row is not None and self._cell is not None:
            self._row.append("".join(self._cell).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)


def _xlsx_rows(data: bytes) -> list[list[list[Cell]]]:
    from openpyxl import load_workbook

    book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        return [
            [list(row) for row in sheet.iter_rows(values_only=True)] for sheet in book.worksheets
        ]
    finally:
        book.close()


def _xls_rows(data: bytes) -> list[list[list[Cell]]]:
    import xlrd

    book = xlrd.open_workbook(file_contents=data)
    sheets: list[list[list[Cell]]] = []
    for sheet in book.sheets():
        rows: list[list[Cell]] = []
        for r in range(sheet.nrows):
            row: list[Cell] = []
            for c in range(sheet.ncols):
                cell = sheet.cell(r, c)
                if cell.ctype == xlrd.XL_CELL_DATE:
                    row.append(xlrd.xldate_as_datetime(cell.value, book.datemode))
                else:
                    row.append(cell.value)
            rows.append(row)
        sheets.append(rows)
    return sheets


def _pdf_lines(data: bytes, password: str | None) -> list[str]:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(password or ""):
            raise StatementError(
                "This PDF is password-protected. Enter the statement password (banks usually "
                "send it in the statement email) and try again."
                if not password
                else "That PDF password didn't work."
            )
        lines: list[str] = []
        for page in reader.pages:
            try:
                text = page.extract_text(extraction_mode="layout")
            except Exception:
                text = page.extract_text()
            lines.extend(text.splitlines())
        return lines
    except StatementError:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError) as exc:
        raise StatementError("Couldn't read this PDF.") from exc


def _first_sheet_with_columns(
    sheets: list[list[list[Cell]]], today: date
) -> tuple[list[StatementLine], int]:
    error: StatementError | None = None
    for rows in sheets:
        try:
            return parse_grid(rows, today)
        except StatementError as exc:
            error = exc
    raise error or StatementError("The spreadsheet is empty.")


def read_statement(
    data: bytes, filename: str, today: date, password: str | None = None
) -> ParsedStatement:
    if not data.strip():
        raise StatementError("The file is empty.")
    head = data[:8]
    name = filename.lower()
    fmt: Format
    try:
        if head.startswith(b"%PDF"):
            fmt = "pdf"
            lines, skipped = parse_text(_pdf_lines(data, password), today)
        elif head.startswith(b"PK\x03\x04"):
            fmt = "xlsx"
            lines, skipped = _first_sheet_with_columns(_xlsx_rows(data), today)
        elif head.startswith(b"\xd0\xcf\x11\xe0"):
            fmt = "xls"
            lines, skipped = _first_sheet_with_columns(_xls_rows(data), today)
        else:
            text = _decode(data)
            if re.search(r"<\s*(table|html)", text[:5000], re.IGNORECASE):
                fmt = "html"
                parser = _TableParser()
                parser.feed(text)
                lines, skipped = parse_grid(parser.rows, today)
            elif name.endswith(".pdf"):
                raise StatementError("Couldn't read this PDF.")
            else:
                fmt = "csv"
                lines, skipped = parse_grid(_csv_rows(text), today)
    except StatementError:
        raise
    except Exception as exc:
        raise StatementError("Couldn't read this file as a statement.") from exc
    if not lines:
        raise StatementError(
            "No transactions found in this file."
            + (
                " If it is a scanned PDF, download the statement as CSV or Excel instead."
                if fmt == "pdf"
                else ""
            )
        )
    if len(lines) > MAX_LINES:
        raise StatementError(f"That's more than {MAX_LINES} transactions; import a shorter period.")
    return ParsedStatement(format=fmt, lines=lines, skipped=skipped)
