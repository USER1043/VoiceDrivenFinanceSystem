"""receipt photos as a transaction source

Revision ID: 0006
Revises: 0005
Create Date: 2027-01-01

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NAME = op.f("ck_transactions_transaction_source")


def _allow(*sources: str) -> None:
    op.drop_constraint(NAME, "transactions", type_="check")
    values = ", ".join(f"'{s}'" for s in sources)
    op.create_check_constraint(NAME, "transactions", f"source IN ({values})")


def upgrade() -> None:
    _allow("voice", "text", "manual", "import", "receipt")


def downgrade() -> None:
    op.execute("UPDATE transactions SET source = 'manual' WHERE source = 'receipt'")
    _allow("voice", "text", "manual", "import")
