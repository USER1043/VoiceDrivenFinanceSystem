"""Statement import API (M5): preview, dedupe, matching voice entries, confirm, undo."""

import json
from datetime import date

import httpx
from sqlalchemy import select

from app.models import Transaction, User
from app.nlu.llm import LLMProvider
from app.services import imports as service
from app.statements.parse import read_statement
from tests.helpers import account_id, add_txn, category_id

STATEMENT = """Date,Narration,Chq./Ref.No.,Value Dt,Withdrawal Amt.,Deposit Amt.,Closing Balance
01/11/26,UPI-SWIGGY LIMITED-SWIGGY@YESPAY-YESB0YESUPI-412345678901-PAYMENT,,01/11/26,450.00,,10000
02/11/26,NEFT CR-ACME TECHNOLOGIES PVT LTD-SALARY NOV,,02/11/26,,"85,000.00",95000
03/11/26,UPI-RAMESH KUMAR-rameshk@okaxis-UTIB0000123-412345678902-chai,,03/11/26,20.00,,94980
04/11/26,UPI-SHARMA STORES-sharma@ybl-UTIB0000123-412345678903-,,04/11/26,300.00,,94680
05/11/26,NWD-416021XXXXXX1234-S1ANBG12-BANGALORE,,05/11/26,"2,000.00",,92680
"""


def _bank(client) -> int:
    response = client.post("/api/accounts", json={"name": "HDFC", "kind": "bank"})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _preview(client, bank, data=STATEMENT, name="hdfc.csv", **form):
    return client.post(
        "/api/imports/preview",
        files={"file": (name, data.encode() if isinstance(data, str) else data, "text/csv")},
        data={"account_id": str(bank), **form},
    )


def _commit_body(preview, bank, *, link=True):
    rows = []
    for row in preview["rows"]:
        if row["status"] in ("duplicate", "transfer"):
            continue
        rows.append(
            {
                **{k: row[k] for k in ("on", "kind", "amount_paise", "narration", "merchant")},
                "external_ref": row["external_ref"],
                "category_id": row["category_id"],
                "link_transaction_id": row["match"]["transaction_id"]
                if link and row["match"]
                else None,
            }
        )
    return {"account_id": bank, "filename": "hdfc.csv", "rows": rows}


def test_preview_categorises_matches_and_flags_transfers(client, seeded):
    bank = _bank(client)
    # Logged by voice on the UPI account the day after; the statement line should match it.
    chai = add_txn(
        client, seeded, amount_paise=2000, category="Tea & snacks", when="2026-11-04T09:00:00+05:30"
    )
    # Paid at this shop before as Groceries: history beats aliases.
    add_txn(
        client,
        seeded,
        amount_paise=5000,
        merchant="Sharma Stores",
        when="2026-10-01T12:00:00+05:30",
    )

    response = _preview(client, bank)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["format"] == "csv"
    assert body["counts"] == {"new": 3, "match": 1, "duplicate": 0, "transfer": 1}
    rows = {r["merchant"]: r for r in body["rows"]}

    assert rows["Swiggy"]["category_source"] == "alias"
    assert rows["Swiggy"]["category_id"] == category_id(seeded, "Eating out")
    assert rows["Swiggy"]["external_ref"] == "ref:412345678901:dr"
    assert rows["Sharma Stores"]["category_source"] == "history"
    assert rows["Sharma Stores"]["category_id"] == category_id(seeded, "Groceries")
    assert rows["Acme Technologies"]["kind"] == "income"
    assert rows["Ramesh Kumar"]["status"] == "match"
    assert rows["Ramesh Kumar"]["match"]["transaction_id"] == chai["id"]
    assert rows["ATM cash withdrawal"]["status"] == "transfer"
    # Nothing written by a preview.
    assert seeded.scalar(select(Transaction).where(Transaction.account_id == bank)) is None


def test_confirm_imports_links_and_dedupes_on_reimport(client, seeded):
    bank = _bank(client)
    chai = add_txn(
        client, seeded, amount_paise=2000, category="Tea & snacks", when="2026-11-03T09:00:00+05:30"
    )
    preview = _preview(client, bank).json()

    result = client.post("/api/imports", json=_commit_body(preview, bank))
    assert result.status_code == 201, result.text
    assert result.json() | {"batch_id": 0} == {
        "batch_id": 0,
        "created": 3,
        "linked": 1,
        "duplicates": 0,
    }

    imported = seeded.scalars(select(Transaction).where(Transaction.account_id == bank)).all()
    assert {t.source.value for t in imported} == {"import"}
    swiggy = next(t for t in imported if t.merchant == "Swiggy")
    assert swiggy.raw_text.startswith("UPI-SWIGGY")
    assert swiggy.occurred_at.hour == 6 and swiggy.occurred_at.minute == 30  # noon IST in UTC
    seeded.refresh(seeded.get(Transaction, chai["id"]))
    linked = seeded.get(Transaction, chai["id"])
    assert linked.external_ref == "ref:412345678902:dr"
    assert linked.merchant == "Ramesh Kumar"  # filled in from the statement

    # Importing the same statement again changes nothing.
    again = _preview(client, bank).json()
    assert again["counts"] == {"new": 0, "match": 0, "duplicate": 4, "transfer": 1}
    stale = client.post("/api/imports", json=_commit_body(preview, bank))
    assert stale.json()["created"] == 0 and stale.json()["duplicates"] == 4

    history = client.get("/api/imports").json()
    assert history[-1]["created_count"] == 3 and history[-1]["linked_count"] == 1


def test_undo_removes_created_rows_and_unlinks(client, seeded):
    bank = _bank(client)
    chai = add_txn(client, seeded, amount_paise=2000, when="2026-11-03T09:00:00+05:30")
    preview = _preview(client, bank).json()
    batch = client.post("/api/imports", json=_commit_body(preview, bank)).json()["batch_id"]

    assert client.delete(f"/api/imports/{batch}").status_code == 204
    assert seeded.scalar(select(Transaction).where(Transaction.account_id == bank)) is None
    assert seeded.get(Transaction, chai["id"]).external_ref is None
    assert client.get("/api/imports").json() == []
    assert client.delete(f"/api/imports/{batch}").status_code == 404
    # And it can be imported again.
    assert _preview(client, bank).json()["counts"]["duplicate"] == 0


def test_lines_without_reference_get_stable_hash(client, seeded):
    bank = _bank(client)
    csv = "Date,Description,Debit,Credit\n05/11/2026,Chai stall,20,\n05/11/2026,Chai stall,20,\n"
    rows = _preview(client, bank, csv).json()["rows"]
    assert rows[0]["external_ref"].startswith("h:")
    assert rows[1]["external_ref"] == rows[0]["external_ref"] + "#2"
    assert _preview(client, bank, csv).json()["rows"][0]["external_ref"] == rows[0]["external_ref"]


def test_preview_errors(client, seeded):
    bank = _bank(client)
    bad = _preview(client, bank, "just,some\ntext,here\n")
    assert bad.status_code == 422
    assert "columns" in bad.json()["detail"]
    assert _preview(client, 999999).status_code == 404
    huge = _preview(client, bank, b"x" * (5 * 1024 * 1024 + 1))
    assert huge.status_code == 422


def test_confirm_validates_rows(client, seeded):
    bank = _bank(client)
    row = {
        "on": "2026-11-05",
        "kind": "expense",
        "amount_paise": 2000,
        "external_ref": "h:abc",
        "category_id": category_id(seeded, "Salary"),  # income category on an expense
    }
    response = client.post("/api/imports", json={"account_id": bank, "rows": [row]})
    assert response.status_code == 422
    row |= {"category_id": None, "on": "2031-01-01"}
    assert client.post("/api/imports", json={"account_id": bank, "rows": [row]}).status_code == 422
    other = add_txn(client, seeded)
    row |= {"on": "2026-11-05", "link_transaction_id": other["id"] + 1000}
    assert client.post("/api/imports", json={"account_id": bank, "rows": [row]}).status_code == 404


def test_llm_categorises_unknown_payees_with_names_only(seeded):
    user = seeded.scalar(select(User))
    sent = {}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent["user"] = body["messages"][1]["content"]
        args = {"items": [{"payee": "Sharma Stores", "category": "Groceries"}]}
        call = {"function": {"name": "assign_categories", "arguments": json.dumps(args)}}
        return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [call]}}]})

    provider = LLMProvider("groq", "https://llm.test/v1", "k", "m", 5, httpx.MockTransport(handler))
    statement = read_statement(STATEMENT.encode(), "s.csv", date(2026, 12, 12))
    preview = service.preview(seeded, user, account_id(seeded), "s.csv", statement, [provider])
    rows = {r.merchant: r for r in preview.rows}
    assert rows["Sharma Stores"].category_source == "ai"
    assert rows["Sharma Stores"].category_id == category_id(seeded, "Groceries")
    # Only payee names went out: no amounts, dates or references.
    assert "Sharma Stores" in sent["user"]
    assert "300" not in sent["user"] and "412345678903" not in sent["user"]


def test_llm_failure_falls_back_quietly(seeded):
    user = seeded.scalar(select(User))
    provider = LLMProvider(
        "groq",
        "https://llm.test/v1",
        "k",
        "m",
        5,
        httpx.MockTransport(lambda r: httpx.Response(500)),
    )
    statement = read_statement(STATEMENT.encode(), "s.csv", date(2026, 12, 12))
    preview = service.preview(seeded, user, account_id(seeded), "s.csv", statement, [provider])
    assert {r.merchant: r.category_source for r in preview.rows}["Sharma Stores"] is None
