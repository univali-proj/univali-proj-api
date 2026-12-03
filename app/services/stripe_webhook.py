import logging
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import uuid4

from fastapi import HTTPException, status
from pydantic import ValidationError
from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.product import CheckoutOrder, CheckoutSessionAttempt
from app.models.stripe_event import StripeEvent
from app.schemas.stripe_event import (
    CheckoutNotification,
    PaidCheckoutNotification,
    WebhookEvent,
)
from app.services.finance_records import record_payment

logger = logging.getLogger(__name__)


def _checkout_fulfill(event: WebhookEvent, db: Session) -> None:
    try:
        checkout = CheckoutNotification.model_validate(event.data.object)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Dados da sessão de pagamento inválidos.",
        ) from exc

    if checkout.mode != "payment" or checkout.payment_status != "paid":
        return
    try:
        payment = PaidCheckoutNotification.model_validate(event.data.object)
    except ValidationError as exc:
        logger.warning(
            'event="stripe_checkout_payment_invalid" stripe_event_id=%r '
            'message="payment amount or currency is invalid"',
            event.id,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Dados financeiros da sessão de pagamento inválidos.",
        ) from exc

    attempt_orders = select(CheckoutSessionAttempt.order_id).where(
        CheckoutSessionAttempt.stripe_id == checkout.id
    )
    orders = db.scalars(
        select(CheckoutOrder)
        .where(
            or_(
                CheckoutOrder.stripe_id == checkout.id,
                CheckoutOrder.id.in_(attempt_orders),
            )
        )
        .with_for_update()
    ).all()
    if not orders:
        logger.warning(
            'event="stripe_checkout_order_missing" stripe_event_id=%r '
            'stripe_session_id=%r message="order not found; event must be retried"',
            event.id,
            checkout.id,
        )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Pedido da sessão de pagamento não encontrado.",
        )
    if len(orders) != 1:
        logger.error(
            'event="stripe_checkout_order_conflict" stripe_event_id=%r '
            'stripe_session_id=%r message="session is associated with multiple orders"',
            event.id,
            checkout.id,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A sessão de pagamento está associada a pedidos conflitantes.",
        )
    record_payment(db, orders[0].id, checkout.id, payment.amount_total)
    orders[0].paid = True
    if orders[0].paid_at is None:
        orders[0].paid_at = datetime.now(UTC)
    if orders[0].uuid is None:
        orders[0].uuid = uuid4()


EVENT_HANDLERS: dict[str, Callable[[WebhookEvent, Session], None]] = {
    "checkout.session.completed": _checkout_fulfill,
    "checkout.session.async_payment_succeeded": _checkout_fulfill,
}


def process_event(event: WebhookEvent, db: Session) -> None:
    try:
        dialect = db.get_bind().dialect.name
        if dialect == "postgresql":
            insert = postgres_insert
        elif dialect == "sqlite":
            insert = sqlite_insert
        else:
            logger.error(
                'event="stripe_webhook_database_unsupported" dialect=%r '
                'message="database does not support configured event receipt insert"',
                dialect,
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Banco de dados incompatível com o processamento do webhook.",
            )

        # A chave única reserva o evento na mesma transação que altera o pedido.
        receipt_id = db.execute(
            insert(StripeEvent)
            .values(stripe_id=event.id, event_type=event.type)
            .on_conflict_do_nothing(index_elements=[StripeEvent.stripe_id])
            .returning(StripeEvent.stripe_id)
        ).scalar_one_or_none()
        if receipt_id is None:
            db.rollback()
            return

        if handler := EVENT_HANDLERS.get(event.type):
            handler(event, db)
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except SQLAlchemyError as exc:
        db.rollback()
        logger.error(
            'event="stripe_webhook_processing_failed" stripe_event_id=%r error_type=%r '
            'message="failed to commit webhook processing; event must be retried"',
            event.id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Não foi possível processar o evento de pagamento.",
        ) from exc
