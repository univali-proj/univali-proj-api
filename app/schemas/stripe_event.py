from typing import Annotated, Literal

from pydantic import BaseModel, Field

from app.schemas.finance_record import FinancialAmount

StripeIdentifier = Annotated[str, Field(min_length=1, max_length=255)]


class EventData(BaseModel):
    object: dict[str, object]


class WebhookEvent(BaseModel):
    id: StripeIdentifier
    type: StripeIdentifier
    data: EventData


class CheckoutNotification(BaseModel):
    id: StripeIdentifier
    mode: Literal["payment", "setup", "subscription"]
    payment_status: Literal["paid", "unpaid", "no_payment_required"]


class PaidCheckoutNotification(CheckoutNotification):
    amount_total: FinancialAmount
    currency: Literal["brl"]
