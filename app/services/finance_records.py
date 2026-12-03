import logging
from datetime import UTC, date, datetime, time
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.sql import ColumnElement

from app.models.finance_record import FinanceRecord
from app.models.product import CheckoutOrder

logger = logging.getLogger(__name__)


def finance_record_filters(
    date_from: date | None, date_to: date | None, order_uuid: UUID | None
) -> list[ColumnElement[bool]]:
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="A data inicial não pode ser posterior à data final.",
        )
    filters: list[ColumnElement[bool]] = []
    if date_from is not None:
        filters.append(
            CheckoutOrder.paid_at >= datetime.combine(date_from, time.min, tzinfo=UTC)
        )
    if date_to is not None:
        filters.append(
            CheckoutOrder.paid_at <= datetime.combine(date_to, time.max, tzinfo=UTC)
        )
    if order_uuid is not None:
        filters.append(CheckoutOrder.uuid == order_uuid)
    return filters


def record_payment(db: Session, order_id: int, session_id: str, amount: int) -> None:
    """Usa a transação do webhook, com o pedido já bloqueado pelo chamador."""
    payment = db.scalar(
        select(FinanceRecord).where(
            FinanceRecord.checkout_order_id == order_id,
            FinanceRecord.refund.is_(False),
        )
    )
    if payment is not None:
        if payment.stripe_session_id != session_id or payment.amount != amount:
            logger.error(
                'event="finance_payment_conflict" order_id=%r stripe_session_id=%r '
                'message="payment notification conflicts with immutable financial record"',
                order_id,
                session_id,
            )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="O pedido já possui um pagamento financeiro diferente registrado.",
            )
        return
    db.add(
        FinanceRecord(
            checkout_order_id=order_id,
            amount=amount,
            refund=False,
            stripe_session_id=session_id,
        )
    )


def record_refund(db: Session, order_id: int, amount: int) -> FinanceRecord:
    try:
        order = db.scalar(
            select(CheckoutOrder).where(CheckoutOrder.id == order_id).with_for_update()
        )
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Pedido não encontrado."
            )
        if order.cancelled_at is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cancele o pedido antes de registrar o reembolso.",
            )
        payment = db.scalar(
            select(FinanceRecord).where(
                FinanceRecord.checkout_order_id == order_id,
                FinanceRecord.refund.is_(False),
            )
        )
        if payment is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="O pedido não possui um pagamento financeiro registrado.",
            )
        if amount > payment.amount:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="O reembolso não pode exceder o valor recebido.",
            )

        dialect = db.get_bind().dialect.name
        if dialect == "postgresql":
            insert = postgres_insert
        elif dialect == "sqlite":
            insert = sqlite_insert
        else:
            logger.error(
                'event="finance_database_unsupported" dialect=%r '
                'message="database does not support configured refund insert"',
                dialect,
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Banco de dados incompatível com o registro de reembolso.",
            )
        refund = db.scalar(
            insert(FinanceRecord)
            .values(checkout_order_id=order_id, amount=amount, refund=True)
            .on_conflict_do_nothing(
                index_elements=[FinanceRecord.checkout_order_id, FinanceRecord.refund]
            )
            .returning(FinanceRecord)
        )
        if refund is None:
            logger.warning(
                'event="finance_refund_duplicate" order_id=%r '
                'message="order already has a refund record"',
                order_id,
            )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="O pedido já possui um reembolso registrado.",
            )
        db.commit()
        return refund
    except HTTPException:
        db.rollback()
        raise
    except SQLAlchemyError:
        db.rollback()
        raise
