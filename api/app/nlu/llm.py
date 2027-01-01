"""LLM command parsing through OpenAI-compatible chat completions with tool calling.

Groq and Gemini both expose this API, so one client serves both. The model may only answer
by calling one of the tools below; anything else is treated as a failure and the next
provider (ultimately the rule parser) takes over. Only the utterance and the category and
account names are sent: no amounts, balances or history. Questions are answered from the
database afterwards, so the model never sees the numbers.
"""

import json
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import httpx
from pydantic import ValidationError

from app.config import Settings
from app.models import CategoryKind
from app.nlu.raw import RawCommand
from app.nlu.vocab import Vocabulary


class ProviderError(Exception):
    pass


def _tools(vocab: Vocabulary) -> list[dict[str, Any]]:
    expense = sorted({c.name for c in vocab.of_kind(CategoryKind.EXPENSE)})
    income = sorted({c.name for c in vocab.of_kind(CategoryKind.INCOME)})
    accounts = [a.name for a in vocab.accounts]
    amount = {
        "type": "string",
        "description": "Amount in rupees as digits, e.g. '180' or '1250.50'. 'k' = thousand, "
        "'lakh' = 100000, so '1.5k' -> '1500'.",
    }

    def fn(
        name: str, description: str, props: dict[str, Any], required: list[str]
    ) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": {
                    "type": "object",
                    "properties": props,
                    "required": required,
                    "additionalProperties": False,
                },
            },
        }

    return [
        fn(
            "add_transaction",
            "Record money spent (expense) or received (income).",
            {
                "amount": amount,
                "kind": {"type": "string", "enum": ["expense", "income"]},
                "category": {
                    "type": "string",
                    "description": "Best matching category name, or empty if none fits. "
                    f"Expense: {', '.join(expense)}. Income: {', '.join(income)}.",
                },
                "account": {
                    "type": "string",
                    "description": f"One of {', '.join(accounts)} if the user said how they "
                    "paid (gpay/phonepe/paytm/scan = UPI); otherwise empty.",
                },
                "merchant": {
                    "type": "string",
                    "description": "Shop, app or person paid or received from, if said.",
                },
                "date": {
                    "type": "string",
                    "description": "YYYY-MM-DD if the user named a day (yesterday, Monday); "
                    "otherwise empty for today.",
                },
            },
            ["amount", "kind", "category", "account", "merchant", "date"],
        ),
        fn(
            "set_budget",
            "Set the monthly spending limit for an expense category.",
            {
                "category": {"type": "string", "description": f"One of: {', '.join(expense)}."},
                "amount": amount,
            },
            ["category", "amount"],
        ),
        fn(
            "query_spending",
            "Answer a question about past spending or income, or how a budget is doing.",
            {
                "metric": {
                    "type": "string",
                    "enum": ["total", "top_categories", "top_merchants", "budget"],
                    "description": "total: how much; top_categories: where the money went; "
                    "top_merchants: which shops/apps/people; budget: how much budget is left.",
                },
                "kind": {
                    "type": "string",
                    "enum": ["expense", "income"],
                    "description": "income for earnings/received money, otherwise expense.",
                },
                "category": {
                    "type": "string",
                    "description": "Category name if the question is about one, else empty.",
                },
                "merchant": {
                    "type": "string",
                    "description": "Shop, app or person if asked about one that is not a "
                    "category word, else empty.",
                },
                "account": {
                    "type": "string",
                    "description": f"One of {', '.join(accounts)} if asked, else empty.",
                },
                "period": {
                    "type": "string",
                    "description": "One of today, yesterday, this_week, last_week, this_month, "
                    "last_month, this_year, last_year, last_<N>_days (e.g. last_7_days), or a "
                    "month as YYYY-MM (the most recent one not in the future). Empty means "
                    "this month.",
                },
            },
            ["metric", "kind", "category", "merchant", "account", "period"],
        ),
        fn(
            "create_reminder",
            "Add a recurring bill to be reminded about (rent, recharge, subscription, EMI, SIP).",
            {
                "name": {"type": "string", "description": "Short bill name, e.g. 'Rent'."},
                "amount": {
                    **amount,
                    "description": amount["description"] + " Empty if it varies or was not said.",
                },
                "category": {
                    "type": "string",
                    "description": f"One of: {', '.join(expense)}; or empty.",
                },
                "account": {
                    "type": "string",
                    "description": f"One of {', '.join(accounts)}, or empty.",
                },
                "cadence": {"type": "string", "enum": ["monthly", "weekly", "yearly"]},
                "due_date": {
                    "type": "string",
                    "description": "Next due date as YYYY-MM-DD, today or later (the 5th of "
                    "every month -> the next 5th). Empty if the user did not say when.",
                },
            },
            ["name", "amount", "category", "account", "cadence", "due_date"],
        ),
        fn(
            "undo_last",
            "Delete the most recent entry ('undo', 'delete that', 'remove the last one').",
            {},
            [],
        ),
        fn(
            "edit_last",
            "Correct the most recent entry ('actually it was 200', 'change it to cash', 'it was "
            "yesterday'). Leave fields empty that should not change.",
            {
                "amount": {**amount, "description": amount["description"] + " Empty if unchanged."},
                "category": {"type": "string", "description": "New category name, or empty."},
                "account": {
                    "type": "string",
                    "description": f"One of {', '.join(accounts)}, or empty.",
                },
                "merchant": {"type": "string", "description": "New shop or person, or empty."},
                "date": {"type": "string", "description": "New date as YYYY-MM-DD, or empty."},
            },
            ["amount", "category", "account", "merchant", "date"],
        ),
        fn(
            "clarify",
            "Ask one short question when the amount (or a budget's category) is missing.",
            {"question": {"type": "string"}},
            ["question"],
        ),
        fn(
            "unsupported",
            "Anything else: small talk, account balances, advice, other topics.",
            {"reason": {"type": "string"}},
            ["reason"],
        ),
    ]


def _system_prompt(vocab: Vocabulary, today: date) -> str:
    aliases = "; ".join(f"{c.name}: {', '.join(c.aliases)}" for c in vocab.categories if c.aliases)
    return (
        "You convert one short spoken note or question from a user in India into exactly "
        "one tool call. "
        "Currency is INR. Speech-to-text may contain small errors; use common sense. "
        f"Today is {today:%A, %Y-%m-%d}. "
        "Paying staff (maid, driver) is an expense even if called salary. "
        f"Words the user uses for categories: {aliases}."
    )


def _blank(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def to_raw(name: str, args: dict[str, Any]) -> RawCommand:
    if name == "add_transaction":
        return RawCommand(
            tool="add_transaction",
            amount=_blank(args.get("amount")),
            kind="income" if args.get("kind") == "income" else "expense",
            category=_blank(args.get("category")),
            account=_blank(args.get("account")),
            merchant=_blank(args.get("merchant")),
            date=_blank(args.get("date")),
        )
    if name == "set_budget":
        return RawCommand(
            tool="set_budget",
            category=_blank(args.get("category")),
            amount=_blank(args.get("amount")),
        )
    if name == "query_spending":
        metric = args.get("metric")
        return RawCommand(
            tool="query_spending",
            metric=metric if metric in ("top_categories", "top_merchants", "budget") else "total",
            kind="income" if args.get("kind") == "income" else "expense",
            category=_blank(args.get("category")),
            merchant=_blank(args.get("merchant")),
            account=_blank(args.get("account")),
            period=_blank(args.get("period")),
        )
    if name == "create_reminder":
        cadence = args.get("cadence")
        return RawCommand(
            tool="create_reminder",
            name=_blank(args.get("name")),
            amount=_blank(args.get("amount")),
            category=_blank(args.get("category")),
            account=_blank(args.get("account")),
            cadence=cadence if cadence in ("weekly", "yearly") else "monthly",
            date=_blank(args.get("due_date")),
        )
    if name == "undo_last":
        return RawCommand(tool="undo_last")
    if name == "edit_last":
        return RawCommand(
            tool="edit_last",
            amount=_blank(args.get("amount")),
            category=_blank(args.get("category")),
            account=_blank(args.get("account")),
            merchant=_blank(args.get("merchant")),
            date=_blank(args.get("date")),
        )
    if name == "clarify":
        return RawCommand(tool="clarify", question=_blank(args.get("question")))
    if name == "unsupported":
        return RawCommand(
            tool="unsupported",
            question="I can log spending and answer questions like "
            "“how much did I spend on food this month?”",
        )
    raise ProviderError(f"unknown tool {name!r}")


@dataclass
class LLMProvider:
    name: str
    base_url: str
    api_key: str
    model: str
    timeout: float
    transport: httpx.BaseTransport | None = None  # injected in tests
    extra: dict[str, Any] = field(default_factory=dict)  # provider-specific request fields

    def tool_call(self, body: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        try:
            with httpx.Client(timeout=self.timeout, transport=self.transport) as client:
                response = client.post(
                    f"{self.base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json={"model": self.model, "temperature": 0, **self.extra, **body},
                )
            response.raise_for_status()
            call = response.json()["choices"][0]["message"]["tool_calls"][0]["function"]
            args = json.loads(call["arguments"] or "{}")
            if not isinstance(args, dict):
                raise ProviderError("tool arguments are not an object")
            return str(call["name"]), args
        except ProviderError:
            raise
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            # Never include the response body: it may echo the request.
            raise ProviderError(f"{self.name}: {type(exc).__name__}") from exc

    def parse(self, text: str, vocab: Vocabulary, today: date) -> RawCommand:
        name, args = self.tool_call(
            {
                "messages": [
                    {"role": "system", "content": _system_prompt(vocab, today)},
                    {"role": "user", "content": text},
                ],
                "tools": _tools(vocab),
                "tool_choice": "required",
            }
        )
        try:
            return to_raw(name, args)
        except ValidationError as exc:
            raise ProviderError(f"{self.name}: {type(exc).__name__}") from exc

    def categorise(self, merchants: list[str], categories: list[str]) -> dict[str, str]:
        """Best category name for each payee on a bank statement (M5 import).

        Only payee names and category names are sent: no amounts, dates or references.
        """
        tool = {
            "type": "function",
            "function": {
                "name": "assign_categories",
                "description": "Give each payee the best matching category, or empty if unsure.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "items": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "payee": {"type": "string"},
                                    "category": {"type": "string"},
                                },
                                "required": ["payee", "category"],
                                "additionalProperties": False,
                            },
                        }
                    },
                    "required": ["items"],
                    "additionalProperties": False,
                },
            },
        }
        prompt = (
            "These are payees from an Indian bank statement (UPI, cards, transfers). For each "
            "one pick the best category from this list, or leave it empty if a person's name "
            "or unclear: " + "; ".join(categories) + ". Answer with one item per payee."
        )
        _, args = self.tool_call(
            {
                "messages": [
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": "\n".join(merchants)},
                ],
                "tools": [tool],
                "tool_choice": "required",
            }
        )
        items = args.get("items")
        if not isinstance(items, list):
            raise ProviderError(f"{self.name}: no items")
        result: dict[str, str] = {}
        for item in items:
            if isinstance(item, dict):
                payee, category = item.get("payee"), item.get("category")
                if isinstance(payee, str) and isinstance(category, str) and category.strip():
                    result[payee.strip().lower()] = category.strip()
        return result


def provider_from_settings(settings: Settings, name: str) -> LLMProvider | None:
    if name == "groq" and settings.groq_api_key:
        return LLMProvider(
            "groq",
            settings.groq_base_url,
            settings.groq_api_key,
            settings.groq_llm_model,
            settings.ai_timeout_seconds,
        )
    if name == "gemini" and settings.gemini_api_key:
        return LLMProvider(
            "gemini",
            settings.gemini_base_url,
            settings.gemini_api_key,
            settings.gemini_llm_model,
            settings.ai_timeout_seconds,
        )
    return None


def configured_providers(settings: Settings) -> list[LLMProvider]:
    return [p for name in ("groq", "gemini") if (p := provider_from_settings(settings, name))]
