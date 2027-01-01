"""Receipt photo -> vision model (HTTP mocked) -> confirm card -> transaction."""

import base64
import json
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from sqlalchemy import func, select

from app.config import get_settings
from app.models import PendingAction, Transaction
from app.nlu import llm
from tests.conftest import make_settings
from tests.helpers import account_id, category_id

JPEG = b"\xff\xd8\xff\xe0" + b"photo" * 20
DMART = {
    "readable": True,
    "amount": "1,284.50",
    "currency": "INR",
    "kind": "expense",
    "merchant": "DMart",
    "category": "Groceries",
    "account": "Card",
    "date": "",
    "items": "milk, atta, soap",
}


@pytest.fixture
def vision(monkeypatch, client):
    """Both providers configured; each answers from `replies` (a dict, or an HTTP status)."""
    replies: dict[str, object] = {"groq": DMART, "gemini": DMART}
    seen: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        name = "groq" if "groq" in request.url.host else "gemini"
        seen.append((name, json.loads(request.content)))
        reply = replies[name]
        if isinstance(reply, int):
            return httpx.Response(reply, json={})
        if isinstance(reply, bytes):
            return httpx.Response(200, content=reply)
        call = {"function": {"name": "record_receipt", "arguments": json.dumps(reply)}}
        return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [call]}}]})

    real = httpx.Client
    monkeypatch.setattr(
        llm.httpx,
        "Client",
        lambda **kw: real(**{**kw, "transport": httpx.MockTransport(handler)}),
    )
    client.app.dependency_overrides[get_settings] = lambda: make_settings(
        groq_api_key="g", gemini_api_key="k"
    )
    return replies, seen


def _scan(client, data=JPEG):
    return client.post("/api/receipts", files={"photo": ("r.jpg", data, "image/jpeg")})


def test_receipt_is_proposed_then_confirmed(client, seeded, vision):
    _, seen = vision
    assert client.get("/api/voice/status").json()["receipts"] is True
    out = _scan(client).json()
    assert (out["status"], out["parser"]) == ("proposal", "groq")
    assert out["message"].startswith("₹1,284.50 for Groceries at DMart, paid by Card, today")
    data = out["action"]["data"]
    assert data["category_id"] == category_id(seeded, "Groceries")
    assert data["account_id"] == account_id(seeded, "Card")
    assert seeded.scalar(select(func.count()).select_from(Transaction)) == 0

    saved = client.post(f"/api/pending-actions/{out['action']['id']}/confirm")
    assert saved.status_code == 200, saved.text
    txn = saved.json()["transaction"]
    assert (txn["amount_paise"], txn["source"]) == (128450, "receipt")
    assert (txn["merchant"], txn["note"]) == ("DMart", "milk, atta, soap")

    name, body = seen[0]
    url = body["messages"][1]["content"][0]["image_url"]["url"]
    assert url == "data:image/jpeg;base64," + base64.b64encode(JPEG).decode()
    assert (name, body["model"], body["reasoning_effort"]) == ("groq", "qwen/qwen3.8-27b", "none")


def test_photo_is_not_stored(client, seeded, vision):
    _scan(client)
    action = seeded.scalar(select(PendingAction))
    assert action.source_text == "Receipt photo"
    assert "base64" not in json.dumps(action.payload)


def test_falls_back_to_gemini(client, seeded, vision):
    replies, seen = vision
    replies["groq"] = 429
    assert _scan(client).json()["parser"] == "gemini"
    assert "reasoning_effort" not in seen[1][1]


def test_all_readers_down(client, seeded, vision):
    replies, _ = vision
    replies.update(groq=500, gemini=500)
    response = _scan(client)
    assert response.status_code == 502
    assert "by hand" in response.json()["detail"]


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"readable": False}, "couldn't read a total"),
        ({"amount": ""}, "couldn't read a total"),
        ({"amount": "0"}, "couldn't read a total"),
        ({"amount": "NaN"}, "couldn't read a total"),
        ({"currency": "USD"}, "USD"),
    ],
)
def test_unusable_receipts_propose_nothing(client, seeded, vision, change, says):
    replies, _ = vision
    replies["groq"] = DMART | change
    out = _scan(client).json()
    assert (out["status"], out["action"]) == ("unsupported", None)
    assert says in out["message"]


def test_received_payment_screenshot_is_income(client, seeded, vision):
    replies, _ = vision
    replies["groq"] = DMART | {"kind": "income", "category": "", "merchant": "Ravi", "items": ""}
    data = _scan(client).json()["action"]["data"]
    assert (data["kind"], data["category_id"], data["note"]) == ("income", None, None)


def test_rejects_other_files(client, seeded, vision):
    assert _scan(client, b"%PDF-1.7 not a picture").status_code == 422
    assert _scan(client, JPEG + b"x" * (4 * 1024 * 1024)).status_code == 413
    assert vision[1] == []  # nothing was sent anywhere


def test_off_without_keys(client, seeded):
    assert client.get("/api/voice/status").json()["receipts"] is False
    assert _scan(client).status_code == 503


# ---------- Awkward replies from the model ----------


def _data(client, vision, **change):
    vision[0]["groq"] = DMART | change
    response = _scan(client)
    assert response.status_code == 200, response.text
    return response.json()["action"]["data"]


@pytest.mark.parametrize(
    ("amount", "paise"),
    [("500/-", 50000), ("Rs. 1,28,450.00", 12845000), (450.5, 45050), ("₹ 99", 9900)],
)
def test_amount_styles(client, seeded, vision, amount, paise):
    assert _data(client, vision, amount=amount)["amount_paise"] == paise


@pytest.mark.parametrize(
    "change",
    [
        {"amount": "-450"},
        {"amount": "1e999999"},
        {"amount": "1e400000"},
        {"amount": "Infinity"},
        {"amount": "99999999999999"},
        {"amount": ["12", "50"]},
        {"readable": "false"},
    ],
)
def test_impossible_totals_are_not_proposed(client, seeded, vision, change):
    vision[0]["groq"] = DMART | change
    out = _scan(client)
    assert (out.status_code, out.json()["status"]) == (200, "unsupported")


def test_empty_reply_is_not_proposed(client, seeded, vision):
    vision[0]["groq"] = {}
    assert _scan(client).json()["status"] == "unsupported"


@pytest.mark.parametrize("currency", ["Rupees", "Rs.", "N/A", "", None, "inr", "₹"])
def test_rupees_by_any_name(client, seeded, vision, currency):
    assert _data(client, vision, currency=currency)["amount_paise"] == 128450


@pytest.mark.parametrize("currency", ["$", "EUR", "aed", "US$"])
def test_other_currencies_are_refused(client, seeded, vision, currency):
    vision[0]["groq"] = DMART | {"currency": currency}
    assert "rupee" in _scan(client).json()["message"]


def test_placeholder_words_mean_empty(client, seeded, vision):
    data = _data(client, vision, merchant="N/A", items="null", account="none", category="unknown")
    assert (data["merchant"], data["note"], data["category_id"]) == (None, None, None)
    assert data["account_id"] == account_id(seeded, "UPI")  # the default


@pytest.mark.parametrize(
    ("merchant", "stored"),
    [
        ("D\x00Mart", "DMart"),
        ("D\ud800Mart", "DMart"),
        (" D\n  Mart ", "D Mart"),
        ("दुकान", "दुकान"),
        ("x" * 5000, "x" * 120),
    ],
    ids=["nul", "surrogate", "newline", "hindi", "long"],
)
def test_odd_text_survives_saving(client, seeded, vision, merchant, stored):
    vision[0]["groq"] = DMART | {"merchant": merchant, "items": "a\x00b\n" + "y" * 5000}
    out = _scan(client).json()
    saved = client.post(f"/api/pending-actions/{out['action']['id']}/confirm")
    assert saved.status_code == 200, saved.text
    assert saved.json()["transaction"]["merchant"] == stored
    assert len(saved.json()["transaction"]["note"]) <= 200


@pytest.mark.parametrize("style", ["%Y-%m-%d", "%d/%m/%Y", "%d-%m-%y", "%d.%m.%Y"])
def test_date_styles_read_day_first(client, seeded, vision, style):
    day = date.today() - timedelta(days=40)
    occurred = _data(client, vision, date=day.strftime(style))["occurred_at"]
    assert occurred.startswith(day.isoformat())


@pytest.mark.parametrize("given", ["2099-01-01", "99/99/2026", "yesterday?", "0000-00-00"])
def test_impossible_dates_mean_today(client, seeded, vision, given):
    occurred = datetime.fromisoformat(_data(client, vision, date=given)["occurred_at"])
    assert abs(occurred - datetime.now(UTC)) < timedelta(minutes=1)


def test_names_that_do_not_fit_are_left_out(client, seeded, vision):
    assert _data(client, vision, category="Zorblax")["category_id"] is None
    assert _data(client, vision, category="Salary")["category_id"] is None  # income only


@pytest.mark.parametrize("body", [b"", b"not json", b"[]", b'{"choices": []}'])
def test_broken_provider_reply_falls_back(client, seeded, vision, body):
    vision[0]["groq"] = body
    assert _scan(client).json()["parser"] == "gemini"


# ---------- Files, people and quotas ----------


@pytest.mark.parametrize(
    ("head", "mime"),
    [(b"\x89PNG\r\n\x1a\n", "image/png"), (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp")],
)
def test_screenshot_formats(client, seeded, vision, head, mime):
    # Labelled as JPEG by the browser; the real type comes from the bytes.
    assert _scan(client, head + b"x" * 50).status_code == 200
    url = vision[1][0][1]["messages"][1]["content"][0]["image_url"]["url"]
    assert url.startswith(f"data:{mime};base64,")


def test_empty_upload(client, seeded, vision):
    assert _scan(client, b"").status_code == 422


def test_needs_sign_in(client, seeded, accounts_mode):
    accounts_mode(groq_api_key="g")
    assert _scan(client).status_code == 401


def test_shares_the_command_quota(client, seeded, vision):
    client.app.dependency_overrides[get_settings] = lambda: make_settings(
        groq_api_key="g", commands_per_10_minutes=2
    )
    assert [_scan(client).status_code for _ in range(3)] == [200, 200, 429]
    assert len(vision[1]) == 2


def test_receipt_contents_stay_out_of_the_logs(client, seeded, vision, caplog):
    caplog.set_level("DEBUG", logger="app")
    _scan(client)
    vision[0]["groq"] = DMART | {"merchant": {"secret": "DMart"}}
    _scan(client)
    vision[0].update(groq=b"DMart 1284", gemini=500)
    assert _scan(client).status_code == 502
    assert "DMart" not in caplog.text and "1284" not in caplog.text


def test_bank_statement_matches_a_scanned_receipt(client, seeded, vision):
    data = _scan(client).json()["action"]
    txn = client.post(f"/api/pending-actions/{data['id']}/confirm").json()["transaction"]
    day = date.fromisoformat(txn["occurred_at"][:10])
    statement = (
        "Date,Narration,Withdrawal Amt.,Deposit Amt.,Closing Balance\n"
        f"{day:%d/%m/%y},UPI-DMART-dmart@ybl-UTIB0000123-412345678903-,1284.50,,1000\n"
    )
    preview = client.post(
        "/api/imports/preview",
        files={"file": ("s.csv", statement.encode(), "text/csv")},
        data={"account_id": str(account_id(seeded, "Card"))},
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["rows"][0]["match"]["transaction_id"] == txn["id"]
