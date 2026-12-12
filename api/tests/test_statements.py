"""Statement reading (M5): narrations, CSV/Excel/HTML/PDF layouts. No database needed."""

import io
from datetime import date, datetime

import pytest

from app.statements.narration import read_narration
from app.statements.parse import (
    StatementError,
    parse_amount,
    parse_date,
    parse_text,
    read_statement,
)

TODAY = date(2026, 12, 12)


@pytest.mark.parametrize(
    ("text", "merchant", "reference", "channel"),
    [
        ("UPI/DR/412345678901/SWIGGY/YESB/swiggy@yespay/Payment", "Swiggy", "412345678901", "upi"),
        (
            "UPI-SWIGGY LIMITED-SWIGGY@YESPAY-YESB0YESUPI-412345678901-PAYMENT",
            "Swiggy",
            "412345678901",
            "upi",
        ),
        (
            "UPI/412345678901/Payment from Ph/rameshk@ybl/AXIS BANK",
            "Rameshk",
            "412345678901",
            "upi",
        ),
        ("UPI/P2M/412345678901/ZOMATO LTD/HDFC BANK", "Zomato", "412345678901", "upi"),
        (
            "TO TRANSFER-UPI/DR/412345678901/BigBasket/HDFC/bigbasket@hdfcbank/Order",
            "Bigbasket",
            "412345678901",
            "upi",
        ),
        ("UPI/DR/412345678999/9876543210/SBIN/9876543210@paytm/NA", None, "412345678999", "upi"),
        ("POS 416021XXXXXX1234 AMAZON PAY INDIA", "Amazon Pay", None, "card"),
        (
            "NEFT-HDFCN52026111512345-ACME TECHNOLOGIES PVT LTD-SALARY NOV",
            "Acme Technologies",
            "HDFCN52026111512345",
            "neft",
        ),
        ("Swiggy Bangalore", "Swiggy Bangalore", None, "other"),
    ],
)
def test_reads_narrations(text, merchant, reference, channel):
    n = read_narration(text)
    assert (n.merchant, n.reference, n.channel) == (merchant, reference, channel)


def test_atm_withdrawal_is_a_transfer():
    n = read_narration("NWD-416021XXXXXX1234-S1ANBG12-BANGALORE")
    assert n.is_cash_withdrawal and n.channel == "atm"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("05/11/2026", date(2026, 11, 5)),
        ("05-11-26", date(2026, 11, 5)),
        ("05.11.2026", date(2026, 11, 5)),
        ("2026-11-05", date(2026, 11, 5)),
        ("05-Nov-2026", date(2026, 11, 5)),
        ("05 Nov 26", date(2026, 11, 5)),
        ("5 November 2026", date(2026, 11, 5)),
        ("Nov 05, 2026", date(2026, 11, 5)),
        ("05/11/2026 10:42:01", date(2026, 11, 5)),
        (datetime(2026, 11, 5, 9, 0), date(2026, 11, 5)),
        ("31/02/2026", None),
        ("Opening balance", None),
    ],
)
def test_parse_date(value, expected):
    assert parse_date(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1,234.50", (123450, None, False)),
        ("1,23,456.5", (12345650, None, False)),
        ("-180.00", (18000, None, True)),
        ("(99.99)", (9999, None, True)),
        ("450.00 Cr", (45000, "cr", False)),
        ("450.00Dr", (45000, "dr", False)),
        ("₹ 20", (2000, None, False)),
        (180.0, (18000, None, False)),
        (-0.1, (10, None, True)),
        ("", None),
        ("-", None),
        ("0.00", None),
        ("abc", None),
    ],
)
def test_parse_amount(value, expected):
    assert parse_amount(value) == expected


HDFC_CSV = """HDFC BANK Ltd. Statement of account
Account No : XXXXXXXX1234

Date,Narration,Chq./Ref.No.,Value Dt,Withdrawal Amt.,Deposit Amt.,Closing Balance
01/11/26,UPI-SWIGGY LIMITED-SWIGGY@YESPAY-YESB0YESUPI-412345678901-PAYMENT,0000412345678901,01/11/26,450.00,,10000.00
02/11/26,NEFT CR-ACME TECHNOLOGIES PVT LTD-SALARY NOV,HDFCN52026,02/11/26,,"85,000.00","95,000.00"
03/11/26,UPI-RAMESH KUMAR-rameshk@okaxis-UTIB0000123-412345678902-chai,0000412345678902,03/11/26,20.00,,94980.00
04/11/26,UPI-DMART-dmart@icici-ICIC0000001-412345678903-,0000412345678903,04/11/26,"1,250.50",,93729.50
,GROCERIES MONTHLY,,,,,
,,,,,,
Total,,,,"1,720.50","85,000.00",
"""


def test_reads_hdfc_style_csv():
    statement = read_statement(HDFC_CSV.encode(), "hdfc.csv", TODAY)
    assert statement.format == "csv"
    lines = statement.lines
    assert [(line.on.day, line.kind, line.amount_paise) for line in lines] == [
        (1, "expense", 45000),
        (2, "income", 8500000),
        (3, "expense", 2000),
        (4, "expense", 125050),
    ]
    assert lines[3].narration.endswith("GROCERIES MONTHLY")  # wrapped description
    assert lines[0].row == 5
    assert statement.skipped == 0


def test_reads_single_amount_column_with_dr_cr():
    csv = (
        "Transaction Date,Description,Amount,Dr / Cr,Balance\n"
        "05-11-2026,UPI/DR/412345678901/SWIGGY/YESB/swiggy@yespay/Payment,180.00,DR,1000\n"
        "06-11-2026,UPI/CR/512345678901/ANITA/SBIN/anita@ybl/share,500.00,CR,1500\n"
    )
    lines = read_statement(csv.encode(), "kotak.csv", TODAY).lines
    assert [(line.kind, line.amount_paise) for line in lines] == [
        ("expense", 18000),
        ("income", 50000),
    ]


def test_signed_amounts_and_card_statements():
    signed = "Date;Details;Amount\n2026-11-05;Swiggy;-180.00\n2026-11-06;Refund;50.00\n"
    lines = read_statement(signed.encode(), "x.csv", TODAY).lines
    assert [line.kind for line in lines] == ["expense", "income"]

    card = "Date,Transaction Details,Amount (in Rs.)\n05/11/2026,SWIGGY BANGALORE,450.00\n"
    card += "06/11/2026,PAYMENT RECEIVED,450.00 Cr\n"
    lines = read_statement(card.encode(), "card.csv", TODAY).lines
    assert [line.kind for line in lines] == ["expense", "income"]


def test_rejects_files_without_columns_or_rows():
    with pytest.raises(StatementError, match="columns"):
        read_statement(b"hello,world\n1,2\n", "x.csv", TODAY)
    with pytest.raises(StatementError, match="No transactions"):
        read_statement(b"Date,Narration,Debit,Credit\n", "x.csv", TODAY)
    with pytest.raises(StatementError, match="empty"):
        read_statement(b"  ", "x.csv", TODAY)


def test_ignores_future_dates_and_counts_unreadable_rows():
    csv = (
        "Date,Narration,Debit,Credit\n05/11/2026,Chai,20,\n05/11/2030,Typo,30,\n"
        "not a date,Thing,40,\n"
    )
    statement = read_statement(csv.encode(), "x.csv", TODAY)
    assert len(statement.lines) == 1
    assert statement.skipped == 2


def test_reads_xlsx():
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet.append(["State Bank of India"])
    sheet.append(["Txn Date", "Value Date", "Description", "Ref No./Cheque No.", "Debit", "Credit"])
    sheet.append(
        [
            datetime(2026, 11, 5),
            datetime(2026, 11, 5),
            "TO TRANSFER-UPI/DR/412345678901/X",
            "",
            99.5,
            None,
        ]
    )
    sheet.append(["06 Nov 2026", "06 Nov 2026", "BY TRANSFER-NEFT", "N123", None, "1,000.00"])
    buffer = io.BytesIO()
    book.save(buffer)
    statement = read_statement(buffer.getvalue(), "sbi.xlsx", TODAY)
    assert statement.format == "xlsx"
    assert [(line.on, line.kind, line.amount_paise) for line in statement.lines] == [
        (date(2026, 11, 5), "expense", 9950),
        (date(2026, 11, 6), "income", 100000),
    ]
    assert statement.lines[1].reference == "N123"


def test_reads_html_saved_as_xls():
    html = (
        "<html><table><tr><th>Tran Date</th><th>PARTICULARS</th><th>DR</th><th>CR</th></tr>"
        "<tr><td>05-11-2026</td><td>UPI/P2M/412345678901/ZOMATO</td><td>250.00</td><td></td></tr>"
        "</table></html>"
    )
    statement = read_statement(html.encode(), "axis.xls", TODAY)
    assert statement.format == "html"
    assert statement.lines[0].amount_paise == 25000


PDF_TEXT = [
    "Statement of Account",
    "Opening Balance                                   10,000.00",
    "Date        Narration                             Withdrawal   Deposit    Balance",
    "01/11/2026  UPI/DR/412345678901/SWIGGY/YESB           450.00              9,550.00",
    "02/11/2026  NEFT CR ACME TECHNOLOGIES                         85,000.00  94,550.00",
    "            SALARY NOV",
    "03/11/2026  UPI/DR/412345678902/RAMESH KUMAR/           20.00              94,530.00",
    "Page 1 of 2",
    "04-11-2026  CARD PAYMENT RECEIVED                   1,000.00 Cr",
]


def test_parses_pdf_text_lines():
    lines, skipped = parse_text(PDF_TEXT, TODAY)
    assert skipped == 0
    assert [(line.on.day, line.kind, line.amount_paise) for line in lines] == [
        (1, "expense", 45000),
        (2, "income", 8500000),
        (3, "expense", 2000),
        (4, "income", 100000),
    ]
    assert "SALARY NOV" in lines[1].narration
    assert "85,000" not in lines[1].narration


def _pdf(lines: list[str]) -> bytes:
    """A minimal one-page PDF with the given text lines (Helvetica)."""
    content = (
        "BT /F1 9 Tf 10 TL 20 800 Td "
        + " ".join(
            "(" + line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ") Tj T*"
            for line in lines
        )
        + " ET"
    )
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(content)} >>\nstream\n{content}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return out


def test_reads_a_text_pdf():
    statement = read_statement(_pdf(PDF_TEXT), "statement.pdf", TODAY)
    assert statement.format == "pdf"
    assert [line.amount_paise for line in statement.lines] == [45000, 8500000, 2000, 100000]


def test_password_protected_pdf():
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(_pdf(PDF_TEXT))))
    writer.encrypt("ABCD1234", algorithm="AES-128")
    buffer = io.BytesIO()
    writer.write(buffer)
    data = buffer.getvalue()
    with pytest.raises(StatementError, match="password-protected"):
        read_statement(data, "s.pdf", TODAY)
    with pytest.raises(StatementError, match="didn't work"):
        read_statement(data, "s.pdf", TODAY, password="wrong")
    assert len(read_statement(data, "s.pdf", TODAY, password="ABCD1234").lines) == 4


def test_garbage_pdf_is_a_friendly_error():
    with pytest.raises(StatementError):
        read_statement(b"%PDF-1.4 nonsense", "s.pdf", TODAY)
