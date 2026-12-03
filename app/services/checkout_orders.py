from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy import func, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.sql.dml import Update

from app.models.product import CheckoutOrder


def cancel_order(
    db: Session, order_id: int, *, user_id: int | None = None
) -> CheckoutOrder:
    query = update(CheckoutOrder).where(CheckoutOrder.id == order_id)
    if user_id is not None:
        query = query.where(CheckoutOrder.user_id == user_id)
    # COALESCE preserva o primeiro cancelamento, inclusive sob concorrência.
    return _save_order_update(
        db,
        query.values(
            cancelled_at=func.coalesce(CheckoutOrder.cancelled_at, datetime.now(UTC))
        ),
    )


def conclude_order(db: Session, order_id: int) -> CheckoutOrder:
    return _save_order_update(
        db,
        update(CheckoutOrder).where(CheckoutOrder.id == order_id).values(active=False),
    )


def _save_order_update(db: Session, query: Update) -> CheckoutOrder:
    try:
        order = db.scalar(
            query.returning(CheckoutOrder).execution_options(populate_existing=True)
        )
        if order is None:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Pedido não encontrado.",
            )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    return order
