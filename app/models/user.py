from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, Enum, Integer, String, Text, true
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

if TYPE_CHECKING:
    from app.models.product import CheckoutOrder


class UserRole(StrEnum):
    USER = "user"
    ADMIN = "admin"


class User(Base):
    """Usuário persistido; password deve conter apenas o hash da senha."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    password: Mapped[str] = mapped_column(Text, nullable=False)
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    role: Mapped[UserRole] = mapped_column(
        Enum(UserRole, name="user_role", native_enum=False, create_constraint=True, values_callable=lambda roles: [role.value for role in roles],),
        nullable=False,
        default=UserRole.USER,
        server_default=UserRole.USER.value,
    )
    stripe_id: Mapped[str | None] = mapped_column(String(255), unique=True, nullable=True)
    checkout_orders: Mapped[list[CheckoutOrder]] = relationship(back_populates="user")
