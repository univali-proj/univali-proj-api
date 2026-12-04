import hashlib
import hmac
import json
import os
import time
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier, Lock
from unittest.mock import MagicMock
from uuid import uuid4

os.environ.setdefault("APP_ENV", "testing")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("SECRET_KEY", "test-secret-key-with-at-least-32-bytes")

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Environment, Settings
from app.core.database import Base, get_db
from app.main import create_app
from app.models.finance_record import FinanceRecord
from app.models.product import (
    CakeFlavor,
    CakeSize,
    CheckoutOrder,
    CheckoutSessionAttempt,
    Price,
)
from app.models.stripe_event import StripeEvent
from app.models.user import User
from app.schemas.stripe_event import WebhookEvent
from app.services.stripe_webhook import EVENT_HANDLERS, process_event

ENDPOINT = "/api/v1/stripe/event"
SIGNING_SECRET = "whsec_local_signature_test_only"


@pytest.fixture()
def db() -> Generator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine, expire_on_commit=False)() as session:
        yield session
    engine.dispose()


@pytest.fixture()
def settings() -> Settings:
    return Settings(
        APP_ENV=Environment.TESTING,
        DATABASE_URL="sqlite:///:memory:",
        SECRET_KEY="test-secret-key-with-at-least-32-bytes",
        STRIPE_WEBHOOK_SECRET=SecretStr(SIGNING_SECRET),
    )


@pytest.fixture()
def client(
    db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> Generator[TestClient]:
    monkeypatch.setattr("app.main.initialize_admin", lambda _settings: None)
    app = create_app(settings)

    def override_db() -> Generator[Session]:
        yield db

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def order(db: Session) -> CheckoutOrder:
    item = CheckoutOrder(
        user=User(name="Customer", email="customer@example.com", password="hash"),
        cake_size=CakeSize(name="Size", stripe_id=f"prod_{uuid4().hex}"),
        cake_flavor=CakeFlavor(name="Flavor"),
        stripe_id=f"cs_{uuid4().hex}",
    )
    db.add(item)
    db.commit()
    return item


def _event(
    session_id: str,
    *,
    event_type: str = "checkout.session.completed",
    payment_status: str = "paid",
    amount_total: int = 12_000,
) -> dict[str, object]:
    return {
        "id": f"evt_{uuid4().hex}",
        "object": "event",
        "type": event_type,
        "data": {
            "object": {
                "id": session_id,
                "object": "checkout.session",
                "mode": "payment",
                "payment_status": payment_status,
                "amount_total": amount_total,
                "currency": "brl",
            }
        },
    }


def _signature(payload: bytes, timestamp: int | None = None) -> str:
    timestamp = int(time.time()) if timestamp is None else timestamp
    signed = str(timestamp).encode() + b"." + payload
    signature = hmac.new(SIGNING_SECRET.encode(), signed, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={signature}"


def _send(client: TestClient, event: dict[str, object]):
    payload = json.dumps(event).encode()
    return client.post(
        ENDPOINT,
        content=payload,
        headers={
            "Stripe-Signature": _signature(payload),
            "Content-Type": "application/json",
        },
    )


@pytest.mark.parametrize(
    "event_type",
    ["checkout.session.completed", "checkout.session.async_payment_succeeded"],
)
@pytest.mark.parametrize("already_paid", [False, True])
def test_paid_event_updates_order_and_is_idempotent(
    client: TestClient,
    db: Session,
    order: CheckoutOrder,
    event_type: str,
    monkeypatch: pytest.MonkeyPatch,
    already_paid: bool,
) -> None:
    assert order.stripe_id is not None
    cancellation_time = datetime.now(UTC) - timedelta(days=1)
    order.cancelled_at = cancellation_time
    order.paid = already_paid
    payment_amount = 12_000
    catalog_price = Price(amount=payment_amount * 2, stripe_id=f"price_{uuid4().hex}")
    order.cake_size.price = catalog_price
    db.commit()
    event = _event(order.stripe_id, event_type=event_type, amount_total=payment_amount)
    before = datetime.now(UTC)
    response = _send(client, event)
    after = datetime.now(UTC)
    assert response.status_code == 200
    assert not response.content
    db.refresh(order)
    assert order.paid is True
    assert order.active is True
    first_uuid = order.uuid
    assert first_uuid is not None
    assert first_uuid.version == 4
    assert order.paid_at is not None
    first_time = order.paid_at.replace(tzinfo=UTC)
    assert before <= first_time <= after
    cancelled_at = order.cancelled_at
    assert cancelled_at is not None
    assert cancelled_at.replace(tzinfo=UTC) == cancellation_time
    financial_payment = db.scalar(select(FinanceRecord))
    assert financial_payment is not None
    finance_id = financial_payment.id
    assert financial_payment.amount == payment_amount
    assert financial_payment.checkout_order_id == order.id
    assert financial_payment.refund is False
    catalog_price.amount = payment_amount * 3
    db.commit()
    receipt = db.get(StripeEvent, event["id"])
    assert receipt is not None
    assert _send(client, event).status_code == 200
    assert db.scalar(select(func.count()).select_from(StripeEvent)) == 1
    clock = MagicMock()
    clock.now.return_value = after + timedelta(hours=1)
    monkeypatch.setattr("app.services.stripe_webhook.datetime", clock)
    later_type = (
        "checkout.session.async_payment_succeeded"
        if event_type == "checkout.session.completed"
        else "checkout.session.completed"
    )
    assert (
        _send(
            client,
            _event(order.stripe_id, event_type=later_type, amount_total=payment_amount),
        ).status_code
        == 200
    )
    db.refresh(order)
    assert order.paid_at is not None
    assert order.paid_at.replace(tzinfo=UTC) == first_time
    assert order.uuid == first_uuid
    assert db.scalar(select(func.count()).select_from(StripeEvent)) == 2
    assert db.scalar(select(func.count()).select_from(FinanceRecord)) == 1
    db.refresh(financial_payment)
    assert financial_payment.id == finance_id
    assert financial_payment.amount == payment_amount


def test_pending_completion_then_async_success(
    client: TestClient, db: Session, order: CheckoutOrder
) -> None:
    assert order.stripe_id is not None
    pending = _event(order.stripe_id, payment_status="unpaid")
    assert _send(client, pending).status_code == 200
    db.refresh(order)
    assert order.paid is False
    assert order.paid_at is None
    assert order.uuid is None
    assert db.scalar(select(FinanceRecord)) is None
    success = _event(
        order.stripe_id, event_type="checkout.session.async_payment_succeeded"
    )
    assert _send(client, success).status_code == 200
    assert _send(client, pending).status_code == 200
    assert (
        _send(client, _event(order.stripe_id, payment_status="unpaid")).status_code
        == 200
    )
    db.refresh(order)
    assert order.paid is True
    assert order.paid_at is not None
    assert order.uuid is not None
    assert db.scalar(select(func.count()).select_from(StripeEvent)) == 3


def test_old_session_attempt_can_mark_order_paid_without_reactivating_it(
    client: TestClient, db: Session, order: CheckoutOrder
) -> None:
    old_session_id = f"cs_{uuid4().hex}"
    order.session_attempts.append(CheckoutSessionAttempt(stripe_id=old_session_id))
    order.active = False
    db.commit()
    assert _send(client, _event(old_session_id)).status_code == 200
    db.refresh(order)
    assert order.paid is True
    assert order.active is False
    financial_payment = db.scalar(select(FinanceRecord))
    assert financial_payment is not None
    assert financial_payment.stripe_session_id == old_session_id


def test_unknown_events_are_acknowledged_and_recorded(
    client: TestClient, db: Session
) -> None:
    event = _event(f"cs_{uuid4().hex}", event_type="product.updated")
    event["data"] = {"object": {"id": f"prod_{uuid4().hex}", "object": "product"}}
    response = _send(client, event)
    assert response.status_code == 200
    assert not response.content
    assert db.get(StripeEvent, event["id"]) is not None


@pytest.mark.parametrize("payment_status", ["unpaid", "no_payment_required"])
def test_nonpaid_events_do_not_mark_order_paid(
    client: TestClient, db: Session, order: CheckoutOrder, payment_status: str
) -> None:
    assert order.stripe_id is not None
    event = _event(order.stripe_id, payment_status=payment_status)
    assert _send(client, event).status_code == 200
    db.refresh(order)
    assert order.paid is False
    assert order.paid_at is None
    assert order.uuid is None
    assert db.scalar(select(FinanceRecord)) is None


def test_malformed_checkout_event_can_be_retried(
    client: TestClient, db: Session, order: CheckoutOrder
) -> None:
    assert order.stripe_id is not None
    event = _event(order.stripe_id, payment_status="invalid")
    assert _send(client, event).status_code == 400
    assert db.get(StripeEvent, event["id"]) is None
    db.refresh(order)
    assert order.paid is False
    event["data"] = _event(order.stripe_id)["data"]
    assert _send(client, event).status_code == 200
    db.refresh(order)
    assert order.paid is True
    assert db.scalar(select(func.count()).select_from(StripeEvent)) == 1


def test_conflicting_session_associations_do_not_mark_orders_paid(
    client: TestClient, db: Session, order: CheckoutOrder
) -> None:
    assert order.stripe_id is not None
    other = CheckoutOrder(
        user=order.user,
        cake_size=order.cake_size,
        cake_flavor=order.cake_flavor,
        session_attempts=[CheckoutSessionAttempt(stripe_id=order.stripe_id)],
    )
    db.add(other)
    db.commit()
    event = _event(order.stripe_id)
    assert _send(client, event).status_code == 409
    assert db.get(StripeEvent, event["id"]) is None
    db.refresh(order)
    db.refresh(other)
    assert order.paid is False
    assert other.paid is False


def test_missing_order_can_be_retried(
    client: TestClient, db: Session, order: CheckoutOrder
) -> None:
    new_session_id = f"cs_{uuid4().hex}"
    event = _event(new_session_id)
    assert _send(client, event).status_code == 404
    assert db.get(StripeEvent, event["id"]) is None
    order.stripe_id = new_session_id
    db.commit()
    assert _send(client, event).status_code == 200
    db.refresh(order)
    assert order.paid is True


def test_commit_failure_rolls_back_receipt_and_payment(
    client: TestClient,
    db: Session,
    order: CheckoutOrder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert order.stripe_id is not None
    event = _event(order.stripe_id)
    with monkeypatch.context() as patch:
        patch.setattr(db, "commit", MagicMock(side_effect=SQLAlchemyError()))
        assert _send(client, event).status_code == 500
    assert db.get(StripeEvent, event["id"]) is None
    db.refresh(order)
    assert order.paid is False
    assert order.paid_at is None
    assert order.uuid is None
    assert db.scalar(select(FinanceRecord)) is None
    assert _send(client, event).status_code == 200
    db.refresh(order)
    assert order.paid is True
    assert order.paid_at is not None
    assert order.uuid is not None
    assert db.scalar(select(FinanceRecord)) is not None


@pytest.mark.parametrize(
    ("amount", "currency"),
    [
        (None, "brl"),
        (-1, "brl"),
        ("12000", "brl"),
        (True, "brl"),
        (9_223_372_036_854_775_808, "brl"),
        (12000, "usd"),
    ],
)
def test_invalid_payment_money_does_not_persist_receipt_or_finance(
    client: TestClient,
    db: Session,
    order: CheckoutOrder,
    amount: object,
    currency: str,
) -> None:
    assert order.stripe_id is not None
    event = _event(order.stripe_id)
    event["data"] = {
        "object": {
            "id": order.stripe_id,
            "object": "checkout.session",
            "mode": "payment",
            "payment_status": "paid",
            "amount_total": amount,
            "currency": currency,
        }
    }
    assert _send(client, event).status_code == 400
    assert db.get(StripeEvent, event["id"]) is None
    assert db.scalar(select(FinanceRecord)) is None
    db.refresh(order)
    assert order.paid is False
    assert order.uuid is None
    assert order.paid_at is None


@pytest.mark.parametrize("different_session", [False, True])
def test_conflicting_payment_does_not_replace_financial_record(
    client: TestClient, db: Session, order: CheckoutOrder, different_session: bool
) -> None:
    assert order.stripe_id is not None
    amount = 5_000
    assert (
        _send(client, _event(order.stripe_id, amount_total=amount)).status_code == 200
    )
    session_id = order.stripe_id
    if different_session:
        session_id = f"cs_{uuid4().hex}"
        order.session_attempts.append(CheckoutSessionAttempt(stripe_id=session_id))
        db.commit()
    event = _event(session_id, amount_total=amount if different_session else amount + 1)
    assert _send(client, event).status_code == 409
    assert db.get(StripeEvent, event["id"]) is None
    records = db.scalars(select(FinanceRecord)).all()
    assert len(records) == 1
    assert records[0].amount == amount
    assert records[0].stripe_session_id == order.stripe_id


def test_uuid_collision_rolls_back_payment_and_can_be_retried(
    client: TestClient,
    db: Session,
    order: CheckoutOrder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    colliding_uuid = uuid4()
    other = CheckoutOrder(
        user=order.user,
        cake_size=order.cake_size,
        cake_flavor=order.cake_flavor,
        paid=True,
        uuid=colliding_uuid,
    )
    db.add(other)
    db.commit()
    assert order.stripe_id is not None
    event = _event(order.stripe_id)
    with monkeypatch.context() as patch:
        patch.setattr("app.services.stripe_webhook.uuid4", lambda: colliding_uuid)
        assert _send(client, event).status_code == 500
    db.refresh(order)
    assert order.paid is False
    assert order.paid_at is None
    assert order.uuid is None
    assert db.get(StripeEvent, event["id"]) is None
    assert _send(client, event).status_code == 200
    db.refresh(order)
    assert order.paid is True
    assert order.uuid is not None
    assert order.uuid != colliding_uuid


@pytest.mark.parametrize(
    "signature_case", ["missing", "invalid", "expired", "tampered"]
)
def test_invalid_signatures_have_no_database_effect(
    client: TestClient, db: Session, order: CheckoutOrder, signature_case: str
) -> None:
    assert order.stripe_id is not None
    payload = json.dumps(_event(order.stripe_id)).encode()
    headers = {"Content-Type": "application/json"}
    if signature_case == "invalid":
        headers["Stripe-Signature"] = "invalid"
    elif signature_case == "expired":
        headers["Stripe-Signature"] = _signature(payload, int(time.time()) - 600)
    elif signature_case == "tampered":
        headers["Stripe-Signature"] = _signature(payload)
        payload += b" "
    assert client.post(ENDPOINT, content=payload, headers=headers).status_code == 400
    assert db.scalar(select(func.count()).select_from(StripeEvent)) == 0
    db.refresh(order)
    assert order.paid is False


@pytest.mark.parametrize(
    "payload", [b"invalid json", b"[]", b"null", b'{"object":"event"}']
)
def test_invalid_payload_is_rejected(
    client: TestClient, db: Session, payload: bytes
) -> None:
    response = client.post(
        ENDPOINT, content=payload, headers={"Stripe-Signature": _signature(payload)}
    )
    assert response.status_code == 400
    assert db.scalar(select(func.count()).select_from(StripeEvent)) == 0


def test_missing_webhook_secret_returns_unavailable(
    client: TestClient, db: Session, settings: Settings
) -> None:
    settings.STRIPE_WEBHOOK_SECRET = None
    assert _send(client, _event(f"cs_{uuid4().hex}")).status_code == 503
    assert db.scalar(select(func.count()).select_from(StripeEvent)) == 0


def test_concurrent_deliveries_dispatch_only_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy.engine import URL

    engine = create_engine(URL.create("sqlite", database=str(tmp_path / "events.db")))
    Base.metadata.create_all(engine)
    event = WebhookEvent.model_validate(_event(f"cs_{uuid4().hex}"))
    dispatch_count = 0
    lock = Lock()
    barrier = Barrier(2)

    def handler(_event: WebhookEvent, _db: Session) -> None:
        nonlocal dispatch_count
        with lock:
            dispatch_count += 1

    monkeypatch.setitem(EVENT_HANDLERS, event.type, handler)

    def deliver() -> None:
        with Session(engine) as session:
            barrier.wait(timeout=5)
            process_event(event, session)

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = [executor.submit(deliver) for _ in range(2)]
            for result in results:
                result.result(timeout=10)
        assert dispatch_count == 1
        with Session(engine) as session:
            assert session.scalar(select(func.count()).select_from(StripeEvent)) == 1
    finally:
        engine.dispose()


def test_concurrent_success_notifications_record_only_one_payment(
    tmp_path: Path,
) -> None:
    from sqlalchemy.engine import URL

    engine = create_engine(URL.create("sqlite", database=str(tmp_path / "payments.db")))
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as session:
            session_id = f"cs_{uuid4().hex}"
            order = CheckoutOrder(
                user=User(
                    name="Customer", email="customer@example.com", password="hash"
                ),
                cake_size=CakeSize(name="Size", stripe_id=f"prod_{uuid4().hex}"),
                cake_flavor=CakeFlavor(name="Flavor"),
                stripe_id=session_id,
            )
            session.add(order)
            session.commit()
            order_id = order.id
        events = [
            WebhookEvent.model_validate(_event(session_id, event_type=event_type))
            for event_type in [
                "checkout.session.completed",
                "checkout.session.async_payment_succeeded",
            ]
        ]
        barrier = Barrier(2)

        def deliver(event: WebhookEvent) -> None:
            with Session(engine) as session:
                barrier.wait(timeout=5)
                process_event(event, session)

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(deliver, event) for event in events]
            for future in futures:
                future.result(timeout=10)
        with Session(engine) as session:
            records = session.scalars(select(FinanceRecord)).all()
            assert len(records) == 1
            assert records[0].checkout_order_id == order_id
            assert records[0].stripe_session_id == session_id
            assert records[0].refund is False
            assert session.scalar(select(func.count()).select_from(StripeEvent)) == 2
            paid_order = session.get(CheckoutOrder, order_id)
            assert paid_order is not None
            assert paid_order.paid is True
    finally:
        engine.dispose()
