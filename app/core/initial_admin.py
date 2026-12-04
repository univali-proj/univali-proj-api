"""Criação do administrador inicial, sem alterar contas existentes."""

from typing import Annotated

from pydantic import EmailStr, Field, TypeAdapter, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import hash_password
from app.models.user import User, UserRole


def ensure_initial_admin(session: Session, settings: Settings) -> None:
    """Cria o usuário de ID 0 apenas quando ele ainda não existe."""
    if session.get(User, 0) is not None:
        return

    if not settings.ADMIN_EMAIL or not settings.ADMIN_PASSWORD:
        raise RuntimeError("Defina ADMIN_EMAIL e ADMIN_PASSWORD para criar o administrador.")
    password = settings.ADMIN_PASSWORD.get_secret_value()
    if not 6 <= len(password) <= 128:
        raise RuntimeError("ADMIN_PASSWORD deve ter entre 6 e 128 caracteres.")
    try:
        email = TypeAdapter(Annotated[EmailStr, Field(max_length=320)]).validate_python(
            settings.ADMIN_EMAIL.strip()
        ).lower()
    except ValidationError as exc:
        raise RuntimeError("ADMIN_EMAIL deve ser um endereço de e-mail válido.") from exc

    session.add(
        User(
            id=0,
            name="Admin",
            email=email,
            password=hash_password(password),
            active=True,
            role=UserRole.ADMIN,
            stripe_id=None,
        )
    )
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        # Outro processo pode ter criado o mesmo ID durante a inicialização.
        if session.get(User, 0) is None:
            raise