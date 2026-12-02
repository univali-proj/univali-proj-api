"""Adiciona os modelos de produtos e pedidos."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c56e83bde314"
down_revision: Union[str, Sequence[str], None] = "b45d72acd203"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "accompaniments",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("stripe_id", sa.String(length=255), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_accompaniments")),
        sa.UniqueConstraint("stripe_id", name=op.f("uq_accompaniments_stripe_id")),
    )
    op.create_table(
        "cake_decorations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("stripe_id", sa.String(length=255), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cake_decorations")),
        sa.UniqueConstraint("stripe_id", name=op.f("uq_cake_decorations_stripe_id")),
    )
    op.create_table(
        "cake_flavors",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cake_flavors")),
    )
    op.create_table(
        "cake_sizes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("stripe_id", sa.String(length=255), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cake_sizes")),
        sa.UniqueConstraint("stripe_id", name=op.f("uq_cake_sizes_stripe_id")),
    )
    op.create_table(
        "checkout_orders",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("cake_size_id", sa.Integer(), nullable=False),
        sa.Column("cake_flavor_id", sa.Integer(), nullable=False),
        sa.Column("cake_decoration_id", sa.Integer(), nullable=True),
        sa.Column("accompaniment_id", sa.Integer(), nullable=True),
        sa.Column("accompaniment_quantity", sa.Integer(), nullable=True),
        sa.Column("stripe_id", sa.String(length=255), nullable=True),
        sa.Column("paid", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.CheckConstraint(
            "(accompaniment_id IS NULL AND accompaniment_quantity IS NULL) OR "
            "(accompaniment_id IS NOT NULL AND accompaniment_quantity IS NOT NULL "
            "AND accompaniment_quantity > 0)",
            name=op.f("ck_checkout_orders_accompaniment_quantity"),
        ),
        sa.ForeignKeyConstraint(
            ["accompaniment_id"],
            ["accompaniments.id"],
            name=op.f("fk_checkout_orders_accompaniment_id_accompaniments"),
        ),
        sa.ForeignKeyConstraint(
            ["cake_decoration_id"],
            ["cake_decorations.id"],
            name=op.f("fk_checkout_orders_cake_decoration_id_cake_decorations"),
        ),
        sa.ForeignKeyConstraint(
            ["cake_flavor_id"],
            ["cake_flavors.id"],
            name=op.f("fk_checkout_orders_cake_flavor_id_cake_flavors"),
        ),
        sa.ForeignKeyConstraint(
            ["cake_size_id"],
            ["cake_sizes.id"],
            name=op.f("fk_checkout_orders_cake_size_id_cake_sizes"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_checkout_orders_user_id_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_checkout_orders")),
        sa.UniqueConstraint("stripe_id", name=op.f("uq_checkout_orders_stripe_id")),
    )
    op.create_table(
        "prices",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("cake_size_id", sa.Integer(), nullable=True),
        sa.Column("cake_decoration_id", sa.Integer(), nullable=True),
        sa.Column("accompaniment_id", sa.Integer(), nullable=True),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column(
            "currency", sa.String(length=3), server_default="brl", nullable=False
        ),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("stripe_id", sa.String(length=255), nullable=False),
        sa.CheckConstraint("currency = 'brl'", name=op.f("ck_prices_brl_currency")),
        sa.CheckConstraint(
            "(cake_size_id IS NOT NULL AND cake_decoration_id IS NULL "
            "AND accompaniment_id IS NULL) OR "
            "(cake_size_id IS NULL AND cake_decoration_id IS NOT NULL "
            "AND accompaniment_id IS NULL) OR "
            "(cake_size_id IS NULL AND cake_decoration_id IS NULL "
            "AND accompaniment_id IS NOT NULL)",
            name=op.f("ck_prices_exactly_one_product"),
        ),
        sa.CheckConstraint("amount >= 0", name=op.f("ck_prices_nonnegative_amount")),
        sa.ForeignKeyConstraint(
            ["accompaniment_id"],
            ["accompaniments.id"],
            name=op.f("fk_prices_accompaniment_id_accompaniments"),
        ),
        sa.ForeignKeyConstraint(
            ["cake_decoration_id"],
            ["cake_decorations.id"],
            name=op.f("fk_prices_cake_decoration_id_cake_decorations"),
        ),
        sa.ForeignKeyConstraint(
            ["cake_size_id"],
            ["cake_sizes.id"],
            name=op.f("fk_prices_cake_size_id_cake_sizes"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_prices")),
        sa.UniqueConstraint(
            "accompaniment_id", name=op.f("uq_prices_accompaniment_id")
        ),
        sa.UniqueConstraint(
            "cake_decoration_id", name=op.f("uq_prices_cake_decoration_id")
        ),
        sa.UniqueConstraint("cake_size_id", name=op.f("uq_prices_cake_size_id")),
        sa.UniqueConstraint("stripe_id", name=op.f("uq_prices_stripe_id")),
    )
    op.create_table(
        "checkout_session_attempts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("stripe_id", sa.String(length=255), nullable=False),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["checkout_orders.id"],
            name=op.f("fk_checkout_session_attempts_order_id_checkout_orders"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_checkout_session_attempts")),
        sa.UniqueConstraint(
            "stripe_id", name=op.f("uq_checkout_session_attempts_stripe_id")
        ),
    )


def downgrade() -> None:
    op.drop_table("checkout_session_attempts")
    op.drop_table("prices")
    op.drop_table("checkout_orders")
    op.drop_table("cake_sizes")
    op.drop_table("cake_flavors")
    op.drop_table("cake_decorations")
    op.drop_table("accompaniments")
