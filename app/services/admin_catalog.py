import logging

import stripe
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.product import Accompaniment, CakeDecoration, CakeSize, Price
from app.schemas.admin import ProductCreate, ProductUpdate

logger = logging.getLogger(__name__)


def _stripe_error(
    event: str,
    error: stripe.StripeError,
    product_id: str | None,
    price_id: str | None,
) -> None:
    logger.error(
        'event="%s" stripe_product_id=%r stripe_price_id=%r error_type=%r '
        'message="Stripe operation failed; verify remote state"',
        event,
        product_id,
        price_id,
        type(error).__name__,
    )


def _archive_created_objects(product_id: str | None, price_id: str | None) -> None:
    if price_id is not None:
        try:
            stripe.Price.modify(price_id, active=False)
        except stripe.StripeError as exc:
            logger.error(
                'event="stripe_price_cleanup_failed" stripe_price_id=%r error_type=%r '
                'message="failed to archive new price"',
                price_id,
                type(exc).__name__,
            )
    if product_id is not None:
        try:
            stripe.Product.modify(product_id, active=False)
        except stripe.StripeError as exc:
            logger.error(
                'event="stripe_product_cleanup_failed" stripe_product_id=%r error_type=%r '
                'message="failed to archive new product"',
                product_id,
                type(exc).__name__,
            )


def _stripe_id(value: object) -> str:
    identifier = getattr(value, "id", None)
    if not isinstance(identifier, str) or not identifier:
        logger.error('event="stripe_response_invalid" message="missing object ID"')
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                "A Stripe retornou uma resposta inválida. "
                "Verifique o catálogo antes de tentar novamente."
            ),
        )
    return identifier


def create_product[ProductT: (CakeSize, CakeDecoration, Accompaniment)](
    db: Session, model: type[ProductT], payload: ProductCreate
) -> ProductT:
    product_id: str | None = None
    price_id: str | None = None
    try:
        product_id = _stripe_id(
            stripe.Product.create(name=payload.name, active=payload.active)
        )
        price_id = _stripe_id(
            stripe.Price.create(
                product=product_id, unit_amount=payload.price, currency="brl"
            )
        )
        item = model(name=payload.name, active=payload.active, stripe_id=product_id)
        item.price = Price(amount=payload.price, stripe_id=price_id)
        db.add(item)
        db.commit()
        return item
    except stripe.StripeError as exc:
        db.rollback()
        _stripe_error("stripe_catalog_create_failed", exc, product_id, price_id)
        _archive_created_objects(product_id, price_id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                "Não foi possível confirmar a criação na Stripe. "
                "Verifique o catálogo antes de tentar novamente."
            ),
        ) from exc
    except HTTPException:
        db.rollback()
        _archive_created_objects(product_id, price_id)
        raise
    except SQLAlchemyError as exc:
        db.rollback()
        logger.error(
            'event="catalog_create_database_failed" stripe_product_id=%r stripe_price_id=%r '
            'error_type=%r message="failed to save catalog product"',
            product_id,
            price_id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Não foi possível confirmar o cadastro; verifique o produto antes de tentar novamente.",
        ) from exc


def update_product[ProductT: (CakeSize, CakeDecoration, Accompaniment)](
    db: Session, model: type[ProductT], item_id: int, payload: ProductUpdate
) -> ProductT:
    item = db.scalar(select(model).where(model.id == item_id).with_for_update())
    if item is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Produto não encontrado."
        )
    if item.price is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="O produto não possui preço cadastrado.",
        )

    new_name = payload.name if payload.name is not None else item.name
    new_active = payload.active if payload.active is not None else item.active
    new_amount = payload.price if payload.price is not None else item.price.amount
    old_name, old_active = item.name, item.active
    name_changed = new_name != old_name
    active_changed = new_active != old_active
    price_id: str | None = None
    product_id = item.stripe_id

    try:
        if new_amount != item.price.amount:
            price_id = _stripe_id(
                stripe.Price.create(
                    product=product_id, unit_amount=new_amount, currency="brl"
                )
            )
        if name_changed and active_changed:
            stripe.Product.modify(product_id, name=new_name, active=new_active)
        elif name_changed:
            stripe.Product.modify(product_id, name=new_name)
        elif active_changed:
            stripe.Product.modify(product_id, active=new_active)
        item.name = new_name
        item.active = new_active
        if price_id is not None:
            item.price.amount = new_amount
            item.price.stripe_id = price_id
        db.commit()
        return item
    except stripe.StripeError as exc:
        db.rollback()
        _stripe_error("stripe_catalog_update_failed", exc, product_id, price_id)
        _archive_created_objects(None, price_id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                "Não foi possível confirmar a alteração na Stripe. "
                "Verifique o catálogo antes de tentar novamente."
            ),
        ) from exc
    except HTTPException:
        db.rollback()
        _archive_created_objects(None, price_id)
        raise
    except SQLAlchemyError as exc:
        db.rollback()
        logger.error(
            'event="catalog_update_database_failed" stripe_product_id=%r stripe_price_id=%r '
            'error_type=%r message="failed to save catalog update"',
            product_id,
            price_id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Não foi possível confirmar a alteração; verifique o produto antes de tentar novamente.",
        ) from exc
