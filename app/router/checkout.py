from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.core.database import get_db
from app.core.pagination import PageNumber, PageSize
from app.core.routing import ApiRoute
from app.core.config import Settings
from app.core.security import CurrentUser, get_app_settings, get_current_user
from app.models.product import (
    Accompaniment,
    CakeDecoration,
    CakeFlavor,
    CakeSize,
    CheckoutOrder,
)
from app.schemas.admin import CatalogItem, Page
from app.schemas.checkout import (
    CheckoutCreate,
    CheckoutSessionRequest,
    CheckoutSessionResponse,
    CheckoutUpdate,
    CustomerOrder,
)
from app.services.catalog import catalog_page
from app.services.checkout_session import create_checkout_session
from app.services.customer_checkout import (
    create_checkout,
    delete_checkout,
    update_checkout,
)

DB = Annotated[Session, Depends(get_db)]
router = APIRouter(
    tags=["Checkout"],
    dependencies=[Depends(get_current_user)],
    route_class=ApiRoute,
)


@router.get("/cake-sizes", response_model=Page[CatalogItem])
def list_sizes(
    db: DB, page: PageNumber = 1, page_size: PageSize = 20
) -> Page[CatalogItem]:
    return catalog_page(db, CakeSize, page, page_size, active_only=True)


@router.get("/cake-flavors", response_model=Page[CatalogItem])
def list_flavors(
    db: DB, page: PageNumber = 1, page_size: PageSize = 20
) -> Page[CatalogItem]:
    return catalog_page(db, CakeFlavor, page, page_size, active_only=True)


@router.get("/cake-decorations", response_model=Page[CatalogItem])
def list_decorations(
    db: DB, page: PageNumber = 1, page_size: PageSize = 20
) -> Page[CatalogItem]:
    return catalog_page(db, CakeDecoration, page, page_size, active_only=True)


@router.get("/accompaniments", response_model=Page[CatalogItem])
def list_accompaniments(
    db: DB, page: PageNumber = 1, page_size: PageSize = 20
) -> Page[CatalogItem]:
    return catalog_page(db, Accompaniment, page, page_size, active_only=True)


@router.get("/checkout", response_model=Page[CustomerOrder])
def list_checkout(
    db: DB, current_user: CurrentUser, page: PageNumber = 1, page_size: PageSize = 20
) -> Page[CustomerOrder]:
    filters = [CheckoutOrder.user_id == current_user.id, CheckoutOrder.active.is_(True)]
    total = (
        db.scalar(select(func.count()).select_from(CheckoutOrder).where(*filters)) or 0
    )
    orders = db.scalars(
        select(CheckoutOrder)
        .where(*filters)
        .options(
            joinedload(CheckoutOrder.cake_size),
            joinedload(CheckoutOrder.cake_flavor),
            joinedload(CheckoutOrder.cake_decoration),
            joinedload(CheckoutOrder.accompaniment),
        )
        .order_by(CheckoutOrder.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return Page[CustomerOrder](
        items=[CustomerOrder.model_validate(order) for order in orders],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/checkout", response_model=CustomerOrder, status_code=status.HTTP_201_CREATED
)
def create_order(
    db: DB, current_user: CurrentUser, payload: CheckoutCreate
) -> CustomerOrder:
    return create_checkout(db, current_user.id, payload)


@router.put("/checkout/{order_id}", response_model=CustomerOrder)
def update_order(
    order_id: int, db: DB, current_user: CurrentUser, payload: CheckoutUpdate
) -> CustomerOrder:
    return update_checkout(db, current_user.id, order_id, payload)


@router.delete("/checkout/{order_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_order(order_id: int, db: DB, current_user: CurrentUser) -> Response:
    delete_checkout(db, current_user.id, order_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/checkout-session", response_model=CheckoutSessionResponse)
async def start_checkout_session(
    payload: CheckoutSessionRequest,
    db: DB,
    current_user: CurrentUser,
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> CheckoutSessionResponse:
    url = await run_in_threadpool(
        create_checkout_session,
        db,
        current_user.id,
        payload.checkout_order_id,
        settings.FRONTEND_URL,
    )
    return CheckoutSessionResponse(url=url)
