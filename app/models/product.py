from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
    Uuid,
    false,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

if TYPE_CHECKING:
    from app.models.user import User


class CakeSize(Base):
    __tablename__ = "cake_sizes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    stripe_id: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    price: Mapped[Price | None] = relationship(back_populates="cake_size")
    orders: Mapped[list[CheckoutOrder]] = relationship(back_populates="cake_size")


class CakeFlavor(Base):
    __tablename__ = "cake_flavors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    orders: Mapped[list[CheckoutOrder]] = relationship(back_populates="cake_flavor")


class CakeDecoration(Base):
    __tablename__ = "cake_decorations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    stripe_id: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    price: Mapped[Price | None] = relationship(back_populates="cake_decoration")
    orders: Mapped[list[CheckoutOrder]] = relationship(back_populates="cake_decoration")


class Accompaniment(Base):
    __tablename__ = "accompaniments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    stripe_id: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    price: Mapped[Price | None] = relationship(back_populates="accompaniment")
    orders: Mapped[list[CheckoutOrder]] = relationship(back_populates="accompaniment")


class Price(Base):
    __tablename__ = "prices"
    __table_args__ = (
        CheckConstraint(
            "(cake_size_id IS NOT NULL AND cake_decoration_id IS NULL "
            "AND accompaniment_id IS NULL) OR "
            "(cake_size_id IS NULL AND cake_decoration_id IS NOT NULL "
            "AND accompaniment_id IS NULL) OR "
            "(cake_size_id IS NULL AND cake_decoration_id IS NULL "
            "AND accompaniment_id IS NOT NULL)",
            name="exactly_one_product",
        ),
        CheckConstraint("amount >= 0", name="nonnegative_amount"),
        CheckConstraint("currency = 'brl'", name="brl_currency"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cake_size_id: Mapped[int | None] = mapped_column(
        ForeignKey("cake_sizes.id"), unique=True
    )
    cake_decoration_id: Mapped[int | None] = mapped_column(
        ForeignKey("cake_decorations.id"), unique=True
    )
    accompaniment_id: Mapped[int | None] = mapped_column(
        ForeignKey("accompaniments.id"), unique=True
    )
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default="brl", server_default="brl"
    )
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    stripe_id: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    cake_size: Mapped[CakeSize | None] = relationship(back_populates="price")
    cake_decoration: Mapped[CakeDecoration | None] = relationship(
        back_populates="price"
    )
    accompaniment: Mapped[Accompaniment | None] = relationship(back_populates="price")


class CheckoutOrder(Base):
    __tablename__ = "checkout_orders"
    __table_args__ = (
        CheckConstraint(
            "(accompaniment_id IS NULL AND accompaniment_quantity IS NULL) OR "
            "(accompaniment_id IS NOT NULL AND accompaniment_quantity IS NOT NULL "
            "AND accompaniment_quantity > 0)",
            name="accompaniment_quantity",
        ),
        CheckConstraint(
            "NOT delivery OR address IS NOT NULL",
            name="delivery_address",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    uuid: Mapped[UUID | None] = mapped_column(Uuid, unique=True)
    cake_size_id: Mapped[int] = mapped_column(
        ForeignKey("cake_sizes.id"), nullable=False
    )
    cake_flavor_id: Mapped[int] = mapped_column(
        ForeignKey("cake_flavors.id"), nullable=False
    )
    cake_decoration_id: Mapped[int | None] = mapped_column(
        ForeignKey("cake_decorations.id")
    )
    accompaniment_id: Mapped[int | None] = mapped_column(
        ForeignKey("accompaniments.id")
    )
    accompaniment_quantity: Mapped[int | None] = mapped_column(Integer)
    delivery: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    address: Mapped[str | None] = mapped_column(Text)
    stripe_id: Mapped[str | None] = mapped_column(String(255), unique=True)
    paid: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    user: Mapped[User] = relationship(back_populates="checkout_orders")
    cake_size: Mapped[CakeSize] = relationship(back_populates="orders")
    cake_flavor: Mapped[CakeFlavor] = relationship(back_populates="orders")
    cake_decoration: Mapped[CakeDecoration | None] = relationship(
        back_populates="orders"
    )
    accompaniment: Mapped[Accompaniment | None] = relationship(back_populates="orders")
    session_attempts: Mapped[list[CheckoutSessionAttempt]] = relationship(
        back_populates="order"
    )


class CheckoutSessionAttempt(Base):
    __tablename__ = "checkout_session_attempts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("checkout_orders.id"), nullable=False
    )
    stripe_id: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    order: Mapped[CheckoutOrder] = relationship(back_populates="session_attempts")


class CheckoutSessionReservation(Base):
    __tablename__ = "checkout_session_reservations"

    order_id: Mapped[int] = mapped_column(
        ForeignKey("checkout_orders.id"), primary_key=True
    )
    idempotency_key: Mapped[str] = mapped_column(
        String(255), unique=True, nullable=False
    )
    parameters: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
