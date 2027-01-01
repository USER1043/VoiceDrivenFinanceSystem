from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy.orm import Session

from app.auth import CurrentUser, RateLimiter, too_many
from app.config import Settings, get_settings
from app.db import get_session
from app.models import User
from app.nlu.llm import ProviderError, configured_providers
from app.nlu.receipts import MAX_IMAGE_BYTES, image_type, receipt_readers
from app.nlu.stt import MAX_AUDIO_BYTES, TranscriptionError, transcriber_from_settings
from app.nlu.vocab import Vocabulary
from app.routers.transactions import to_out
from app.schemas import (
    AnswerItem,
    AnswerOut,
    BudgetOut,
    CommandIn,
    CommandOut,
    ConfirmIn,
    ConfirmOut,
    PendingActionOut,
    RecurringOut,
    VoiceStatus,
)
from app.services import commands as service

router = APIRouter(tags=["voice"])
DB = Annotated[Session, Depends(get_session)]
Config = Annotated[Settings, Depends(get_settings)]


# Voice and typed commands share the free AI quotas, so each person gets a fair slice.
_command_limiter = RateLimiter(limit=30, window=600)


def _check_quota(user: User, settings: Settings) -> None:
    _command_limiter.limit = settings.commands_per_10_minutes
    key = str(user.id)
    wait = _command_limiter.retry_after(key)
    if wait:
        raise too_many(wait, "That's a lot of commands; please wait a few minutes")
    _command_limiter.hit(key)


def _combine(text: str, previous: str | None) -> str:
    return f"{previous} {text}" if previous else text


def _out(result: service.CommandResult, transcript: str) -> CommandOut:
    action = None
    if result.action is not None:
        action = PendingActionOut(
            id=result.action.id,
            tool=result.action.tool,
            data=result.action.payload["data"],
            expires_at=result.action.expires_at,
        )
    answer = None
    if result.answer is not None:
        answer = AnswerOut(
            total_paise=result.answer.total_paise,
            items=[
                AnswerItem(label=i.label, amount_paise=i.amount_paise, limit_paise=i.limit_paise)
                for i in result.answer.items
            ],
        )
    return CommandOut(
        status=result.status,
        transcript=transcript,
        message=result.message,
        parser=result.parser,
        action=action,
        answer=answer,
    )


@router.get("/voice/status", response_model=VoiceStatus)
def voice_status(user: CurrentUser, settings: Config) -> VoiceStatus:
    """Lets the app choose server speech-to-text or the browser's own."""
    return VoiceStatus(
        server_stt=transcriber_from_settings(settings) is not None,
        llm=[p.name for p in configured_providers(settings)],
        receipts=bool(receipt_readers(settings)),
    )


@router.post("/commands", response_model=CommandOut)
def typed_command(body: CommandIn, user: CurrentUser, session: DB, settings: Config) -> CommandOut:
    """Understand a typed (or browser-transcribed) command and propose an action."""
    _check_quota(user, settings)
    text = _combine(body.text, body.previous)
    return _out(service.run_command(session, user, settings, text, via=body.via), body.text)


@router.post("/voice", response_model=CommandOut)
def voice_command(
    user: CurrentUser,
    session: DB,
    settings: Config,
    audio: Annotated[UploadFile, File()],
    previous: Annotated[str | None, Form(max_length=500)] = None,
) -> CommandOut:
    """Transcribe a short recording on the server (Groq Whisper), then as /commands."""
    _check_quota(user, settings)
    transcriber = transcriber_from_settings(settings)
    if transcriber is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Server speech-to-text is off")
    data = audio.file.read(MAX_AUDIO_BYTES + 1)
    if len(data) > MAX_AUDIO_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "Recording is too long")
    if not data:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Empty recording")
    try:
        transcript = transcriber.transcribe(
            data,
            audio.filename or "command.webm",
            audio.content_type or "application/octet-stream",
            Vocabulary.load(session, user),
        )
    except TranscriptionError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Speech-to-text failed") from exc
    if not transcript:
        return CommandOut(
            status="clarify", transcript="", message="I didn't catch that.", parser="none"
        )
    text = _combine(transcript[:500], previous)
    return _out(service.run_command(session, user, settings, text, via="voice"), transcript)


@router.post("/receipts", response_model=CommandOut)
def receipt(
    user: CurrentUser, session: DB, settings: Config, photo: Annotated[UploadFile, File()]
) -> CommandOut:
    """Read a receipt or payment screenshot and propose the entry. The photo is not kept."""
    _check_quota(user, settings)
    if not receipt_readers(settings):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Receipt reading is off")
    data = photo.file.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "That photo is over 4 MB")
    mime = image_type(data)
    if mime is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Use a JPEG, PNG or WebP picture"
        )
    try:
        return _out(service.run_receipt(session, user, settings, data, mime), "")
    except ProviderError as exc:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            "Couldn't read the photo right now. Try again, or add it by hand.",
        ) from exc


@router.post("/pending-actions/{action_id}/confirm", response_model=ConfirmOut)
def confirm_action(
    action_id: int, user: CurrentUser, session: DB, body: ConfirmIn | None = None
) -> ConfirmOut:
    overrides = body.model_dump(exclude_unset=True, mode="json") if body else {}
    done = service.confirm(session, user, action_id, overrides)
    return ConfirmOut(
        tool=done.tool,
        message=done.message,
        transaction=to_out(done.transaction, user) if done.transaction else None,
        budget=BudgetOut.model_validate(done.budget) if done.budget else None,
        recurring=RecurringOut.model_validate(done.rule) if done.rule else None,
        alerts=done.alerts,
    )


@router.post("/pending-actions/{action_id}/cancel", status_code=status.HTTP_204_NO_CONTENT)
def cancel_action(action_id: int, user: CurrentUser, session: DB) -> None:
    service.cancel(session, user, action_id)
