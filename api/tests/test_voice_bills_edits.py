"""Voice: adding bills, undoing and correcting the last entry (M4)."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.models import RecurringRule, Transaction
from app.nlu import rules
from app.nlu.pipeline import understand
from app.nlu.raw import RawCommand
from app.nlu.resolve import LastEntry, Understood, due_date, resolve
from app.nlu.vocab import Vocabulary
from app.timeutil import next_monthly
from tests.helpers import account_id, add_txn, category_id
from tests.test_nlu import _provider, _tool_response

VOCAB = Vocabulary.from_seed()
NOW = datetime(2026, 12, 12, 18, 0, tzinfo=ZoneInfo("Asia/Kolkata"))  # a Saturday
TODAY_LOCAL = datetime.now(ZoneInfo("Asia/Kolkata")).date()


def _say(client, text):
    response = client.post("/api/commands", json={"text": text})
    assert response.status_code == 200, response.text
    return response.json()


def _confirm(client, out, **overrides):
    response = client.post(f"/api/pending-actions/{out['action']['id']}/confirm", json=overrides)
    assert response.status_code == 200, response.text
    return response.json()


# ---------- Bills by voice ----------


def test_add_a_bill_by_voice(client, seeded):
    out = _say(client, "remind me to pay rent 15000 on the 5th every month")
    assert out["status"] == "proposal"
    assert out["action"]["tool"] == "create_reminder"
    due = next_monthly(5, TODAY_LOCAL)
    assert out["message"] == (
        f"Add a bill: Rent, ₹15,000, due on the 5th of every month (next {due.day} {due:%b})?"
    )
    assert seeded.scalars(select(RecurringRule)).all() == []
    done = _confirm(client, out)
    assert done["message"] == f"Added Rent. Next due {due.day} {due:%b}."
    rule = seeded.scalar(select(RecurringRule))
    assert (rule.name, rule.amount_paise, rule.category_id, rule.day_of_month) == (
        "Rent",
        1500000,
        category_id(seeded, "Rent"),
        5,
    )
    assert done["recurring"]["next_due_on"] == due.isoformat()


def test_bill_needs_a_day(client, seeded):
    first = _say(client, "gym 1500 every month")
    assert first["status"] == "clarify"
    second = client.post(
        "/api/commands", json={"text": "on the 10th", "previous": "gym 1500 every month"}
    ).json()
    assert second["status"] == "proposal"
    assert "Gym, ₹1,500, due on the 10th of every month" in second["message"]


@pytest.mark.parametrize(
    ("text", "name", "cadence", "amount", "due"),
    [
        ("netflix 649 every month on the 12th", "Netflix", "monthly", "649", date(2026, 12, 12)),
        ("sip 5000 every month on the 7th", "Sip", "monthly", "5000", date(2027, 1, 7)),
        (
            "remind me about the electricity bill every month on the tenth",
            "Electricity",
            "monthly",
            None,
            date(2027, 1, 10),
        ),
        ("pay the cook 500 every friday", "Cook", "weekly", "500", date(2026, 12, 18)),
        (
            "remind me about car insurance every year on 3rd march",
            "Car insurance",
            "yearly",
            None,
            date(2027, 3, 3),
        ),
        ("rent at the end of every month remind me", "Rent", "monthly", None, date(2026, 12, 31)),
    ],
)
def test_bill_phrases(text, name, cadence, amount, due):
    raw = rules.parse(text, VOCAB, NOW.date())
    assert (raw.tool, raw.name, raw.cadence, raw.amount) == (
        "create_reminder",
        name,
        cadence,
        amount,
    )
    assert due_date(raw, NOW.date()) == due


def test_llm_past_due_date_rolls_forward():
    raw = RawCommand(tool="create_reminder", name="Rent", cadence="monthly", date="2026-11-05")
    result = resolve(raw, VOCAB, NOW)
    assert isinstance(result, Understood)
    assert result.payload.next_due_on == date(2027, 1, 5)


# ---------- Undo and edit ----------


def test_undo_the_last_entry(client, seeded):
    add_txn(client, seeded, 9900, "Groceries", "2026-12-01T10:00:00+05:30")
    latest = add_txn(client, seeded, 18000, "Auto & cab", "2026-11-20T10:00:00+05:30")
    out = _say(client, "undo that")
    assert out["action"]["tool"] == "delete_transaction"
    assert out["message"].startswith("Delete the last entry: ₹180 for Auto & cab")
    done = _confirm(client, out)
    assert done["message"] == "Deleted ₹180."
    assert seeded.get(Transaction, latest["id"]) is None
    assert len(seeded.scalars(select(Transaction)).all()) == 1


def test_nothing_to_undo(client, seeded):
    out = _say(client, "undo")
    assert (out["status"], out["message"]) == ("unsupported", "There's nothing to change yet.")


def test_correct_the_last_entry(client, seeded):
    txn = add_txn(client, seeded, 18000, "Auto & cab", "2026-12-01T10:00:00+05:30")
    out = _say(client, "actually it was 200 in cash")
    assert out["action"]["tool"] == "edit_transaction"
    assert out["message"].startswith("Change the last entry to: ₹200 for Auto & cab, paid by Cash")
    assert seeded.get(Transaction, txn["id"]).amount_paise == 18000  # not yet
    done = _confirm(client, out)
    assert done["message"] == "Updated: ₹200."
    assert done["transaction"]["account_id"] == account_id(seeded, "Cash")
    edited = seeded.get(Transaction, txn["id"])
    assert (edited.amount_paise, edited.category_id) == (20000, category_id(seeded, "Auto & cab"))


def test_change_category_and_card_overrides(client, seeded):
    txn = add_txn(client, seeded, 30000, None, "2026-12-01T10:00:00+05:30")
    out = _say(client, "change the category to groceries")
    assert out["action"]["data"]["category_id"] == category_id(seeded, "Groceries")
    _confirm(client, out, amount_paise=31000)
    edited = seeded.get(Transaction, txn["id"])
    assert (edited.category_id, edited.amount_paise) == (category_id(seeded, "Groceries"), 31000)


def test_unknown_category_in_an_edit(client, seeded):
    add_txn(client, seeded, 30000, None, "2026-12-01T10:00:00+05:30")
    llm_says = RawCommand(tool="edit_last", category="spaceships")
    result = resolve(llm_says, VOCAB, NOW)
    assert isinstance(result, LastEntry)
    assert result.changes.category == "spaceships"


@pytest.mark.parametrize(
    ("text", "tool"),
    [
        ("undo", "undo_last"),
        ("delete the last one", "undo_last"),
        ("remove last entry", "undo_last"),
        ("make that 250", "edit_last"),
        ("no it was yesterday", "edit_last"),
        ("change it to cash", "edit_last"),
        ("actually", "clarify"),
        ("delete netflix", "clarify"),  # not an undo: names something else
    ],
)
def test_undo_and_edit_phrases(text, tool):
    assert rules.parse(text, VOCAB, NOW.date()).tool == tool


def test_llm_undo_and_edit_tools():
    undo = _provider(lambda request: _tool_response("undo_last", {}))
    result, _ = understand("scrap the previous thing", VOCAB, NOW, [undo])
    assert isinstance(result, LastEntry) and result.action == "undo"
    edit = _provider(
        lambda request: _tool_response(
            "edit_last",
            {"amount": "250", "category": "", "account": "", "merchant": "", "date": ""},
        )
    )
    result, _ = understand("oh it was two fifty", VOCAB, NOW, [edit])
    assert isinstance(result, LastEntry)
    assert result.changes.amount_paise == 25000
    assert result.changes.category is None
