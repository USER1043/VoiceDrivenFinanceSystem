"""Recurring bills, the daily reminder run and Web Push subscriptions (M4)."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app import push
from app.config import get_settings
from app.models import Cadence, PushSubscription, RecurringRule, Transaction, User
from app.services.recurring import following
from app.timeutil import next_monthly
from tests.conftest import OWNER, make_settings
from tests.helpers import account_id, category_id

TODAY = datetime.now(ZoneInfo("Asia/Kolkata")).date()
KEYS = {"vapid_public_key": "BPublic", "vapid_private_key": "private", "cron_secret": "s3cret"}


def _bill(client, seeded, **extra):
    body = {
        "name": "Rent",
        "amount_paise": 1500000,
        "category_id": category_id(seeded, "Rent"),
        "next_due_on": TODAY.isoformat(),
        **extra,
    }
    response = client.post("/api/recurring", json=body)
    assert response.status_code == 201, response.text
    return response.json()


# ---------- Scheduling ----------


@pytest.mark.parametrize(
    ("cadence", "due", "day", "expected"),
    [
        (Cadence.MONTHLY, date(2026, 1, 31), 31, date(2026, 2, 28)),
        (Cadence.MONTHLY, date(2026, 2, 28), 31, date(2026, 3, 31)),  # back to the 31st
        (Cadence.MONTHLY, date(2026, 12, 5), 5, date(2027, 1, 5)),
        (Cadence.WEEKLY, date(2026, 12, 12), None, date(2026, 12, 19)),
        (Cadence.YEARLY, date(2028, 2, 29), None, date(2029, 2, 28)),
    ],
)
def test_following_due_date(cadence, due, day, expected):
    rule = RecurringRule(cadence=cadence, next_due_on=due, day_of_month=day)
    assert following(rule) == expected


def test_next_monthly():
    assert next_monthly(5, date(2026, 12, 5)) == date(2026, 12, 5)
    assert next_monthly(5, date(2026, 12, 6)) == date(2027, 1, 5)
    assert next_monthly(31, date(2026, 4, 2)) == date(2026, 4, 30)


# ---------- Bills API ----------


def test_bill_lifecycle(client, seeded):
    bill = _bill(client, seeded, next_due_on="2026-01-31")
    rule = seeded.get(RecurringRule, bill["id"])
    assert rule.day_of_month == 31

    listed = client.get("/api/recurring").json()
    assert [b["name"] for b in listed] == ["Rent"]

    patched = client.patch(f"/api/recurring/{bill['id']}", json={"remind_days_before": 3})
    assert patched.json()["remind_days_before"] == 3

    skipped = client.post(f"/api/recurring/{bill['id']}/skip").json()
    assert skipped["next_due_on"] == "2026-02-28"
    assert seeded.scalars(select(Transaction)).all() == []

    assert client.delete(f"/api/recurring/{bill['id']}").status_code == 204
    assert client.get("/api/recurring").json() == []


def test_mark_paid_logs_the_expense_and_advances(client, seeded):
    client.put(f"/api/budgets/{category_id(seeded, 'Home')}", json={"amount_paise": 1600000})
    bill = _bill(client, seeded, next_due_on="2026-12-05")
    out = client.post(f"/api/recurring/{bill['id']}/paid")
    assert out.status_code == 200, out.text
    body = out.json()
    assert body["rule"]["next_due_on"] == "2027-01-05"
    txn = body["transaction"]
    assert (txn["amount_paise"], txn["category_id"], txn["note"]) == (
        1500000,
        category_id(seeded, "Rent"),
        "Rent",
    )
    assert txn["account_id"] == account_id(seeded, "UPI")  # the default account
    assert [a["level"] for a in txn["alerts"]] == ["warning"]  # 15,000 of a 16,000 Home budget


def test_varying_bill_needs_this_times_amount(client, seeded):
    bill = _bill(client, seeded, name="Electricity", amount_paise=None, category_id=None)
    missing = client.post(f"/api/recurring/{bill['id']}/paid")
    assert missing.status_code == 422
    assert missing.json()["detail"] == "How much was Electricity this time?"
    paid = client.post(
        f"/api/recurring/{bill['id']}/paid",
        json={"amount_paise": 123400, "account_id": account_id(seeded, "Cash")},
    ).json()
    assert (paid["transaction"]["amount_paise"], paid["transaction"]["account_id"]) == (
        123400,
        account_id(seeded, "Cash"),
    )


def test_bill_validation(client, seeded):
    salary = client.post(
        "/api/recurring",
        json={
            "name": "X",
            "category_id": category_id(seeded, "Salary"),
            "next_due_on": "2027-01-01",
        },
    )
    assert salary.status_code == 422
    days = client.post(
        "/api/recurring", json={"name": "X", "next_due_on": "2027-01-01", "remind_days_before": 99}
    )
    assert days.status_code == 422


# ---------- Reminders ----------


@pytest.fixture
def push_keys(client):
    """Push and the reminder trigger configured (dev auth, so no login needed)."""
    client.app.dependency_overrides[get_settings] = lambda: make_settings(**KEYS)


@pytest.fixture
def sent(monkeypatch):
    """Records pushes instead of sending them; `statuses` maps endpoint -> HTTP status."""
    calls: list[tuple[str, str]] = []
    statuses: dict[str, int] = {}

    def fake(info, payload, settings):
        calls.append((info["endpoint"], payload))
        return statuses.get(info["endpoint"], 201)

    monkeypatch.setattr(push, "sender", fake)
    fake.calls = calls  # type: ignore[attr-defined]
    fake.statuses = statuses  # type: ignore[attr-defined]
    return fake


def _subscribe(client, endpoint="https://push.example/abc"):
    response = client.post(
        "/api/push/subscriptions", json={"endpoint": endpoint, "keys": {"p256dh": "p", "auth": "a"}}
    )
    assert response.status_code == 204, response.text


def _run(client, secret="s3cret"):
    return client.post("/api/internal/reminders", headers={"Authorization": f"Bearer {secret}"})


def test_push_needs_keys(client, seeded):
    assert client.get("/api/push/config").json() == {"enabled": False, "public_key": ""}
    response = client.post(
        "/api/push/subscriptions",
        json={"endpoint": "https://push.example/x", "keys": {"p256dh": "p", "auth": "a"}},
    )
    assert response.status_code == 503


def test_reminder_run(client, seeded, push_keys, sent):
    assert client.get("/api/push/config").json() == {"enabled": True, "public_key": "BPublic"}
    _subscribe(client)
    _bill(client, seeded, next_due_on=(TODAY + timedelta(days=1)).isoformat())  # remind today
    _bill(client, seeded, name="Wifi", next_due_on=(TODAY + timedelta(days=5)).isoformat())
    _bill(client, seeded, name="Paused", active=False)

    assert _run(client, "wrong").status_code == 404
    first = _run(client).json()
    assert first == {"due": 1, "reminded": 1, "removed": 0}
    endpoint, payload = sent.calls[0]
    assert endpoint == "https://push.example/abc"
    assert '"title": "Rent due tomorrow"' in payload
    assert "₹15,000 · tap to mark it paid" in payload

    assert _run(client).json() == {"due": 0, "reminded": 0, "removed": 0}  # once per due date


def test_expired_subscriptions_are_removed(client, seeded, push_keys, sent):
    _subscribe(client, "https://push.example/gone")
    _subscribe(client, "https://push.example/ok")
    sent.statuses["https://push.example/gone"] = 410
    _bill(client, seeded, next_due_on=(TODAY - timedelta(days=2)).isoformat())
    assert _run(client).json() == {"due": 1, "reminded": 1, "removed": 1}
    assert "overdue since" in sent.calls[0][1]
    assert seeded.scalars(select(PushSubscription.endpoint)).all() == ["https://push.example/ok"]


def test_undelivered_reminder_is_retried(client, seeded, push_keys, sent):
    _bill(client, seeded)  # due today, but no device subscribed yet
    assert _run(client).json() == {"due": 1, "reminded": 0, "removed": 0}
    _subscribe(client)
    assert _run(client).json() == {"due": 1, "reminded": 1, "removed": 0}


def test_disabled_users_get_no_reminders(client, seeded, push_keys, sent):
    _subscribe(client)
    _bill(client, seeded)
    seeded.scalar(select(User).where(User.email == OWNER)).disabled = True
    seeded.flush()
    assert _run(client).json()["due"] == 0


def test_test_notification_and_unsubscribe(client, seeded, push_keys, sent):
    _subscribe(client)
    assert client.post("/api/push/test").json() == {"delivered": 1}
    assert "Notifications work" in sent.calls[0][1]
    response = client.post("/api/push/unsubscribe", json={"endpoint": "https://push.example/abc"})
    assert response.status_code == 204
    assert client.post("/api/push/test").json() == {"delivered": 0}


def test_cron_disabled_without_secret(client, seeded):
    assert _run(client, "").status_code == 404


def test_generated_keys_work_with_pywebpush():
    from py_vapid import Vapid

    public, private = push.generate_keys()
    assert len(public) == 87 and len(private) == 43
    Vapid.from_string(private)  # the format pywebpush loads


def test_real_send_encrypts_and_signs(monkeypatch):
    """The production sender: payload encrypted for the browser, request signed with VAPID."""
    import base64
    import os

    import http_ece
    import requests
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    def b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    browser_key = ec.generate_private_key(ec.SECP256R1())
    auth = os.urandom(16)
    p256dh = browser_key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    captured = {}

    def fake_post(url, data=None, headers=None, timeout=None, **kwargs):
        captured.update(url=url, data=data, headers=headers)
        response = requests.Response()
        response.status_code = 201
        return response

    monkeypatch.setattr(requests, "post", fake_post)
    public, private = push.generate_keys()
    settings = make_settings(vapid_public_key=public, vapid_private_key=private)
    subscription = PushSubscription(
        endpoint="https://fcm.googleapis.com/fcm/send/abc", p256dh=b64(p256dh), auth=b64(auth)
    )
    status = push.send(subscription, push.Notification("Rent due today", "₹15,000"), settings)

    assert status == 201
    assert captured["headers"]["Authorization"].startswith("vapid t=")
    assert f"k={public}" in captured["headers"]["Authorization"]
    plain = http_ece.decrypt(
        captured["data"], private_key=browser_key, auth_secret=auth, version="aes128gcm"
    )
    assert '"title": "Rent due today"' in plain.decode()


def test_paid_falls_back_when_the_bills_account_is_archived(client, seeded):
    cash = account_id(seeded, "Cash")
    bill = _bill(client, seeded, account_id=cash)
    client.patch(f"/api/accounts/{cash}", json={"archived": True})
    paid = client.post(f"/api/recurring/{bill['id']}/paid").json()
    assert paid["transaction"]["account_id"] == account_id(seeded, "UPI")


def test_cron_rejects_odd_headers(client, seeded, push_keys):
    response = client.post(
        "/api/internal/reminders", headers={"Authorization": "Bearer s3crét".encode("latin-1")}
    )
    assert response.status_code == 404


# ---------- GitHub OIDC trigger ----------

REPO = "USER1043/VoiceDrivenFinanceSystem"


@pytest.fixture
def github(monkeypatch, client):
    """A stand-in for GitHub's signing key, and settings that trust REPO's workflow."""
    import time

    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    from app import github_oidc

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(github_oidc, "signing_key", lambda token: key.public_key())
    client.app.dependency_overrides[get_settings] = lambda: make_settings(
        vapid_public_key="BPublic", vapid_private_key="private", reminders_github_repo=REPO
    )

    def token(signer=key, **overrides):
        now = int(time.time())
        claims = {
            "iss": github_oidc.ISSUER,
            "aud": github_oidc.AUDIENCE,
            "iat": now,
            "exp": now + 300,
            "repository": REPO,
            "ref": "refs/heads/main",
            "workflow_ref": f"{REPO}/.github/workflows/reminders.yml@refs/heads/main",
            "event_name": "schedule",
            **overrides,
        }
        return jwt.encode(claims, signer, algorithm="RS256")

    return token


def test_github_workflow_token_triggers_reminders(client, seeded, github, sent):
    assert _run(client, github()).status_code == 200
    assert _run(client, github(event_name="workflow_dispatch")).status_code == 200


@pytest.mark.parametrize(
    "overrides",
    [
        {"repository": "someone/else"},
        {"ref": "refs/heads/feature"},
        {"workflow_ref": f"{REPO}/.github/workflows/ci.yml@refs/heads/main"},
        {"event_name": "pull_request"},
        {"aud": "something-else"},
        {"iss": "https://example.com"},
        {"exp": 1},
    ],
)
def test_other_tokens_are_refused(client, seeded, github, sent, overrides):
    assert _run(client, github(**overrides)).status_code == 404


def test_token_signed_by_someone_else_is_refused(client, seeded, github, sent):
    from cryptography.hazmat.primitives.asymmetric import rsa

    forger = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert _run(client, github(signer=forger)).status_code == 404
