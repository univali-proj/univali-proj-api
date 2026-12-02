"""Cria o administrador inicial."""

from typing import Annotated

from alembic import context, op
from pydantic import EmailStr, Field, TypeAdapter, ValidationError
from pwdlib import PasswordHash
import sqlalchemy as sa

from app.core.config import get_settings

revision: str = "b45d72acd203"
down_revision: str | None = "a34c61fbc192"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("A migração do administrador exige uma conexão com o banco.")

    settings = get_settings()
    if not settings.ADMIN_EMAIL or not settings.ADMIN_PASSWORD:
        raise RuntimeError(
            "Defina ADMIN_EMAIL e ADMIN_PASSWORD para criar o administrador."
        )
    password = settings.ADMIN_PASSWORD.get_secret_value()
    if not 6 <= len(password) <= 128:
        raise RuntimeError("ADMIN_PASSWORD deve ter entre 6 e 128 caracteres.")

    try:
        email = TypeAdapter(Annotated[EmailStr, Field(max_length=320)]).validate_python(
            settings.ADMIN_EMAIL.strip()
        ).lower()
    except ValidationError as exc:
        raise RuntimeError(
            "ADMIN_EMAIL deve ser um endereço de e-mail válido."
        ) from exc

    users = sa.table(
        "users",
        sa.column("id", sa.Integer),
        sa.column("name", sa.String),
        sa.column("email", sa.String),
        sa.column("password", sa.Text),
        sa.column("active", sa.Boolean),
        sa.column("role", sa.String),
        sa.column("stripe_id", sa.String),
    )
    op.execute(
        users.insert().values(
            id=0,
            name="Admin",
            email=email,
            password=PasswordHash.recommended().hash(password),
            active=True,
            role="admin",
            stripe_id=None,
        )
    )


def downgrade() -> None:
    raise RuntimeError(
        "A migração do administrador não pode ser revertida automaticamente."
    )
