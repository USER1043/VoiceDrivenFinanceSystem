from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import CurrentUser
from app.db import get_session
from app.errors import get_owned
from app.models import RecurringRule
from app.routers.transactions import to_out
from app.schemas import PaidIn, PaidOut, RecurringIn, RecurringOut, RecurringPatch, TransactionSaved
from app.services import budgets as budget_service
from app.services import recurring as service

router = APIRouter(prefix="/recurring", tags=["recurring"])
DB = Annotated[Session, Depends(get_session)]


@router.get("", response_model=list[RecurringOut])
def list_rules(user: CurrentUser, session: DB) -> list[RecurringRule]:
    """Soonest due first; paused bills last."""
    return list(
        session.scalars(
            select(RecurringRule)
            .where(RecurringRule.user_id == user.id)
            .order_by(RecurringRule.active.desc(), RecurringRule.next_due_on, RecurringRule.id)
        )
    )


@router.post("", response_model=RecurringOut, status_code=status.HTTP_201_CREATED)
def create_rule(body: RecurringIn, user: CurrentUser, session: DB) -> RecurringRule:
    rule = service.create_rule(session, user, body)
    session.commit()
    return rule


@router.patch("/{rule_id}", response_model=RecurringOut)
def update_rule(
    rule_id: int, body: RecurringPatch, user: CurrentUser, session: DB
) -> RecurringRule:
    rule = service.update_rule(
        session, user, get_owned(session, RecurringRule, rule_id, user.id), body
    )
    session.commit()
    return rule


@router.delete("/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_rule(rule_id: int, user: CurrentUser, session: DB) -> None:
    service.delete_rule(session, user, get_owned(session, RecurringRule, rule_id, user.id))
    session.commit()


@router.post("/{rule_id}/paid", response_model=PaidOut)
def mark_paid(rule_id: int, user: CurrentUser, session: DB, body: PaidIn | None = None) -> PaidOut:
    """Log this occurrence as today's expense and move to the next due date."""
    rule = get_owned(session, RecurringRule, rule_id, user.id)
    body = body or PaidIn()
    txn = service.mark_paid(session, user, rule, body.amount_paise, body.account_id)
    alerts = budget_service.alerts_for(session, user, txn)
    session.commit()
    return PaidOut(
        transaction=TransactionSaved(**to_out(txn, user).model_dump(), alerts=alerts),
        rule=RecurringOut.model_validate(rule),
    )


@router.post("/{rule_id}/skip", response_model=RecurringOut)
def skip(rule_id: int, user: CurrentUser, session: DB) -> RecurringRule:
    """Not paying this time (or paid elsewhere): just move to the next due date."""
    rule = get_owned(session, RecurringRule, rule_id, user.id)
    service.skip(session, user, rule)
    session.commit()
    return rule
