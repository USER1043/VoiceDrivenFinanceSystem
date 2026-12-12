"""Bank statement import (M5): upload -> preview -> confirm. Undo removes a whole import."""

from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, Form, UploadFile, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import CurrentUser
from app.config import Settings, get_settings
from app.db import get_session
from app.errors import Invalid
from app.models import ImportBatch
from app.nlu.llm import configured_providers
from app.nlu.resolve import now_in
from app.schemas import ImportBatchOut, ImportCommit, ImportPreview, ImportResult
from app.services import imports as service
from app.statements.parse import StatementError, read_statement

router = APIRouter(prefix="/imports", tags=["imports"])
DB = Annotated[Session, Depends(get_session)]
Config = Annotated[Settings, Depends(get_settings)]
MAX_FILE_BYTES = 5 * 1024 * 1024


@router.post("/preview", response_model=ImportPreview)
def preview(
    user: CurrentUser,
    session: DB,
    settings: Config,
    file: Annotated[UploadFile, File()],
    account_id: Annotated[int, Form()],
    password: Annotated[str | None, Form(max_length=100)] = None,
) -> ImportPreview:
    """Read a statement (CSV, Excel or PDF) and show what importing it would do. Writes nothing."""
    data = file.file.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise Invalid("That file is over 5 MB; export a shorter period.")
    filename = (file.filename or "statement")[:200]
    try:
        statement = read_statement(
            data, filename, now_in(user.timezone).date(), password=password or None
        )
    except StatementError as exc:
        raise Invalid(str(exc)) from exc
    return service.preview(
        session, user, account_id, filename, statement, configured_providers(settings)
    )


@router.post("", response_model=ImportResult, status_code=status.HTTP_201_CREATED)
def commit(body: ImportCommit, user: CurrentUser, session: DB) -> ImportResult:
    result = service.commit(session, user, body)
    session.commit()
    return result


@router.get("", response_model=list[ImportBatchOut])
def list_imports(user: CurrentUser, session: DB) -> list[ImportBatchOut]:
    tz = ZoneInfo(user.timezone)
    batches = session.scalars(
        select(ImportBatch)
        .where(ImportBatch.user_id == user.id)
        .order_by(ImportBatch.created_at.desc(), ImportBatch.id.desc())
        .limit(20)
    )
    return [
        ImportBatchOut(
            id=b.id,
            account_id=b.account_id,
            filename=b.filename,
            created_count=b.created_count,
            linked_count=len(b.linked_ids or []),
            created_at=b.created_at.astimezone(tz),
        )
        for b in batches
    ]


@router.delete("/{batch_id}", status_code=status.HTTP_204_NO_CONTENT)
def undo_import(batch_id: int, user: CurrentUser, session: DB) -> None:
    service.undo(session, user, batch_id)
    session.commit()
