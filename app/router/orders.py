from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.routing import ApiRoute
from app.core.security import CurrentUser
from app.models.product import CheckoutOrder
from app.schemas.checkout_order import OrderStatus
from app.services.checkout_orders import cancel_order

router = APIRouter(prefix="/orders", tags=["Pedidos"], route_class=ApiRoute)


@router.post("/{order_id}/cancel", response_model=OrderStatus)
def cancel_own_order(
    order_id: int,
    current_user: CurrentUser,
    db: Annotated[Session, Depends(get_db)],
) -> CheckoutOrder:
    return cancel_order(db, order_id, user_id=current_user.id)
