from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

FinancialAmount = Annotated[int, Field(strict=True, ge=0, le=9_223_372_036_854_775_807)]
RefundAmount = Annotated[int, Field(strict=True, ge=1, le=9_223_372_036_854_775_807)]


class RefundRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount: RefundAmount


class FinanceRecordResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    checkout_order_id: int
    amount: int
    refund: bool
