from app.schemas.admin import OrderSelection
from app.schemas.checkout_order import OrderStatus


class CustomerOrder(OrderStatus):
    cake_size: OrderSelection
    cake_flavor: OrderSelection
    cake_decoration: OrderSelection | None
    accompaniment: OrderSelection | None
    accompaniment_quantity: int | None
    delivery: bool
    address: str | None
