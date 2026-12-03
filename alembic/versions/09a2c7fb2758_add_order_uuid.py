"""Adiciona um UUID único aos pedidos e preenche os pedidos já pagos."""

from uuid import uuid4

from alembic import op
import sqlalchemy as sa

revision: str = "09a2c7fb2758"
down_revision: str | None = "f891b6ea1647"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    with op.batch_alter_table("checkout_orders") as batch_op:
        batch_op.add_column(sa.Column("uuid", sa.Uuid(), nullable=True))
        batch_op.create_unique_constraint(op.f("uq_checkout_orders_uuid"), ["uuid"])

    orders = sa.table(
        "checkout_orders",
        sa.column("id", sa.Integer()),
        sa.column("paid", sa.Boolean()),
        sa.column("uuid", sa.Uuid()),
    )
    paid_without_uuid = (orders.c.paid.is_(True), orders.c.uuid.is_(None))
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(
            orders.update()
            .where(*paid_without_uuid)
            .values(uuid=sa.func.gen_random_uuid())
        )
    else:
        order_ids = (
            bind.execute(sa.select(orders.c.id).where(*paid_without_uuid))
            .scalars()
            .all()
        )
        for order_id in order_ids:
            bind.execute(
                orders.update().where(orders.c.id == order_id).values(uuid=uuid4())
            )


def downgrade() -> None:
    with op.batch_alter_table("checkout_orders") as batch_op:
        batch_op.drop_constraint(op.f("uq_checkout_orders_uuid"), type_="unique")
        batch_op.drop_column("uuid")
