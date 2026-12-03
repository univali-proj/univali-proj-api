"""Reserva tentativas de criação de sessões Stripe."""

from alembic import context, op
import sqlalchemy as sa

revision: str = "2bc4e91d4970"
down_revision: str | None = "1ab3d80c3869"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "checkout_session_reservations",
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("parameters", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["checkout_orders.id"],
            name=op.f("fk_checkout_session_reservations_order_id_checkout_orders"),
        ),
        sa.PrimaryKeyConstraint(
            "order_id", name=op.f("pk_checkout_session_reservations")
        ),
        sa.UniqueConstraint(
            "idempotency_key",
            name=op.f("uq_checkout_session_reservations_idempotency_key"),
        ),
    )


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError(
            "Não é possível verificar reservas pendentes na migração offline."
        )
    if (
        op.get_bind()
        .execute(sa.text("SELECT COUNT(*) FROM checkout_session_reservations"))
        .scalar_one()
    ):
        raise RuntimeError(
            "Resolva as reservas de checkout pendentes antes de reverter a migração."
        )
    op.drop_table("checkout_session_reservations")
