from fastapi import HTTPException, status
from pydantic import ValidationError
from sqlalchemy import delete, exists, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, joinedload
from sqlalchemy.sql import ColumnElement

from app.models.finance_record import FinanceRecord
from app.models.product import (
    Accompaniment,
    CakeDecoration,
    CakeFlavor,
    CakeSize,
    CheckoutOrder,
    CheckoutSessionAttempt,
    CheckoutSessionReservation,
    Price,
)
from app.schemas.checkout import CheckoutCreate, CheckoutUpdate, CustomerOrder


def _invalid_selection() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail="Uma seleção não está disponível para compra.",
    )


def _validate_priced_item[T: (CakeSize, CakeDecoration, Accompaniment)](
    db: Session, model: type[T], item_id: int
) -> None:
    item = db.scalar(
        select(model)
        .where(model.id == item_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if item is None or not item.active:
        raise _invalid_selection()
    price_active = db.scalar(
        select(Price.active)
        .select_from(model)
        .join(model.price)
        .where(model.id == item_id)
    )
    if not price_active:
        raise _invalid_selection()


def _validate_catalog(
    db: Session, data: CheckoutCreate, current: CheckoutOrder | None = None
) -> None:
    if current is None or data.cake_size_id != current.cake_size_id:
        _validate_priced_item(db, CakeSize, data.cake_size_id)
    if current is None or data.cake_flavor_id != current.cake_flavor_id:
        flavor = db.scalar(
            select(CakeFlavor)
            .where(CakeFlavor.id == data.cake_flavor_id)
            .with_for_update()
        )
        if flavor is None or not flavor.active:
            raise _invalid_selection()
    if data.cake_decoration_id is not None and (
        current is None or data.cake_decoration_id != current.cake_decoration_id
    ):
        _validate_priced_item(db, CakeDecoration, data.cake_decoration_id)
    if data.accompaniment_id is not None and (
        current is None or data.accompaniment_id != current.accompaniment_id
    ):
        _validate_priced_item(db, Accompaniment, data.accompaniment_id)


def _owned_order(db: Session, order_id: int, user_id: int) -> CheckoutOrder:
    order = db.scalar(
        select(CheckoutOrder)
        .where(CheckoutOrder.id == order_id, CheckoutOrder.user_id == user_id)
        .with_for_update()
    )
    if order is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Pedido não encontrado."
        )
    return order


def _no_session() -> ColumnElement[bool]:
    return (
        CheckoutOrder.stripe_id.is_(None)
        & ~exists().where(CheckoutSessionAttempt.order_id == CheckoutOrder.id)
        & ~exists().where(CheckoutSessionReservation.order_id == CheckoutOrder.id)
    )


def _conflict() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="O pedido não pode ser alterado ou excluído neste estado.",
    )


def _response(db: Session, order_id: int) -> CustomerOrder:
    order = db.scalar(
        select(CheckoutOrder)
        .where(CheckoutOrder.id == order_id)
        .options(
            joinedload(CheckoutOrder.cake_size),
            joinedload(CheckoutOrder.cake_flavor),
            joinedload(CheckoutOrder.cake_decoration),
            joinedload(CheckoutOrder.accompaniment),
        )
        .execution_options(populate_existing=True)
    )
    if order is None:
        raise _conflict()
    return CustomerOrder.model_validate(order)


def create_checkout(db: Session, user_id: int, data: CheckoutCreate) -> CustomerOrder:
    try:
        _validate_catalog(db, data)
        order = CheckoutOrder(user_id=user_id, **data.model_dump())
        db.add(order)
        db.flush()
        response = _response(db, order.id)
        db.commit()
        return response
    except HTTPException, SQLAlchemyError:
        db.rollback()
        raise


def update_checkout(
    db: Session, user_id: int, order_id: int, data: CheckoutUpdate
) -> CustomerOrder:
    try:
        order = _owned_order(db, order_id, user_id)
        if (
            order.paid
            or not order.active
            or order.cancelled_at is not None
            or order.stripe_id is not None
            or db.scalar(
                select(exists().where(CheckoutSessionAttempt.order_id == order.id))
            )
            or db.get(CheckoutSessionReservation, order.id) is not None
        ):
            raise _conflict()
        values = {
            "cake_size_id": order.cake_size_id,
            "cake_flavor_id": order.cake_flavor_id,
            "cake_decoration_id": order.cake_decoration_id,
            "accompaniment_id": order.accompaniment_id,
            "accompaniment_quantity": order.accompaniment_quantity,
            "delivery": order.delivery,
            "address": order.address,
        }
        values.update(data.model_dump(exclude_unset=True))
        if (
            "accompaniment_id" in data.model_fields_set
            and data.accompaniment_id is None
            and "accompaniment_quantity" not in data.model_fields_set
        ):
            values["accompaniment_quantity"] = None
        try:
            updated = CheckoutCreate.model_validate(values)
        except ValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Os dados informados são inválidos.",
            ) from exc
        _validate_catalog(db, updated, order)
        updated_id = db.scalar(
            update(CheckoutOrder)
            .where(
                CheckoutOrder.id == order_id,
                CheckoutOrder.user_id == user_id,
                CheckoutOrder.paid.is_(False),
                CheckoutOrder.active.is_(True),
                CheckoutOrder.cancelled_at.is_(None),
                _no_session(),
                ~exists().where(FinanceRecord.checkout_order_id == CheckoutOrder.id),
            )
            .values(**updated.model_dump())
            .returning(CheckoutOrder.id)
            .execution_options(synchronize_session=False)
        )
        if updated_id is None:
            raise _conflict()
        response = _response(db, updated_id)
        db.commit()
        return response
    except HTTPException, SQLAlchemyError:
        db.rollback()
        raise


def delete_checkout(db: Session, user_id: int, order_id: int) -> None:
    try:
        _owned_order(db, order_id, user_id)
        deleted_id = db.scalar(
            delete(CheckoutOrder)
            .where(
                CheckoutOrder.id == order_id,
                CheckoutOrder.user_id == user_id,
                CheckoutOrder.paid.is_(False),
                _no_session(),
                ~exists().where(FinanceRecord.checkout_order_id == CheckoutOrder.id),
            )
            .returning(CheckoutOrder.id)
            .execution_options(synchronize_session=False)
        )
        if deleted_id is None:
            raise _conflict()
        db.commit()
    except HTTPException, SQLAlchemyError:
        db.rollback()
        raise
