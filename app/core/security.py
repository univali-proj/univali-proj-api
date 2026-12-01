from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Annotated, Any

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import ExpiredSignatureError, InvalidTokenError
from pwdlib import PasswordHash
from pwdlib.exceptions import UnknownHashError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.models.user import User, UserRole

password_hash = PasswordHash.recommended()

bearer_scheme = HTTPBearer(
    auto_error=False,
    description="Token JWT enviado no cabeçalho Authorization: Bearer <token>",
)


@lru_cache(maxsize=1)
def _dummy_password_hash() -> str:
    return password_hash.hash("confitto-dummy-password-for-timing")


def hash_password(password: str) -> str:
    """Gera o hash seguro da senha utilizando Argon2."""
    return password_hash.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verifica se a senha em texto puro corresponde ao hash armazenado."""
    try:
        return password_hash.verify(plain_password, hashed_password)
    except UnknownHashError:
        return False


def verify_dummy_password(plain_password: str) -> None:
    """Executa uma verificação fictícia para manter o tempo de resposta uniforme no login."""
    verify_password(plain_password, _dummy_password_hash())


def get_app_settings(request: Request) -> Settings:
    """Obtém as configurações associadas à instância da aplicação ou ao ambiente atual."""
    app_settings = getattr(request.app.state, "settings", None)
    if isinstance(app_settings, Settings):
        return app_settings
    return get_settings()


def _credentials_exception(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def create_access_token(
    subject: str | int,
    *,
    settings: Settings | None = None,
    expires_delta: timedelta | None = None,
    extra_claims: dict[str, Any] | None = None,
) -> str:
    """Gera um token JWT de acesso assinado com a chave secreta da aplicação."""
    active_settings = settings or get_settings()
    if active_settings.JWT_ALGORITHM.lower() == "none":
        raise ValueError("JWT_ALGORITHM inválido: 'none' não é permitido.")

    now = datetime.now(UTC)
    expire = now + (
        expires_delta
        if expires_delta is not None
        else timedelta(minutes=active_settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    )

    payload: dict[str, Any] = dict(extra_claims) if extra_claims else {}
    payload.update(
        {
            "sub": str(subject),
            "type": "access",
            "iat": now,
            "exp": expire,
        }
    )

    return jwt.encode(
        payload,
        active_settings.SECRET_KEY,
        algorithm=active_settings.JWT_ALGORITHM,
    )


def decode_access_token(
    token: str,
    *,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Valida e decodifica um token JWT de acesso."""
    active_settings = settings or get_settings()
    if active_settings.JWT_ALGORITHM.lower() == "none":
        raise ValueError("JWT_ALGORITHM inválido: 'none' não é permitido.")

    try:
        payload = jwt.decode(
            token,
            active_settings.SECRET_KEY,
            algorithms=[active_settings.JWT_ALGORITHM],
            options={"require": ["exp", "sub"]},
        )
    except ExpiredSignatureError as exc:
        raise _credentials_exception("Token expirado.") from exc
    except InvalidTokenError as exc:
        raise _credentials_exception("Token de autenticação inválido.") from exc

    subject = payload.get("sub")
    if payload.get("type") != "access" or not isinstance(subject, str) or not subject.strip():
        raise _credentials_exception("Token de autenticação inválido.")

    return payload


def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> User:
    """Dependência FastAPI para autenticar requisições via header Authorization: Bearer <token>."""
    if (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not credentials.credentials.strip()
    ):
        raise _credentials_exception(
            "Token de autenticação ausente ou inválido. Use o header Authorization: Bearer <token>."
        )

    payload = decode_access_token(credentials.credentials.strip(), settings=settings)

    try:
        user_id = int(payload["sub"])
    except ValueError as exc:
        raise _credentials_exception("Token de autenticação inválido.") from exc

    user = db.get(User, user_id)
    if user is None:
        raise _credentials_exception("Usuário não encontrado ou token inválido.")

    if not user.active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Usuário inativo.",
        )

    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def require_admin(current_user: CurrentUser) -> User:
    """Dependência FastAPI que exige perfil de administrador autenticado."""
    if current_user.role != UserRole.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Permissão insuficiente.",
        )
    return current_user


AdminUser = Annotated[User, Depends(require_admin)]
