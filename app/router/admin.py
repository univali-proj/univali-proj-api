import logging
from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, joinedload

from app.core.database import get_db
from app.core.security import require_admin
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
from app.services.admin_catalog import create_product, update_product

logger = logging.getLogger(__name__)
DB = Annotated[Session, Depends(get_db)]
PageNumber = Annotated[int, Query(ge=1, le=1_000_000)]
PageSize = Annotated[int, Query(ge=1, le=100)]


class AdminRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def route_handler(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError:
                return JSONResponse(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    content={"detail": "Os dados informados são inválidos."},
                )
            except SQLAlchemyError as exc:
                logger.error(
                    'event="admin_database_error" error_type=%r '
                    'message="admin database operation failed"',
                    type(exc).__name__,
                )
                return JSONResponse(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    content={"detail": "Não foi possível acessar os dados."},
                )

        return route_handler


router = APIRouter(
    prefix="/admin",
    tags=["Admin"],
    dependencies=[Depends(require_admin)],
    route_class=AdminRoute,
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


@router.get("/orders", response_model=Page[AdminOrder])
def paid_orders(
    db: DB, page: PageNumber = 1, page_size: PageSize = 20
) -> Page[AdminOrder]:
    filters = (CheckoutOrder.paid.is_(True), CheckoutOrder.active.is_(True))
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
