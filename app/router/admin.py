from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, joinedload
from sqlalchemy.sql import ColumnElement

from app.core.database import get_db
from app.core.routing import ApiRoute
from app.core.security import require_admin
from app.models.finance_record import FinanceRecord
from app.models.product import (
    Accompaniment,
    CakeDecoration,
    CakeFlavor,
    CakeSize,
    CheckoutOrder,
)
from app.schemas.admin import (
    AdminOrder,
    CatalogItem,
    FlavorCreate,
    FlavorUpdate,
    OrderCount,
    Page,
    ProductCreate,
    ProductUpdate,
)
from app.schemas.checkout_order import OrderStatus
from app.schemas.finance_record import FinanceRecordResponse, RefundRequest
from app.services.admin_catalog import create_product, update_product
from app.services.checkout_orders import cancel_order, conclude_order
from app.services.finance_records import finance_record_filters, record_refund
from app.services.finance_report import render_finance_report

DB = Annotated[Session, Depends(get_db)]
PageNumber = Annotated[int, Query(ge=1, le=1_000_000)]
PageSize = Annotated[int, Query(ge=1, le=100)]


router = APIRouter(
    prefix="/admin",
    tags=["Admin"],
    dependencies=[Depends(require_admin)],
    route_class=ApiRoute,
)


def _catalog_page[CatalogT: (CakeSize, CakeFlavor, CakeDecoration, Accompaniment)](
    db: Session, model: type[CatalogT], page: int, page_size: int
) -> Page[CatalogItem]:
    total = db.scalar(select(func.count()).select_from(model)) or 0
    query = (
        select(model).order_by(model.id).offset((page - 1) * page_size).limit(page_size)
    )
    if model is CakeSize:
        query = query.options(joinedload(CakeSize.price))
    elif model is CakeDecoration:
        query = query.options(joinedload(CakeDecoration.price))
    elif model is Accompaniment:
        query = query.options(joinedload(Accompaniment.price))
    items = db.scalars(query).all()
    return Page[CatalogItem](
        items=[CatalogItem.model_validate(item) for item in items],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/orders/count", response_model=OrderCount)
def paid_order_count(db: DB) -> OrderCount:
    count = db.scalar(
        select(func.count())
        .select_from(CheckoutOrder)
        .where(CheckoutOrder.paid.is_(True), CheckoutOrder.active.is_(True))
    )
    return OrderCount(count=count or 0)


@router.get(
    "/finance-records",
    response_model=Page[FinanceRecordResponse],
    summary="Lista os registros financeiros",
    description="Lista pagamentos e reembolsos, incluindo pedidos cancelados ou concluídos.",
)
def list_finance_records(
    db: DB,
    page: PageNumber = 1,
    page_size: PageSize = 20,
    date_from: Annotated[date | None, Query(alias="from")] = None,
    date_to: Annotated[date | None, Query(alias="to")] = None,
    order_uuid: Annotated[UUID | None, Query(alias="filter")] = None,
) -> Page[FinanceRecordResponse]:
    filters = finance_record_filters(date_from, date_to, order_uuid)
    total = (
        db.scalar(
            select(func.count())
            .select_from(FinanceRecord)
            .join(FinanceRecord.order)
            .where(*filters)
        )
        or 0
    )
    records = db.scalars(
        select(FinanceRecord)
        .join(FinanceRecord.order)
        .options(joinedload(FinanceRecord.order))
        .where(*filters)
        .order_by(FinanceRecord.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return Page[FinanceRecordResponse](
        items=[FinanceRecordResponse.model_validate(record) for record in records],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/finance-records/download",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
    summary="Baixa o relatório financeiro em PDF",
)
def download_finance_records(
    db: DB,
    date_from: Annotated[date | None, Query(alias="from")] = None,
    date_to: Annotated[date | None, Query(alias="to")] = None,
    order_uuid: Annotated[UUID | None, Query(alias="filter")] = None,
) -> Response:
    filters = finance_record_filters(date_from, date_to, order_uuid)
    records = db.scalars(
        select(FinanceRecord)
        .join(FinanceRecord.order)
        .options(joinedload(FinanceRecord.order).joinedload(CheckoutOrder.user))
        .where(*filters)
        .order_by(FinanceRecord.id.desc())
    ).all()
    return Response(
        content=render_finance_report(records, date_from, date_to),
        media_type="application/pdf",
        headers={
            "Content-Disposition": 'attachment; filename="registros-financeiros.pdf"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/orders", response_model=Page[AdminOrder])
def paid_orders(
    db: DB,
    page: PageNumber = 1,
    page_size: PageSize = 20,
    order_uuid: Annotated[
        UUID | None, Query(alias="filter", description="UUID exato do pedido.")
    ] = None,
) -> Page[AdminOrder]:
    filters: list[ColumnElement[bool]] = [
        CheckoutOrder.paid.is_(True),
        CheckoutOrder.active.is_(True),
    ]
    if order_uuid is not None:
        filters.append(CheckoutOrder.uuid == order_uuid)
    total = (
        db.scalar(select(func.count()).select_from(CheckoutOrder).where(*filters)) or 0
    )
    orders = db.scalars(
        select(CheckoutOrder)
        .where(*filters)
        .options(
            joinedload(CheckoutOrder.user),
            joinedload(CheckoutOrder.cake_size),
            joinedload(CheckoutOrder.cake_flavor),
            joinedload(CheckoutOrder.cake_decoration),
            joinedload(CheckoutOrder.accompaniment),
        )
        .order_by(CheckoutOrder.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return Page[AdminOrder](
        items=[AdminOrder.model_validate(order) for order in orders],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post("/orders/{order_id}/cancel", response_model=OrderStatus)
def cancel_admin_order(order_id: int, db: DB) -> CheckoutOrder:
    return cancel_order(db, order_id)


@router.delete(
    "/orders/{order_id}",
    response_model=OrderStatus,
    summary="Conclui um pedido",
    description="Marca o pedido como inativo, preservando o registro e os dados de pagamento.",
)
def conclude_admin_order(order_id: int, db: DB) -> CheckoutOrder:
    return conclude_order(db, order_id)


@router.post(
    "/orders/{order_id}/refund",
    response_model=FinanceRecordResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Registra o reembolso de um pedido",
    description="Registra um reembolso já realizado externamente, sem chamada à Stripe.",
)
def refund_admin_order(order_id: int, payload: RefundRequest, db: DB) -> FinanceRecord:
    return record_refund(db, order_id, payload.amount)


@router.get("/cake-sizes", response_model=Page[CatalogItem])
def list_sizes(
    db: DB, page: PageNumber = 1, page_size: PageSize = 20
) -> Page[CatalogItem]:
    return _catalog_page(db, CakeSize, page, page_size)


@router.get("/cake-flavors", response_model=Page[CatalogItem])
def list_flavors(
    db: DB, page: PageNumber = 1, page_size: PageSize = 20
) -> Page[CatalogItem]:
    return _catalog_page(db, CakeFlavor, page, page_size)


@router.get("/cake-decorations", response_model=Page[CatalogItem])
def list_decorations(
    db: DB, page: PageNumber = 1, page_size: PageSize = 20
) -> Page[CatalogItem]:
    return _catalog_page(db, CakeDecoration, page, page_size)


@router.get("/accompaniments", response_model=Page[CatalogItem])
def list_accompaniments(
    db: DB, page: PageNumber = 1, page_size: PageSize = 20
) -> Page[CatalogItem]:
    return _catalog_page(db, Accompaniment, page, page_size)


@router.post(
    "/cake-sizes", response_model=CatalogItem, status_code=status.HTTP_201_CREATED
)
async def create_size(payload: ProductCreate, db: DB) -> CakeSize:
    return await run_in_threadpool(create_product, db, CakeSize, payload)


@router.post(
    "/cake-decorations", response_model=CatalogItem, status_code=status.HTTP_201_CREATED
)
async def create_decoration(payload: ProductCreate, db: DB) -> CakeDecoration:
    return await run_in_threadpool(create_product, db, CakeDecoration, payload)


@router.post(
    "/accompaniments", response_model=CatalogItem, status_code=status.HTTP_201_CREATED
)
async def create_accompaniment(payload: ProductCreate, db: DB) -> Accompaniment:
    return await run_in_threadpool(create_product, db, Accompaniment, payload)


@router.post(
    "/cake-flavors", response_model=CatalogItem, status_code=status.HTTP_201_CREATED
)
def create_flavor(payload: FlavorCreate, db: DB) -> CakeFlavor:
    flavor = CakeFlavor(name=payload.name, active=payload.active)
    db.add(flavor)
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    return flavor


@router.put("/cake-sizes/{item_id}", response_model=CatalogItem)
async def update_size(item_id: int, payload: ProductUpdate, db: DB) -> CakeSize:
    return await run_in_threadpool(update_product, db, CakeSize, item_id, payload)


@router.put("/cake-decorations/{item_id}", response_model=CatalogItem)
async def update_decoration(
    item_id: int, payload: ProductUpdate, db: DB
) -> CakeDecoration:
    return await run_in_threadpool(update_product, db, CakeDecoration, item_id, payload)


@router.put("/accompaniments/{item_id}", response_model=CatalogItem)
async def update_accompaniment(
    item_id: int, payload: ProductUpdate, db: DB
) -> Accompaniment:
    return await run_in_threadpool(update_product, db, Accompaniment, item_id, payload)


@router.put("/cake-flavors/{item_id}", response_model=CatalogItem)
def update_flavor(item_id: int, payload: FlavorUpdate, db: DB) -> CakeFlavor:
    flavor = db.get(CakeFlavor, item_id)
    if flavor is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Sabor não encontrado."
        )
    if payload.name is not None:
        flavor.name = payload.name
    if payload.active is not None:
        flavor.active = payload.active
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    return flavor
