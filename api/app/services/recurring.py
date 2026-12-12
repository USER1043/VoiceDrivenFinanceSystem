"""Recurring bills (rent, recharge, subscriptions, SIP): scheduling, writes and "mark paid"."""

from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.errors import Invalid, get_owned
from app.models import (
    Account,
    Cadence,
    Category,
    CategoryKind,
    RecurringRule,
    Transaction,
    TransactionKind,
    User,
)
from app.schemas import RecurringIn, RecurringPatch, TransactionIn
from app.services import transactions as transaction_service
from app.timeutil import on_day


def following(rule: RecurringRule) -> date:
    """The due date after the current one."""
    due = rule.next_due_on
    if rule.cadence == Cadence.WEEKLY:
        return due + timedelta(days=7)
    if rule.cadence == Cadence.YEARLY:
        return on_day(due.year + 1, due.month, due.day)
    year, month = (due.year + 1, 1) if due.month == 12 else (due.year, due.month + 1)
    return on_day(year, month, rule.day_of_month or due.day)


def _check_refs(
    session: Session, user: User, category_id: int | None, account_id: int | None
) -> None:
    if category_id is not None:
        category = get_owned(session, Category, category_id, user.id)
        if category.kind != CategoryKind.EXPENSE:
            raise Invalid("Bills need an expense category")
    if account_id is not None:
        get_owned(session, Account, account_id, user.id)


def create_rule(session: Session, user: User, data: RecurringIn) -> RecurringRule:
    _check_refs(session, user, data.category_id, data.account_id)
    rule = RecurringRule(user_id=user.id, **data.model_dump())
    if rule.cadence == Cadence.MONTHLY:
        rule.day_of_month = rule.next_due_on.day
    session.add(rule)
    session.flush()
    audit.record(
        session,
        user_id=user.id,
        action="create",
        entity="recurring_rule",
        entity_id=rule.id,
        after=audit.snapshot(rule),
    )
    return rule


def update_rule(
    session: Session, user: User, rule: RecurringRule, patch: RecurringPatch
) -> RecurringRule:
    changes: dict[str, Any] = patch.model_dump(exclude_unset=True)
    for required in ("name", "cadence", "next_due_on", "remind_days_before", "active"):
        if required in changes and changes[required] is None:
            raise Invalid(f"{required} cannot be null")
    _check_refs(
        session,
        user,
        changes.get("category_id", rule.category_id),
        changes.get("account_id", rule.account_id),
    )
    before = audit.snapshot(rule)
    for field, value in changes.items():
        setattr(rule, field, value)
    if "next_due_on" in changes or "cadence" in changes:
        rule.day_of_month = rule.next_due_on.day if rule.cadence == Cadence.MONTHLY else None
        rule.reminded_for = None
    session.flush()
    audit.record(
        session,
        user_id=user.id,
        action="update",
        entity="recurring_rule",
        entity_id=rule.id,
        before=before,
        after=audit.snapshot(rule),
    )
    return rule


def delete_rule(session: Session, user: User, rule: RecurringRule) -> None:
    audit.record(
        session,
        user_id=user.id,
        action="delete",
        entity="recurring_rule",
        entity_id=rule.id,
        before=audit.snapshot(rule),
    )
    session.delete(rule)
    session.flush()


def _advance(session: Session, user: User, rule: RecurringRule, action: str) -> None:
    before = audit.snapshot(rule)
    rule.next_due_on = following(rule)
    rule.reminded_for = None
    session.flush()
    audit.record(
        session,
        user_id=user.id,
        action=action,
        entity="recurring_rule",
        entity_id=rule.id,
        before=before,
        after=audit.snapshot(rule),
    )


def mark_paid(
    session: Session,
    user: User,
    rule: RecurringRule,
    amount_paise: int | None,
    account_id: int | None,
) -> Transaction:
    """Log this occurrence as an expense (today) and move on to the next due date."""
    amount = amount_paise or rule.amount_paise
    if amount is None:
        raise Invalid(f"How much was {rule.name} this time?")
    account = account_id
    if account is None:
        saved = session.get(Account, rule.account_id) if rule.account_id else None
        # The bill's account may have been archived since; then use the default one.
        account = saved.id if saved and not saved.archived else _default_account(session, user)
    txn = transaction_service.create_transaction(
        session,
        user,
        TransactionIn(
            kind=TransactionKind.EXPENSE,
            amount_paise=amount,
            occurred_at=datetime.now(ZoneInfo(user.timezone)),
            account_id=account,
            category_id=rule.category_id,
            note=rule.name,
        ),
    )
    _advance(session, user, rule, "paid")
    return txn


def skip(session: Session, user: User, rule: RecurringRule) -> None:
    _advance(session, user, rule, "skip")


def _default_account(session: Session, user: User) -> int:
    account_id = session.scalar(
        select(Account.id)
        .where(Account.user_id == user.id, Account.archived.is_(False))
        .order_by(Account.is_default.desc(), Account.id)
    )
    if account_id is None:
        raise Invalid("Add an account first")
    return account_id


def remind_from(rule: RecurringRule) -> date:
    return rule.next_due_on - timedelta(days=rule.remind_days_before)
