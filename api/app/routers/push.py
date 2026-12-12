import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import github_oidc
from app.auth import CurrentUser
from app.config import Settings, get_settings
from app.db import get_session
from app.models import PushSubscription
from app.push import Notification
from app.services import reminders

router = APIRouter(tags=["push"])
DB = Annotated[Session, Depends(get_session)]
Config = Annotated[Settings, Depends(get_settings)]


class PushConfig(BaseModel):
    enabled: bool
    public_key: str


class Keys(BaseModel):
    p256dh: str = Field(min_length=1, max_length=200)
    auth: str = Field(min_length=1, max_length=100)


class SubscriptionIn(BaseModel):
    """The browser's PushSubscription.toJSON()."""

    endpoint: str = Field(pattern=r"^https://", max_length=2000)
    keys: Keys


class EndpointIn(BaseModel):
    endpoint: str = Field(max_length=2000)


class TestOut(BaseModel):
    delivered: int


class ReminderRunOut(BaseModel):
    due: int
    reminded: int
    removed: int


@router.get("/push/config", response_model=PushConfig)
def push_config(user: CurrentUser, settings: Config) -> PushConfig:
    return PushConfig(enabled=settings.push_enabled, public_key=settings.vapid_public_key)


@router.post("/push/subscriptions", status_code=status.HTTP_204_NO_CONTENT)
def subscribe(
    body: SubscriptionIn, request: Request, user: CurrentUser, session: DB, settings: Config
) -> None:
    if not settings.push_enabled:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Notifications are not set up")
    existing = session.scalar(
        select(PushSubscription).where(PushSubscription.endpoint == body.endpoint)
    )
    if existing is None:
        existing = PushSubscription(endpoint=body.endpoint, user_id=user.id)
        session.add(existing)
    # A shared phone that changes hands moves the subscription to whoever is signed in.
    existing.user_id = user.id
    existing.p256dh = body.keys.p256dh
    existing.auth = body.keys.auth
    existing.user_agent = (request.headers.get("user-agent") or "")[:200] or None
    session.commit()


@router.post("/push/unsubscribe", status_code=status.HTTP_204_NO_CONTENT)
def unsubscribe(body: EndpointIn, user: CurrentUser, session: DB) -> None:
    session.execute(
        delete(PushSubscription).where(
            PushSubscription.endpoint == body.endpoint, PushSubscription.user_id == user.id
        )
    )
    session.commit()


@router.post("/push/test", response_model=TestOut)
def test_notification(user: CurrentUser, session: DB, settings: Config) -> TestOut:
    if not settings.push_enabled:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Notifications are not set up")
    delivered, _ = reminders.deliver(
        session,
        user.id,
        Notification("VoxFin", "Notifications work. Bill reminders will look like this."),
        settings,
    )
    session.commit()
    return TestOut(delivered=delivered)


def _trusted_trigger(authorization: str, settings: Settings) -> bool:
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return False
    if settings.reminders_github_repo and token.count(".") == 2:
        return github_oidc.is_reminder_workflow(token, settings.reminders_github_repo)
    return bool(settings.cron_secret) and secrets.compare_digest(
        token.encode(), settings.cron_secret.encode()
    )


@router.post("/internal/reminders", response_model=ReminderRunOut)
def run_reminders(
    session: DB,
    settings: Config,
    authorization: Annotated[str, Header()] = "",
) -> ReminderRunOut:
    """Called once a day by the scheduled GitHub Actions workflow (its OIDC token), or by any
    other scheduler that sends the CRON_SECRET."""
    if not _trusted_trigger(authorization, settings):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")
    if not settings.push_enabled:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Notifications are not set up")
    result = reminders.run(session, settings)
    return ReminderRunOut(due=result.due, reminded=result.reminded, removed=result.removed)
