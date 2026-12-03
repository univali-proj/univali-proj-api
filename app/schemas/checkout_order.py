from datetime import UTC, datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, field_validator


class OrderStatus(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    uuid: UUID | None
    paid: bool
    paid_at: datetime | None
    cancelled_at: datetime | None
    active: bool

    @field_validator("paid_at", "cancelled_at")
    @classmethod
    def utc_timestamp(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        # SQLite não preserva o fuso dos valores UTC armazenados.
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
