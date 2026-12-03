"""Adiciona as datas de pagamento e cancelamento ao pedido."""

from alembic import op
import sqlalchemy as sa

revision: str = "f891b6ea1647"
down_revision: str | None = "e780a5df0536"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    with op.batch_alter_table("checkout_orders") as batch_op:
        batch_op.add_column(
            sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(
            sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True)
        )


def downgrade() -> None:
    with op.batch_alter_table("checkout_orders") as batch_op:
        batch_op.drop_column("cancelled_at")
        batch_op.drop_column("paid_at")
