import logging
from typing import Annotated

import stripe
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.database import get_db
from app.core.security import (
    create_access_token,
    get_app_settings,
    get_current_user,
    hash_password,
    verify_dummy_password,
    verify_password,
)
from app.models.user import User, UserRole
from app.schemas.auth import LoginRequest, RegisterRequest, TokenResponse
from app.schemas.user import UserResponse

router = APIRouter(prefix="/auth", tags=["Auth"])
logger = logging.getLogger(__name__)

# Rotas públicas (não exigem token JWT)
public_router = APIRouter()

# Rotas protegidas (exigem autenticação via Depends(get_current_user))
protected_router = APIRouter()


@public_router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register(
    payload: RegisterRequest,
    db: Annotated[Session, Depends(get_db)],
) -> User:
    """Cria um usuário comum e seu cliente Stripe."""
    return await run_in_threadpool(_register, payload, db)


def _register(payload: RegisterRequest, db: Session) -> User:
    existing_user = db.scalar(select(User).where(User.email == payload.email))
    if existing_user is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Já existe uma conta cadastrada com este e-mail.",
        )

    user = User(
        name=payload.name,
        email=payload.email,
        password=hash_password(payload.password.get_secret_value()),
        active=True,
        role=UserRole.USER,
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Já existe uma conta cadastrada com este e-mail.",
        ) from exc

    try:
        customer = stripe.Customer.create(name=user.name, email=user.email)
    except stripe.StripeError as exc:
        db.rollback()
        logger.exception(
            'event="stripe_customer_creation_failed" '
            'message="failed to create customer"'
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Não foi possível criar o cliente na Stripe.",
        ) from exc

    customer_id = getattr(customer, "id", None)
    if not isinstance(customer_id, str) or not customer_id:
        db.rollback()
        logger.error(
            'event="stripe_customer_id_missing" '
            'message="customer ID missing from response"'
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Não foi possível criar o cliente na Stripe.",
        )

    user.stripe_id = customer_id
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        logger.exception(
            'event="user_registration_commit_failed" stripe_customer_id=%r '
            'message="failed to save user after creating Stripe customer"',
            customer_id,
        )
        raise

    db.refresh(user)
    return user


@public_router.post("/login", response_model=TokenResponse)
def login(
    payload: LoginRequest,
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> TokenResponse:
    """Valida e-mail e senha e retorna o token JWT Bearer para o frontend."""
    user = db.scalar(select(User).where(User.email == payload.email))
    plain_password = payload.password.get_secret_value()

    if user is None:
        verify_dummy_password(plain_password)
        password_valid = False
    else:
        password_valid = verify_password(plain_password, user.password)

    if user is None or not password_valid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="E-mail ou senha inválidos.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Usuário inativo.",
        )

    access_token = create_access_token(
        subject=user.id,
        settings=settings,
        extra_claims={"role": user.role.value},
    )
    return TokenResponse(
        access_token=access_token,
        token_type="bearer",
        user=UserResponse.model_validate(user),
    )


@protected_router.get("/me", response_model=UserResponse)
def read_current_user(
    current_user: Annotated[User, Depends(get_current_user)],
) -> User:
    """Retorna os dados do usuário autenticado pelo header Authorization: Bearer <token>."""
    return current_user


router.include_router(public_router)
router.include_router(protected_router)
