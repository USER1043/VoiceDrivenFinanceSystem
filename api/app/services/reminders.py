"""The daily reminder run: notify people about bills coming up, once per due date."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import push
from app.config import Settings
from app.models import PushSubscription, RecurringRule, User
from app.money import format_inr


@dataclass
class RunResult:
    due: int = 0  # bills that needed a reminder
    reminded: int = 0  # of those, reached at least one device
    removed: int = 0  # expired subscriptions cleaned up


def _when(due: date, today: date) -> str:
    days = (due - today).days
    if days == 0:
        return "due today"
    if days == 1:
        return "due tomorrow"
    if days > 1:
        return f"due in {days} days"
    return f"overdue since {due.day} {due:%b}"


def notification_for(rule: RecurringRule, today: date) -> push.Notification:
    amount = format_inr(rule.amount_paise) if rule.amount_paise else "Amount varies"
    return push.Notification(
        title=f"{rule.name} {_when(rule.next_due_on, today)}",
        body=f"{amount} · tap to mark it paid",
        url="/bills",
        tag=f"bill-{rule.id}",
    )


def deliver(
    session: Session, user_id: int, notification: push.Notification, settings: Settings
) -> tuple[int, int]:
    """Send to every device of a user. Returns (delivered, removed)."""
    delivered = removed = 0
    subscriptions = session.scalars(
        select(PushSubscription).where(PushSubscription.user_id == user_id)
    ).all()
    for subscription in subscriptions:
        status = push.send(subscription, notification, settings)
        if 200 <= status < 300:
            delivered += 1
            subscription.last_sent_at = datetime.now(UTC)
        elif status in push.GONE:
            session.execute(delete(PushSubscription).where(PushSubscription.id == subscription.id))
            removed += 1
    return delivered, removed


def run(session: Session, settings: Settings) -> RunResult:
    result = RunResult()
    rows = session.execute(
        select(RecurringRule, User)
        .join(User, User.id == RecurringRule.user_id)
        .where(RecurringRule.active.is_(True), User.disabled.is_(False))
        .order_by(RecurringRule.user_id, RecurringRule.next_due_on)
    ).all()
    for rule, user in rows:
        today = datetime.now(ZoneInfo(user.timezone)).date()
        if rule.next_due_on - timedelta(days=rule.remind_days_before) > today:
            continue
        if rule.reminded_for == rule.next_due_on:
            continue
        result.due += 1
        delivered, removed = deliver(session, user.id, notification_for(rule, today), settings)
        result.removed += removed
        if delivered:
            result.reminded += 1
            rule.reminded_for = rule.next_due_on
        session.commit()
    return result
