"""Adiciona a opção de entrega e o endereço ao pedido."""

from alembic import op
import sqlalchemy as sa

revision: str = "d67f94cef425"
down_revision: str | None = "c56e83bde314"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    with op.batch_alter_table("checkout_orders") as batch_op:
        batch_op.add_column(
            sa.Column(
                "delivery", sa.Boolean(), nullable=False, server_default=sa.false()
            )
        )
        batch_op.add_column(sa.Column("address", sa.Text(), nullable=True))
        batch_op.create_check_constraint(
            op.f("ck_checkout_orders_delivery_address"),
            "NOT delivery OR address IS NOT NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("checkout_orders") as batch_op:
        batch_op.drop_constraint(
            op.f("ck_checkout_orders_delivery_address"), type_="check"
        )
        batch_op.drop_column("address")
        batch_op.drop_column("delivery")
