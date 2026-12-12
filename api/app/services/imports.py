"""Bank statement import (M5): preview a statement, then save the lines the user kept.

Preview never writes. Each line gets:
- a stable reference (the UPI RRN or bank reference, else a hash of the line), so importing
  the same statement twice adds nothing;
- a status: "duplicate" (already imported), "match" (looks like an entry logged by voice or by
  hand: same kind and amount within a day), "transfer" (ATM cash withdrawal, which isn't
  spending), or "new";
- a suggested category: from past entries with the same payee, then category words (aliases),
  then the configured LLM with only payee names sent.
"""

import hashlib
import logging
import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.errors import Invalid, NotFound, get_owned
from app.models import (
    Account,
    CategoryKind,
    ImportBatch,
    Transaction,
    TransactionKind,
    TransactionSource,
    User,
)
from app.nlu.llm import LLMProvider, ProviderError
from app.nlu.resolve import find_category
from app.nlu.vocab import VocabCategory, Vocabulary
from app.schemas import (
    ImportCommit,
    ImportMatch,
    ImportPreview,
    ImportResult,
    ImportRow,
    ImportStatus,
    TransactionIn,
)
from app.services import transactions as transaction_service
from app.statements.narration import Narration, read_narration
from app.statements.parse import ParsedStatement, StatementLine

log = logging.getLogger(__name__)
MAX_AI_PAYEES = 80


def _normalise(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9& ]+", " ", text.lower()).split())


def external_ref(
    account_id: int, line: StatementLine, narration: Narration, seen: Counter[str]
) -> str:
    side = "dr" if line.kind == "expense" else "cr"
    reference = narration.reference or line.reference
    if reference:
        key = f"ref:{_normalise(reference).replace(' ', '')[:40]}:{side}"
    else:
        digest = hashlib.sha256(
            f"{account_id}|{line.on}|{side}|{line.amount_paise}|{_normalise(line.narration)}".encode()
        ).hexdigest()[:24]
        key = f"h:{digest}"
    seen[key] += 1
    return key if seen[key] == 1 else f"{key}#{seen[key]}"


def _alias_category(text: str, candidates: Sequence[VocabCategory]) -> VocabCategory | None:
    padded = f" {_normalise(text)} "
    best: tuple[int, VocabCategory] | None = None
    for category in candidates:
        for word in (*category.aliases, category.name):
            alias = _normalise(word)
            if (
                len(alias) >= 3
                and f" {alias} " in padded
                and (best is None or len(alias) > best[0])
            ):
                best = (len(alias), category)
    return best[1] if best else None


def _history(session: Session, user: User, merchants: set[str]) -> dict[str, int]:
    """Most recent category used for each payee name (lowercase)."""
    if not merchants:
        return {}
    rows = session.execute(
        select(func.lower(Transaction.merchant), Transaction.category_id)
        .where(
            Transaction.user_id == user.id,
            Transaction.category_id.is_not(None),
            func.lower(Transaction.merchant).in_(merchants),
        )
        .order_by(Transaction.occurred_at.desc())
    ).all()
    found: dict[str, int] = {}
    for merchant, category_id in rows:
        found.setdefault(merchant, category_id)
    return found


def _ai_categories(
    providers: Sequence[LLMProvider], payees: list[str], vocab: Vocabulary
) -> dict[str, str]:
    if not providers or not payees:
        return {}
    labels = [c.label for c in vocab.categories]
    for provider in providers:
        try:
            return provider.categorise(payees[:MAX_AI_PAYEES], labels)
        except ProviderError as exc:
            log.warning("LLM categorisation failed, trying the next provider: %s", exc)
    return {}


def _local_day(moment: datetime, tz: ZoneInfo) -> date:
    return moment.astimezone(tz).date()


def preview(
    session: Session,
    user: User,
    account_id: int,
    filename: str,
    statement: ParsedStatement,
    providers: Sequence[LLMProvider],
) -> ImportPreview:
    account = get_owned(session, Account, account_id, user.id)
    if account.archived:
        raise Invalid(f"Account '{account.name}' is archived")
    tz = ZoneInfo(user.timezone)
    vocab = Vocabulary.load(session, user)

    seen: Counter[str] = Counter()
    parsed = [(line, read_narration(line.narration)) for line in statement.lines]
    refs = [external_ref(account.id, line, n, seen) for line, n in parsed]
    existing = set(
        session.scalars(
            select(Transaction.external_ref).where(
                Transaction.user_id == user.id, Transaction.external_ref.in_(refs)
            )
        )
    )

    # Entries logged in the app over the statement's dates, not yet tied to a bank line.
    first = min(line.on for line in statement.lines) - timedelta(days=2)
    last = max(line.on for line in statement.lines) + timedelta(days=2)
    candidates: dict[tuple[str, int], list[Transaction]] = defaultdict(list)
    for txn in session.scalars(
        select(Transaction)
        .where(
            Transaction.user_id == user.id,
            Transaction.external_ref.is_(None),
            Transaction.occurred_at >= datetime.combine(first, time(), tz),
            Transaction.occurred_at < datetime.combine(last, time(), tz),
        )
        .order_by(Transaction.occurred_at)
    ):
        candidates[(txn.kind.value, txn.amount_paise)].append(txn)
    used: set[int] = set()

    merchants = {n.merchant.lower() for _, n in parsed if n.merchant}
    history = _history(session, user, merchants)

    rows: list[ImportRow] = []
    for (line, narration), ref in zip(parsed, refs, strict=True):
        status: ImportStatus = "new"
        match: ImportMatch | None = None
        if ref in existing:
            status = "duplicate"
        elif narration.is_cash_withdrawal and line.kind == "expense":
            status = "transfer"
        else:
            options = [
                t
                for t in candidates.get((line.kind, line.amount_paise), [])
                if t.id not in used and abs((_local_day(t.occurred_at, tz) - line.on).days) <= 1
            ]
            if options:
                best = min(
                    options, key=lambda t: abs((_local_day(t.occurred_at, tz) - line.on).days)
                )
                used.add(best.id)
                status = "match"
                match = ImportMatch(
                    transaction_id=best.id,
                    occurred_at=best.occurred_at.astimezone(tz),
                    merchant=best.merchant,
                    category_id=best.category_id,
                    account_id=best.account_id,
                )

        kind = CategoryKind(line.kind)
        category_id: int | None = None
        source: Literal["history", "alias", "ai"] | None = None
        if match is not None:
            category_id = match.category_id
        elif narration.merchant:
            known = history.get(narration.merchant.lower())
            known_category = vocab.category(known) if known else None
            if known_category and known_category.kind == kind:
                category_id, source = known_category.id, "history"
        if category_id is None and match is None:
            hint = " ".join(filter(None, [narration.merchant, (narration.vpa or "").split("@")[0]]))
            # The payee first; then the whole line, which may carry a note ("SALARY NOV").
            alias = _alias_category(hint, vocab.of_kind(kind)) or _alias_category(
                line.narration, vocab.of_kind(kind)
            )
            if alias:
                category_id, source = alias.id, "alias"
        rows.append(
            ImportRow(
                row=line.row,
                on=line.on,
                kind=TransactionKind(line.kind),
                amount_paise=line.amount_paise,
                narration=line.narration,
                merchant=narration.merchant,
                external_ref=ref,
                category_id=category_id,
                category_source=source,
                status=status,
                match=match,
            )
        )

    # Ask the LLM only about payees nothing else could place.
    unknown = sorted(
        {r.merchant for r in rows if r.status == "new" and r.category_id is None and r.merchant}
    )
    suggestions = _ai_categories(providers, unknown, vocab)
    if suggestions:
        for r in rows:
            if r.status == "new" and r.category_id is None and r.merchant:
                said = suggestions.get(r.merchant.lower())
                category = find_category(vocab, said, CategoryKind(r.kind.value)) if said else None
                if category:
                    r.category_id, r.category_source = category.id, "ai"

    counts: dict[ImportStatus, int] = {"new": 0, "match": 0, "duplicate": 0, "transfer": 0}
    for r in rows:
        counts[r.status] += 1
    return ImportPreview(
        account_id=account.id,
        filename=filename,
        format=statement.format,
        rows=rows,
        skipped_lines=statement.skipped,
        counts=counts,
    )


def commit(session: Session, user: User, body: ImportCommit) -> ImportResult:
    account = get_owned(session, Account, body.account_id, user.id)
    if account.archived:
        raise Invalid(f"Account '{account.name}' is archived")
    tz = ZoneInfo(user.timezone)
    today = datetime.now(tz).date()
    refs = [r.external_ref for r in body.rows]
    taken = set(
        session.scalars(
            select(Transaction.external_ref).where(
                Transaction.user_id == user.id, Transaction.external_ref.in_(refs)
            )
        )
    )
    batch = ImportBatch(
        user_id=user.id, account_id=account.id, filename=body.filename or "statement", linked_ids=[]
    )
    session.add(batch)
    session.flush()

    created = duplicates = 0
    linked: list[int] = []
    for row in body.rows:
        if row.external_ref in taken:
            duplicates += 1
            continue
        if row.on > today + timedelta(days=1) or row.on < date(2000, 1, 1):
            raise Invalid(f"Date {row.on} is out of range")
        taken.add(row.external_ref)
        if row.link_transaction_id is not None:
            txn = get_owned(session, Transaction, row.link_transaction_id, user.id)
            if txn.external_ref is not None or txn.id in linked:
                raise Invalid("That entry is already linked to a statement line")
            txn.external_ref = row.external_ref
            if not txn.merchant and row.merchant:
                txn.merchant = row.merchant
            linked.append(txn.id)
            continue
        txn = transaction_service.create_transaction(
            session,
            user,
            TransactionIn(
                kind=row.kind,
                amount_paise=row.amount_paise,
                occurred_at=datetime.combine(row.on, time(12, 0), tz),
                account_id=account.id,
                category_id=row.category_id,
                merchant=row.merchant or None,
            ),
            source=TransactionSource.IMPORT,
            raw_text=row.narration or None,
        )
        txn.external_ref = row.external_ref
        txn.import_batch_id = batch.id
        created += 1
    batch.created_count = created
    batch.linked_ids = linked
    session.flush()
    return ImportResult(
        batch_id=batch.id, created=created, linked=len(linked), duplicates=duplicates
    )


def undo(session: Session, user: User, batch_id: int) -> int:
    """Delete the entries an import added and unlink the ones it matched. Returns the count."""
    batch = session.get(ImportBatch, batch_id)
    if batch is None or batch.user_id != user.id:
        raise NotFound(f"Import {batch_id} not found")
    removed = 0
    for txn in session.scalars(
        select(Transaction).where(
            Transaction.user_id == user.id, Transaction.import_batch_id == batch.id
        )
    ):
        transaction_service.delete_transaction(session, user, txn)
        removed += 1
    for txn in session.scalars(
        select(Transaction).where(
            Transaction.user_id == user.id, Transaction.id.in_(batch.linked_ids or [])
        )
    ):
        txn.external_ref = None
    session.delete(batch)
    session.flush()
    return removed
