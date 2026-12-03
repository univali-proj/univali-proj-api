from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.product import CheckoutOrder


class FinanceRecord(Base):
    __tablename__ = "finance_records"
    __table_args__ = (
        UniqueConstraint(
            "checkout_order_id", "refund", name="uq_finance_records_order_refund"
        ),
        CheckConstraint("amount >= 0", name="nonnegative_amount"),
        CheckConstraint("NOT refund OR amount > 0", name="positive_refund"),
        CheckConstraint(
            "(refund AND stripe_session_id IS NULL) OR "
            "(NOT refund AND stripe_session_id IS NOT NULL)",
            name="payment_session",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    checkout_order_id: Mapped[int] = mapped_column(
        ForeignKey("checkout_orders.id"), nullable=False
    )
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    refund: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    stripe_session_id: Mapped[str | None] = mapped_column(String(255), unique=True)
    order: Mapped[CheckoutOrder] = relationship()
