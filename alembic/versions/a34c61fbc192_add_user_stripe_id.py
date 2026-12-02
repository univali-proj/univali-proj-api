"""Adiciona o identificador do cliente Stripe aos usuários."""

from alembic import op
import sqlalchemy as sa

revision: str = "a34c61fbc192"
down_revision: str | None = "7886763cca61"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch_op:
        batch_op.add_column(sa.Column("stripe_id", sa.String(length=255), nullable=True))
        batch_op.create_unique_constraint(op.f("uq_users_stripe_id"), ["stripe_id"])


def downgrade() -> None:
    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_constraint(op.f("uq_users_stripe_id"), type_="unique")
        batch_op.drop_column("stripe_id")
