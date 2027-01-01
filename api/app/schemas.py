"""Request and response bodies. Amounts are always integer paise."""

from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.models import AccountKind, Cadence, CategoryKind, TransactionKind, TransactionSource
from app.money import MAX_AMOUNT_PAISE

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Merchant = Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]
Paise = Annotated[int, Field(gt=0, le=MAX_AMOUNT_PAISE)]


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------- Accounts ----------


class AccountOut(ORM):
    id: int
    name: str
    kind: AccountKind
    is_default: bool
    archived: bool


class AccountIn(BaseModel):
    name: Name
    kind: AccountKind
    is_default: bool = False


class AccountPatch(BaseModel):
    name: Name | None = None
    kind: AccountKind | None = None
    is_default: bool | None = None
    archived: bool | None = None


# ---------- Categories ----------


def _normalise_aliases(aliases: list[str]) -> list[str]:
    seen: list[str] = []
    for alias in aliases:
        cleaned = " ".join(alias.lower().split())
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
    return seen


Aliases = Annotated[list[Annotated[str, StringConstraints(max_length=40)]], Field(max_length=50)]


class CategoryOut(ORM):
    id: int
    name: str
    kind: CategoryKind
    parent_id: int | None
    aliases: list[str]
    archived: bool


class CategoryIn(BaseModel):
    name: Name
    kind: CategoryKind
    parent_id: int | None = None
    aliases: Aliases = []

    _aliases = field_validator("aliases")(_normalise_aliases)


class CategoryPatch(BaseModel):
    """Only fields that are sent are changed; send `parent_id: null` to make it top-level."""

    name: Name | None = None
    parent_id: int | None = None
    aliases: Aliases | None = None
    archived: bool | None = None

    @field_validator("aliases")
    @classmethod
    def _aliases(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else _normalise_aliases(value)


# ---------- Transactions ----------


class TransactionOut(ORM):
    id: int
    kind: TransactionKind
    amount_paise: int
    occurred_at: datetime
    account_id: int
    category_id: int | None
    merchant: str | None
    note: str | None
    source: TransactionSource


class TransactionIn(BaseModel):
    kind: TransactionKind = TransactionKind.EXPENSE
    amount_paise: Paise
    occurred_at: AwareDatetime
    account_id: int
    category_id: int | None = None
    merchant: Merchant | None = None
    note: Note | None = None


class TransactionPatch(BaseModel):
    """Only fields that are sent are changed; send `category_id: null` to uncategorise."""

    kind: TransactionKind | None = None
    amount_paise: Paise | None = None
    occurred_at: AwareDatetime | None = None
    account_id: int | None = None
    category_id: int | None = None
    merchant: Merchant | None = None
    note: Note | None = None


class BudgetAlert(BaseModel):
    category_id: int
    name: str
    level: Literal["warning", "over"]  # crossed 80%, or reached 100%
    spent_paise: int
    amount_paise: int
    message: str


class TransactionSaved(TransactionOut):
    """A new transaction plus any budgets it pushed past 80% or 100%."""

    alerts: list[BudgetAlert] = []


class TransactionPage(BaseModel):
    items: list[TransactionOut]
    total: int


# ---------- Budgets ----------


class BudgetOut(ORM):
    category_id: int
    amount_paise: int


class BudgetIn(BaseModel):
    amount_paise: Paise


# ---------- Recurring bills (M4) ----------

RemindDays = Annotated[int, Field(ge=0, le=30)]


class RecurringOut(ORM):
    id: int
    name: str
    amount_paise: int | None
    category_id: int | None
    account_id: int | None
    cadence: Cadence
    next_due_on: date
    remind_days_before: int
    active: bool


class RecurringIn(BaseModel):
    name: Name
    amount_paise: Paise | None = None  # None for bills that vary (electricity)
    category_id: int | None = None
    account_id: int | None = None
    cadence: Cadence = Cadence.MONTHLY
    next_due_on: date
    remind_days_before: RemindDays = 1
    active: bool = True


class RecurringPatch(BaseModel):
    """Only fields that are sent are changed; send `amount_paise: null` for a varying bill."""

    name: Name | None = None
    amount_paise: Paise | None = None
    category_id: int | None = None
    account_id: int | None = None
    cadence: Cadence | None = None
    next_due_on: date | None = None
    remind_days_before: RemindDays | None = None
    active: bool | None = None


class PaidIn(BaseModel):
    amount_paise: Paise | None = None  # this time's amount, if different or the bill varies
    account_id: int | None = None


class PaidOut(BaseModel):
    transaction: TransactionSaved
    rule: RecurringOut


# ---------- Summary ----------


class CategorySpend(BaseModel):
    category_id: int | None
    name: str
    spent_paise: int


class BudgetStatus(BaseModel):
    category_id: int
    name: str
    amount_paise: int
    spent_paise: int


class DailySpend(BaseModel):
    day: date
    expense_paise: int


class Summary(BaseModel):
    month: str
    income_paise: int
    expense_paise: int
    previous_expense_paise: int
    by_category: list[CategorySpend]
    budgets: list[BudgetStatus]
    daily: list[DailySpend]


# ---------- Voice and typed commands (M2) ----------

CommandText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class CommandIn(BaseModel):
    text: CommandText
    # The earlier utterance when answering a follow-up ("How much was it?" -> "450").
    previous: CommandText | None = None
    # "voice" when the browser transcribed it (no server speech-to-text), else typed.
    via: Literal["voice", "text"] = "text"


ActionTool = Literal[
    "add_transaction", "set_budget", "create_reminder", "delete_transaction", "edit_transaction"
]


class PendingActionOut(BaseModel):
    id: int
    tool: ActionTool
    data: dict[str, Any]
    expires_at: datetime


class AnswerItem(BaseModel):
    label: str
    amount_paise: int
    limit_paise: int | None = None  # the budget, for budget answers


class AnswerOut(BaseModel):
    total_paise: int | None
    items: list[AnswerItem]


class CommandOut(BaseModel):
    status: Literal["proposal", "answer", "clarify", "unsupported"]
    transcript: str
    message: str
    parser: str
    action: PendingActionOut | None = None
    answer: AnswerOut | None = None  # for questions; `message` is the spoken answer


class ConfirmIn(BaseModel):
    """Corrections made on the confirm card. Only sent fields replace the proposal's."""

    kind: TransactionKind | None = None
    amount_paise: Paise | None = None
    category_id: int | None = None
    account_id: int | None = None
    occurred_at: AwareDatetime | None = None
    merchant: Merchant | None = None
    # Bills (create_reminder)
    name: Name | None = None
    cadence: Cadence | None = None
    next_due_on: date | None = None
    remind_days_before: RemindDays | None = None


class ConfirmOut(BaseModel):
    tool: ActionTool
    message: str
    transaction: TransactionOut | None = None
    budget: BudgetOut | None = None
    recurring: RecurringOut | None = None
    alerts: list[BudgetAlert] = []


class VoiceStatus(BaseModel):
    server_stt: bool
    llm: list[str]
    receipts: bool  # a vision model is configured, so photos can be read


# ---------- Statement import (M5) ----------

ImportStatus = Literal["new", "match", "duplicate", "transfer"]


class ImportMatch(BaseModel):
    """An entry already in the app (logged by voice or by hand) that looks like this line."""

    transaction_id: int
    occurred_at: datetime
    merchant: str | None
    category_id: int | None
    account_id: int


class ImportRow(BaseModel):
    row: int
    on: date
    kind: TransactionKind
    amount_paise: int
    narration: str
    merchant: str | None
    external_ref: str
    category_id: int | None
    category_source: Literal["history", "alias", "ai"] | None
    status: ImportStatus
    match: ImportMatch | None = None


class ImportPreview(BaseModel):
    account_id: int
    filename: str
    format: str
    rows: list[ImportRow]
    skipped_lines: int
    counts: dict[ImportStatus, int]


class ImportRowIn(BaseModel):
    on: date
    kind: TransactionKind
    amount_paise: Paise
    narration: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""
    merchant: Merchant | None = None
    external_ref: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)
    ]
    category_id: int | None = None
    # Link the line to this existing entry instead of adding a new one.
    link_transaction_id: int | None = None


class ImportCommit(BaseModel):
    account_id: int
    filename: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = ""
    rows: Annotated[list[ImportRowIn], Field(min_length=1, max_length=3000)]


class ImportResult(BaseModel):
    batch_id: int
    created: int
    linked: int
    duplicates: int


class ImportBatchOut(ORM):
    id: int
    account_id: int
    filename: str
    created_count: int
    linked_count: int
    created_at: datetime
