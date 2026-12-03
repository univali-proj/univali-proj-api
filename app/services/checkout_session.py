import logging
from datetime import UTC, datetime, timedelta
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

import stripe
from fastapi import HTTPException, status
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from stripe.params.checkout import SessionCreateParamsLineItem

from app.models.finance_record import FinanceRecord
from app.models.product import (
    CheckoutOrder,
    CheckoutSessionAttempt,
    CheckoutSessionReservation,
    Price,
)
from app.models.user import User
from app.schemas.checkout import CheckoutCreate
from app.services.customer_checkout import _validate_catalog

logger = logging.getLogger(__name__)
RESERVATION_MAX_AGE = timedelta(hours=23)


class LineItem(BaseModel):
    price: str = Field(min_length=1)
    quantity: int = Field(strict=True, ge=1)


class ReservationParameters(BaseModel):
    customer: str = Field(min_length=1)
    frontend_url: str = Field(min_length=1)
    line_items: list[LineItem] = Field(min_length=1)


class StripeSession(BaseModel):
    id: str = Field(min_length=1, max_length=255)
    mode: Literal["payment"]
    status: Literal["open", "complete", "expired"]
    payment_status: Literal["paid", "unpaid", "no_payment_required"]
    url: str | None = None


def _lock_order(db: Session, user_id: int, order_id: int) -> CheckoutOrder:
    locked_id = db.scalar(
        update(CheckoutOrder)
        .where(CheckoutOrder.id == order_id, CheckoutOrder.user_id == user_id)
        .values(id=CheckoutOrder.id)
        .returning(CheckoutOrder.id)
        .execution_options(synchronize_session=False)
    )
    if locked_id is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Pedido não encontrado."
        )
    order = db.scalar(
        select(CheckoutOrder)
        .where(CheckoutOrder.id == locked_id)
        .execution_options(populate_existing=True)
    )
    if order is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Pedido não encontrado."
        )
    if (
        not order.active
        or order.paid
        or order.cancelled_at is not None
        or db.scalar(
            select(FinanceRecord.id).where(
                FinanceRecord.checkout_order_id == order.id,
                FinanceRecord.refund.is_(False),
            )
        )
        is not None
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="O pedido não está disponível para pagamento.",
        )
    return order


def _stripe_session(value: stripe.checkout.Session, order_id: int) -> StripeSession:
    try:
        return StripeSession.model_validate(value.to_dict())
    except ValidationError as exc:
        logger.error(
            'event="stripe_checkout_response_invalid" order_id=%r message="invalid session response"',
            order_id,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="A Stripe retornou uma sessão de pagamento inválida.",
        ) from exc


def _checkout_url(session: StripeSession, order_id: int) -> str:
    try:
        parsed = urlsplit(session.url or "")
        hostname = parsed.hostname
    except ValueError as exc:
        logger.error(
            'event="stripe_checkout_url_invalid" order_id=%r stripe_session_id=%r '
            'message="session URL could not be parsed"',
            order_id,
            session.id,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="A Stripe retornou uma sessão de pagamento inválida.",
        ) from exc
    if (
        session.status != "open"
        or session.payment_status != "unpaid"
        or parsed.scheme != "https"
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        logger.error(
            'event="stripe_checkout_url_invalid" order_id=%r stripe_session_id=%r '
            'message="session is not payable or has an invalid URL"',
            order_id,
            session.id,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="A Stripe retornou uma sessão de pagamento inválida.",
        )
    assert session.url is not None
    return session.url


def _existing_session(db: Session, order: CheckoutOrder) -> str | None:
    ids = list(
        db.scalars(
            select(CheckoutSessionAttempt.stripe_id)
            .where(CheckoutSessionAttempt.order_id == order.id)
            .order_by(CheckoutSessionAttempt.id.desc())
        )
    )
    if order.stripe_id is not None:
        ids.insert(0, order.stripe_id)
    open_sessions: list[StripeSession] = []
    for session_id in dict.fromkeys(ids):
        session = _stripe_session(
            stripe.checkout.Session.retrieve(session_id), order.id
        )
        if session.id != session_id:
            logger.error(
                'event="stripe_checkout_session_mismatch" order_id=%r '
                'stripe_session_id=%r message="retrieved session ID does not match"',
                order.id,
                session_id,
            )
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="A Stripe retornou uma sessão de pagamento inválida.",
            )
        if session.status == "complete" or session.payment_status != "unpaid":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Já existe um pagamento concluído ou pendente para este pedido.",
            )
        if session.status == "open":
            open_sessions.append(session)
    if len(open_sessions) > 1:
        logger.error(
            'event="stripe_checkout_multiple_open" order_id=%r message="multiple payable sessions require reconciliation"',
            order.id,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="O pedido possui sessões de pagamento conflitantes.",
        )
    return _checkout_url(open_sessions[0], order.id) if open_sessions else None


def _reservation_parameters(
    db: Session, order: CheckoutOrder, frontend_url: str | None
) -> ReservationParameters:
    try:
        parsed = urlsplit(frontend_url or "")
        hostname = parsed.hostname
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="O endereço de retorno do checkout não está configurado.",
        ) from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not hostname
        or parsed.username
        or parsed.password
    ):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="O endereço de retorno do checkout não está configurado.",
        )
    customer = db.scalar(select(User.stripe_id).where(User.id == order.user_id))
    if not customer:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="O cliente não possui cadastro de pagamento.",
        )
    try:
        data = CheckoutCreate(
            cake_size_id=order.cake_size_id,
            cake_flavor_id=order.cake_flavor_id,
            cake_decoration_id=order.cake_decoration_id,
            accompaniment_id=order.accompaniment_id,
            accompaniment_quantity=order.accompaniment_quantity,
            delivery=order.delivery,
            address=order.address,
        )
    except ValidationError as exc:
        logger.error(
            'event="stripe_checkout_order_invalid" order_id=%r message="stored order is invalid"',
            order.id,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Os dados do pedido precisam ser corrigidos antes do pagamento.",
        ) from exc
    _validate_catalog(db, data)
    prices = [
        (Price.cake_size_id == order.cake_size_id, 1),
    ]
    if order.cake_decoration_id is not None:
        prices.append((Price.cake_decoration_id == order.cake_decoration_id, 1))
    if order.accompaniment_id is not None:
        assert order.accompaniment_quantity is not None
        prices.append(
            (
                Price.accompaniment_id == order.accompaniment_id,
                order.accompaniment_quantity,
            )
        )
    items: list[LineItem] = []
    total = 0
    for condition, quantity in prices:
        row = db.execute(
            select(Price.stripe_id, Price.amount, Price.active).where(condition)
        ).one_or_none()
        if row is None or not row.active or not row.stripe_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Uma seleção não possui preço disponível para compra.",
            )
        total += row.amount * quantity
        items.append(LineItem(price=row.stripe_id, quantity=quantity))
    if total <= 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="O valor do pedido deve ser maior que zero.",
        )
    return ReservationParameters(
        customer=customer, frontend_url=frontend_url or "", line_items=items
    )


def create_checkout_session(
    db: Session, user_id: int, order_id: int, frontend_url: str | None
) -> str:
    try:
        order = _lock_order(db, user_id, order_id)
        reservation = db.get(
            CheckoutSessionReservation, order.id, populate_existing=True
        )
        if reservation is None:
            url = _existing_session(db, order)
            if url is not None:
                db.commit()
                return url
            parameters = _reservation_parameters(db, order, frontend_url)
            reservation = CheckoutSessionReservation(
                order_id=order.id,
                idempotency_key=f"checkout-{uuid4()}",
                parameters=parameters.model_dump(),
                created_at=datetime.now(UTC),
            )
            db.add(reservation)
            db.commit()

        order = _lock_order(db, user_id, order_id)
        reservation = db.get(
            CheckoutSessionReservation, order.id, populate_existing=True
        )
        if reservation is None:
            url = _existing_session(db, order)
            if url is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="A sessão de pagamento precisa ser verificada antes de tentar novamente.",
                )
            db.commit()
            return url
        created_at = reservation.created_at
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=UTC)
        age = datetime.now(UTC) - created_at
        if age < timedelta(0) or age >= RESERVATION_MAX_AGE:
            logger.error(
                'event="stripe_checkout_reservation_expired" order_id=%r message="session creation requires reconciliation"',
                order.id,
            )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A criação do pagamento precisa ser verificada antes de tentar novamente.",
            )
        try:
            parameters = ReservationParameters.model_validate(reservation.parameters)
        except ValidationError as exc:
            logger.error(
                'event="stripe_checkout_reservation_invalid" order_id=%r message="stored session parameters are invalid"',
                order.id,
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Não foi possível recuperar os dados do pagamento.",
            ) from exc
        line_items: list[SessionCreateParamsLineItem] = [
            {"price": item.price, "quantity": item.quantity}
            for item in parameters.line_items
        ]
        session = _stripe_session(
            stripe.checkout.Session.create(
                mode="payment",
                customer=parameters.customer,
                line_items=line_items,
                success_url=parameters.frontend_url,
                cancel_url=parameters.frontend_url,
                client_reference_id=str(order.id),
                adaptive_pricing={"enabled": False},
                idempotency_key=reservation.idempotency_key,
            ),
            order.id,
        )
        url = _checkout_url(session, order.id)
        order.stripe_id = session.id
        db.add(CheckoutSessionAttempt(order_id=order.id, stripe_id=session.id))
        db.delete(reservation)
        db.commit()
        return url
    except stripe.StripeError as exc:
        db.rollback()
        logger.error(
            'event="stripe_checkout_session_failed" order_id=%r error_type=%r '
            'message="Stripe session operation failed; outcome may be uncertain"',
            order_id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Não foi possível confirmar a sessão de pagamento. Tente novamente.",
        ) from exc
    except HTTPException:
        db.rollback()
        raise
    except SQLAlchemyError as exc:
        db.rollback()
        logger.error(
            'event="stripe_checkout_database_failed" order_id=%r error_type=%r '
            'message="checkout session transaction failed; outcome may be uncertain"',
            order_id,
            type(exc).__name__,
        )
        raise
