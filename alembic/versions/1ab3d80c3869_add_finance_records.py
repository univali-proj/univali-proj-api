"""Adiciona o registro financeiro de pagamentos e reembolsos."""

from alembic import op
import sqlalchemy as sa

revision: str = "1ab3d80c3869"
down_revision: str | None = "09a2c7fb2758"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "finance_records",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("checkout_order_id", sa.Integer(), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("refund", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("stripe_session_id", sa.String(length=255), nullable=True),
        sa.CheckConstraint(
            "amount >= 0", name=op.f("ck_finance_records_nonnegative_amount")
        ),
        sa.CheckConstraint(
            "NOT refund OR amount > 0", name=op.f("ck_finance_records_positive_refund")
        ),
        sa.CheckConstraint(
            "(refund AND stripe_session_id IS NULL) OR "
            "(NOT refund AND stripe_session_id IS NOT NULL)",
            name=op.f("ck_finance_records_payment_session"),
        ),
        sa.ForeignKeyConstraint(
            ["checkout_order_id"],
            ["checkout_orders.id"],
            name=op.f("fk_finance_records_checkout_order_id_checkout_orders"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_finance_records")),
        sa.UniqueConstraint(
            "checkout_order_id", "refund", name=op.f("uq_finance_records_order_refund")
        ),
        sa.UniqueConstraint(
            "stripe_session_id", name=op.f("uq_finance_records_stripe_session_id")
        ),
    )


def downgrade() -> None:
    op.drop_table("finance_records")
