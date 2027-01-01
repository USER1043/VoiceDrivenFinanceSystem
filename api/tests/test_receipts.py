"""Receipt photo -> vision model (HTTP mocked) -> confirm card -> transaction."""

import base64
import json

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
