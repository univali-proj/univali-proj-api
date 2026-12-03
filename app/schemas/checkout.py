from typing import Annotated, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    field_validator,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema

from app.schemas.admin import OrderSelection
from app.schemas.checkout_order import OrderStatus

OrderItemId = Annotated[int, Field(strict=True, ge=1, le=2_147_483_647)]
OrderQuantity = Annotated[int, Field(strict=True, ge=1, le=2_147_483_647)]


class CheckoutSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    checkout_order_id: OrderItemId


class CheckoutSessionResponse(BaseModel):
    url: str


class CheckoutCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cake_size_id: OrderItemId
    cake_flavor_id: OrderItemId
    cake_decoration_id: OrderItemId | None = None
    accompaniment_id: OrderItemId | None = None
    accompaniment_quantity: OrderQuantity | None = None
    delivery: StrictBool = False
    address: str | None = None

    @model_validator(mode="after")
    def validate_order(self) -> Self:
        if (self.accompaniment_id is None) != (self.accompaniment_quantity is None):
            raise ValueError(
                "O acompanhamento e sua quantidade devem ser informados juntos."
            )
        if self.delivery and self.address is None:
            raise ValueError("O endereço é obrigatório para entrega.")
        return self


class CheckoutUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cake_size_id: OrderItemId | SkipJsonSchema[None] = Field(
        default_factory=lambda: None
    )
    cake_flavor_id: OrderItemId | SkipJsonSchema[None] = Field(
        default_factory=lambda: None
    )
    cake_decoration_id: OrderItemId | None = None
    accompaniment_id: OrderItemId | None = None
    accompaniment_quantity: OrderQuantity | None = None
    delivery: StrictBool | SkipJsonSchema[None] = Field(default_factory=lambda: None)
    address: str | None = None

    @field_validator("cake_size_id", "cake_flavor_id", "delivery")
    @classmethod
    def reject_null_required_fields(cls, value: int | bool | None) -> int | bool:
        if value is None:
            raise ValueError("Este campo não pode ser nulo.")
        return value


class CustomerOrder(OrderStatus):
    cake_size: OrderSelection
    cake_flavor: OrderSelection
    cake_decoration: OrderSelection | None
    accompaniment: OrderSelection | None
    accompaniment_quantity: int | None
    delivery: bool
    address: str | None
