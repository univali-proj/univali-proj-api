from typing import Annotated

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    field_validator,
)

from app.models.product import Price

ProductName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)
]
PriceAmount = Annotated[int, Field(strict=True, ge=0, le=2_147_483_647)]


class FlavorCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: ProductName
    active: StrictBool = True


class ProductCreate(FlavorCreate):
    price: PriceAmount


class FlavorUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: ProductName | None = None
    active: StrictBool | None = None


class ProductUpdate(FlavorUpdate):
    price: PriceAmount | None = None


class CatalogItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    active: bool
    price: int | None = None

    @field_validator("price", mode="before")
    @classmethod
    def price_amount(cls, value: Price | int | None) -> int | None:
        return value.amount if isinstance(value, Price) else value


class OrderUser(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    email: str


class OrderSelection(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str


class AdminOrder(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user: OrderUser
    cake_size: OrderSelection
    cake_flavor: OrderSelection
    cake_decoration: OrderSelection | None
    accompaniment: OrderSelection | None
    accompaniment_quantity: int | None
    delivery: bool
    address: str | None
    paid: bool
    active: bool


class OrderCount(BaseModel):
    count: int


class Page[T](BaseModel):
    items: list[T]
    total: int
    page: int
    page_size: int
