"""Voice and typed commands: understand, propose, confirm. Nothing writes without a confirm."""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import Settings
from app.errors import Conflict, Invalid, get_owned
from app.models import (
    Budget,
    Cadence,
    CategoryKind,
    PendingAction,
    PendingStatus,
    RecurringRule,
    Transaction,
    TransactionSource,
    User,
)
from app.money import format_inr
from app.nlu.llm import configured_providers
from app.nlu.pipeline import understand
from app.nlu.receipts import read_receipt, receipt_readers
from app.nlu.resolve import (
    Answerable,
    BudgetProposal,
    LastEntry,
    NeedsInput,
    ReminderProposal,
    TransactionProposal,
    Understood,
    find_category,
    now_in,
)
from app.nlu.vocab import Vocabulary
from app.schemas import BudgetAlert, RecurringIn, TransactionIn, TransactionPatch
from app.services import budgets as budget_service
from app.services import queries as query_service
from app.services import recurring as recurring_service
from app.services import transactions as transaction_service

Via = Literal["voice", "text", "receipt"]


@dataclass
class CommandResult:
    status: Literal["proposal", "answer", "clarify", "unsupported"]
    message: str
    parser: str
    action: PendingAction | None = None
    answer: query_service.Answer | None = None


@dataclass
class Confirmed:
    tool: str
    message: str
    transaction: Transaction | None = None
    budget: Budget | None = None
    rule: RecurringRule | None = None
    alerts: list[BudgetAlert] = field(default_factory=list)


_TXN_FIELDS = ("kind", "amount_paise", "category_id", "account_id", "occurred_at", "merchant")


def _ordinal(day: int) -> str:
    suffix = "th" if 10 <= day % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{day}{suffix}"


def _describe_reminder(data: dict[str, Any]) -> str:
    due = date.fromisoformat(data["next_due_on"])
    amount = format_inr(data["amount_paise"]) if data.get("amount_paise") else "amount varies"
    cadence = Cadence(data["cadence"])
    if cadence == Cadence.WEEKLY:
        when = f"every {due:%A}"
    elif cadence == Cadence.YEARLY:
        when = f"every year on {due.day} {due:%B}"
    else:
        when = f"on the {_ordinal(due.day)} of every month"
    return f"Add a bill: {data['name']}, {amount}, due {when} (next {due.day} {due:%b})?"


def describe(tool: str, data: dict[str, Any], vocab: Vocabulary, tz: str) -> str:
    """A short sentence for the confirm card and for reading aloud."""
    if tool == "create_reminder":
        return _describe_reminder(data)
    if tool == "delete_transaction":
        return "Delete the last entry: " + describe("add_transaction", data, vocab, tz)
    if tool == "edit_transaction":
        return "Change the last entry to: " + describe("add_transaction", data, vocab, tz)
    category = vocab.category(data["category_id"]) if data.get("category_id") else None
    amount = format_inr(data["amount_paise"])
    if tool == "set_budget":
        name = category.name if category else "that category"
        return f"Set the {name} budget to {amount} a month?"
    account = next((a.name for a in vocab.accounts if a.id == data["account_id"]), "")
    when = datetime.fromisoformat(data["occurred_at"]).astimezone(ZoneInfo(tz))
    today = datetime.now(ZoneInfo(tz)).date()
    day = (
        "today"
        if when.date() == today
        else "yesterday"
        if when.date() == today - timedelta(days=1)
        else when.strftime("%-d %b")
    )
    what = category.name if category else "uncategorised"
    merchant = f" at {data['merchant']}" if data.get("merchant") else ""
    if data["kind"] == "income":
        return f"Received {amount}{merchant} ({what}) into {account}, {day}?"
    return f"{amount} for {what}{merchant}, paid by {account}, {day}?"


def run_command(
    session: Session, user: User, settings: Settings, text: str, *, via: Via
) -> CommandResult:
    session.execute(
        update(PendingAction)
        .where(
            PendingAction.user_id == user.id,
            PendingAction.status == PendingStatus.PENDING,
            PendingAction.expires_at < datetime.now(UTC),
        )
        .values(status=PendingStatus.EXPIRED)
    )
    vocab = Vocabulary.load(session, user)
    result, parser = understand(text, vocab, now_in(user.timezone), configured_providers(settings))
    if isinstance(result, Answerable):
        session.commit()
        answer = query_service.answer(session, user, result.query)
        return CommandResult(status="answer", message=answer.message, parser=parser, answer=answer)
    if isinstance(result, LastEntry):
        return _propose_last_entry(session, user, settings, vocab, result, text, via, parser)
    if not isinstance(result, Understood):
        session.commit()
        return CommandResult(status=result.status, message=result.message, parser=parser)
    data = result.payload.model_dump(mode="json")
    return _propose(session, user, settings, vocab, result.tool, data, text, via, parser)


def run_receipt(
    session: Session, user: User, settings: Settings, image: bytes, mime: str
) -> CommandResult:
    """Read a receipt photo and propose the entry. Raises ProviderError if no model answers."""
    vocab = Vocabulary.load(session, user)
    session.commit()  # don't hold a database connection open while the model looks at the photo
    result, parser = read_receipt(
        image, mime, vocab, now_in(user.timezone), receipt_readers(settings)
    )
    if isinstance(result, NeedsInput):
        return CommandResult(status=result.status, message=result.message, parser=parser)
    assert isinstance(result, Understood)  # receipts only ever become add_transaction
    data = result.payload.model_dump(mode="json")
    return _propose(
        session, user, settings, vocab, result.tool, data, "Receipt photo", "receipt", parser
    )


def _propose(
    session: Session,
    user: User,
    settings: Settings,
    vocab: Vocabulary,
    tool: str,
    data: dict[str, Any],
    text: str,
    via: Via,
    parser: str,
) -> CommandResult:
    action = PendingAction(
        user_id=user.id,
        tool=tool,
        payload={"data": data, "via": via, "parser": parser},
        source_text=text,
        expires_at=datetime.now(UTC) + timedelta(minutes=settings.pending_action_minutes),
    )
    session.add(action)
    session.commit()
    return CommandResult(
        status="proposal",
        message=describe(tool, data, vocab, user.timezone),
        action=action,
        parser=parser,
    )


def _last_transaction(session: Session, user: User) -> Transaction | None:
    return session.scalar(
        select(Transaction)
        .where(Transaction.user_id == user.id)
        .order_by(Transaction.created_at.desc(), Transaction.id.desc())
        .limit(1)
    )


def _txn_data(txn: Transaction) -> dict[str, Any]:
    return {
        "transaction_id": txn.id,
        "kind": txn.kind.value,
        "amount_paise": txn.amount_paise,
        "category_id": txn.category_id,
        "account_id": txn.account_id,
        "occurred_at": txn.occurred_at.isoformat(),
        "merchant": txn.merchant,
        "note": txn.note,
    }


def _propose_last_entry(
    session: Session,
    user: User,
    settings: Settings,
    vocab: Vocabulary,
    result: LastEntry,
    text: str,
    via: Via,
    parser: str,
) -> CommandResult:
    """ "Undo that" / "actually it was 200": a confirm card for the most recent entry."""
    txn = _last_transaction(session, user)
    if txn is None:
        session.commit()
        return CommandResult(
            status="unsupported", message="There's nothing to change yet.", parser=parser
        )
    data = _txn_data(txn)
    if result.action == "undo":
        return _propose(
            session, user, settings, vocab, "delete_transaction", data, text, via, parser
        )

    changes = result.changes
    if changes.category:
        category = find_category(vocab, changes.category, CategoryKind(txn.kind.value))
        if category is None:
            session.commit()
            return CommandResult(
                status="clarify",
                message=f"I couldn't find a category called “{changes.category}”.",
                parser=parser,
            )
        data["category_id"] = category.id
    if changes.amount_paise is not None:
        data["amount_paise"] = changes.amount_paise
    if changes.account_id is not None:
        data["account_id"] = changes.account_id
    if changes.occurred_at is not None:
        data["occurred_at"] = changes.occurred_at.isoformat()
    if changes.merchant is not None:
        data["merchant"] = changes.merchant
    return _propose(session, user, settings, vocab, "edit_transaction", data, text, via, parser)


def _open_action(session: Session, user: User, action_id: int) -> PendingAction:
    # Locked, so a double tap on Confirm can't save the same entry twice.
    action = get_owned(session, PendingAction, action_id, user.id, lock=True)
    if action.status != PendingStatus.PENDING:
        raise Conflict(f"This action was already {action.status.value}")
    if action.expires_at < datetime.now(UTC):
        action.status = PendingStatus.EXPIRED
        session.commit()
        raise Conflict("This action expired; please say it again")
    return action


def confirm(session: Session, user: User, action_id: int, overrides: dict[str, Any]) -> Confirmed:
    """Apply the user's corrections from the card, validate, and write."""
    action = _open_action(session, user, action_id)
    data = {**action.payload["data"], **overrides}
    done: Confirmed
    if action.tool == "add_transaction":
        TransactionProposal.model_validate(data)  # shape check before the strict input model
        txn = transaction_service.create_transaction(
            session,
            user,
            TransactionIn.model_validate(data),
            source=TransactionSource(action.payload.get("via", "voice")),
            raw_text=action.source_text,
        )
        alerts = budget_service.alerts_for(session, user, txn)
        # Alerts go into the spoken message too, so they are heard, not only seen.
        message = " ".join([f"Saved {format_inr(txn.amount_paise)}.", *(a.message for a in alerts)])
        done = Confirmed(action.tool, message, transaction=txn, alerts=alerts)
    elif action.tool == "set_budget":
        proposal = BudgetProposal.model_validate(data)
        budget = budget_service.set_budget(
            session, user, proposal.category_id, proposal.amount_paise
        )
        message = f"Budget set to {format_inr(budget.amount_paise)} a month."
        done = Confirmed(action.tool, message, budget=budget)
    elif action.tool == "create_reminder":
        reminder = ReminderProposal.model_validate(data)
        rule = recurring_service.create_rule(
            session, user, RecurringIn.model_validate(reminder.model_dump())
        )
        due = rule.next_due_on
        message = f"Added {rule.name}. Next due {due.day} {due:%b}."
        done = Confirmed(action.tool, message, rule=rule)
    elif action.tool == "delete_transaction":
        txn = get_owned(session, Transaction, data["transaction_id"], user.id)
        message = f"Deleted {format_inr(txn.amount_paise)}."
        transaction_service.delete_transaction(session, user, txn)
        done = Confirmed(action.tool, message)
    elif action.tool == "edit_transaction":
        txn = get_owned(session, Transaction, data["transaction_id"], user.id)
        patch = TransactionPatch.model_validate({key: data.get(key) for key in _TXN_FIELDS})
        if patch.amount_paise is None:
            raise Invalid("amount_paise cannot be null")
        transaction_service.update_transaction(session, user, txn, patch)
        done = Confirmed(action.tool, f"Updated: {format_inr(txn.amount_paise)}.", transaction=txn)
    else:  # pragma: no cover - tools are fixed by run_command
        raise Invalid(f"Unknown action {action.tool}")
    action.status = PendingStatus.CONFIRMED
    session.commit()
    return done


def cancel(session: Session, user: User, action_id: int) -> None:
    action = _open_action(session, user, action_id)
    action.status = PendingStatus.CANCELLED
    session.commit()
