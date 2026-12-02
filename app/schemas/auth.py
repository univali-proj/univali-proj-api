from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr, field_validator

from app.schemas.user import UserName, UserResponse


def _normalize_email(value: EmailStr) -> str:
    return str(value).strip().lower()


class RegisterRequest(BaseModel):
    """Dados aceitos no cadastro público de novos usuários."""

    model_config = ConfigDict(extra="forbid")

    name: UserName
    email: EmailStr = Field(max_length=320)
    password: SecretStr = Field(min_length=6, max_length=128)

    @field_validator("email", mode="after")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return _normalize_email(value)


class LoginRequest(BaseModel):
    """Credenciais enviadas no login para emissão do token JWT."""

    model_config = ConfigDict(extra="forbid")

    email: EmailStr = Field(max_length=320)
    password: SecretStr = Field(min_length=1, max_length=128)

    @field_validator("email", mode="after")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return _normalize_email(value)


class TokenResponse(BaseModel):
    """Resposta do login contendo o token Bearer JWT e o perfil do usuário."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    user: UserResponse
