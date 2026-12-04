import os
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from uuid import uuid4
from unittest.mock import MagicMock

os.environ.setdefault("APP_ENV", "testing")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("SECRET_KEY", "test-secret-key-with-at-least-32-bytes")

import pytest
import stripe
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.engine import URL
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Environment, Settings
from app.core.database import Base, get_db
from app.core.security import create_access_token
from app.main import create_app
from app.models.product import (
    Accompaniment,
    CakeDecoration,
    CakeFlavor,
    CakeSize,
    CheckoutOrder,
    CheckoutSessionAttempt,
    CheckoutSessionReservation,
    Price,
)
from app.models.finance_record import FinanceRecord
from app.models.user import User
from app.schemas.checkout import CheckoutUpdate
from app.schemas.stripe_event import WebhookEvent
from app.services import checkout_session, customer_checkout
from app.services.stripe_webhook import process_event

PREFIX = "/api/v1"
PATHS = [
    "/cake-sizes",
    "/cake-flavors",
    "/cake-decorations",
    "/accompaniments",
    "/checkout",
]
SECRET = "test-secret-key-with-at-least-32-bytes"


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
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture()
def settings() -> Settings:
    return Settings(
        APP_ENV=Environment.TESTING,
        DATABASE_URL="sqlite:///:memory:",
        SECRET_KEY=SECRET,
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
def user(db: Session) -> User:
    current = User(name="Customer", email="customer@example.com", password="hash")
    db.add(current)
    db.commit()
    return current


@pytest.fixture()
def headers(user: User, settings: Settings) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {create_access_token(user.id, settings=settings)}"
    }


@pytest.mark.parametrize("path", PATHS)
def test_checkout_lists_require_active_authenticated_user(
    client: TestClient, db: Session, headers: dict[str, str], user: User, path: str
) -> None:
    assert client.get(PREFIX + path).status_code == 401
    user.active = False
    db.commit()
    assert client.get(PREFIX + path, headers=headers).status_code == 403


@pytest.mark.parametrize("path", PATHS)
def test_checkout_empty_lists_preserve_pagination_defaults(
    client: TestClient, headers: dict[str, str], path: str
) -> None:
    response = client.get(PREFIX + path, headers=headers)
    assert response.status_code == 200
    assert response.json()["items"] == []
    assert response.json()["total"] == 0
    assert response.json()["page"] == 1
    assert response.json()["page_size"] == 20


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("params", [{"page": 0}, {"page_size": 101}])
def test_checkout_lists_validate_pagination(
    client: TestClient, headers: dict[str, str], path: str, params: dict[str, int]
) -> None:
    assert client.get(PREFIX + path, headers=headers, params=params).status_code == 422


def test_catalog_lists_only_active_items_and_preserves_prices(
    client: TestClient, db: Session, headers: dict[str, str]
) -> None:
    size = CakeSize(name="Size", stripe_id=f"prod_{uuid4().hex}")
    decoration = CakeDecoration(name="Decoration", stripe_id=f"prod_{uuid4().hex}")
    accompaniment = Accompaniment(name="Accompaniment", stripe_id=f"prod_{uuid4().hex}")
    flavor = CakeFlavor(name="Flavor")
    entries = [
        (
            "/cake-sizes",
            size,
            CakeSize(name="Other", stripe_id=f"prod_{uuid4().hex}"),
            CakeSize(name="Inactive", stripe_id=f"prod_{uuid4().hex}", active=False),
            12000,
        ),
        (
            "/cake-flavors",
            flavor,
            CakeFlavor(name="Other"),
            CakeFlavor(name="Inactive", active=False),
            None,
        ),
        (
            "/cake-decorations",
            decoration,
            CakeDecoration(name="Other", stripe_id=f"prod_{uuid4().hex}"),
            CakeDecoration(
                name="Inactive", stripe_id=f"prod_{uuid4().hex}", active=False
            ),
            2500,
        ),
        (
            "/accompaniments",
            accompaniment,
            Accompaniment(name="Other", stripe_id=f"prod_{uuid4().hex}"),
            Accompaniment(
                name="Inactive", stripe_id=f"prod_{uuid4().hex}", active=False
            ),
            500,
        ),
    ]
    for _, first, second, inactive, _ in entries:
        db.add_all([first, second, inactive])
    db.add_all(
        [
            Price(cake_size=size, amount=12000, stripe_id=f"price_{uuid4().hex}"),
            Price(
                cake_decoration=decoration,
                amount=2500,
                stripe_id=f"price_{uuid4().hex}",
            ),
            Price(
                accompaniment=accompaniment,
                amount=500,
                stripe_id=f"price_{uuid4().hex}",
            ),
        ]
    )
    db.commit()
    for path, first, second, _, amount in entries:
        response = client.get(PREFIX + path, headers=headers, params={"page_size": 1})
        next_page = client.get(
            PREFIX + path, headers=headers, params={"page": 2, "page_size": 1}
        )
        assert response.status_code == next_page.status_code == 200
        assert response.json()["total"] == next_page.json()["total"] == 2
        assert response.json()["items"][0]["id"] == first.id
        assert response.json()["items"][0]["price"] == amount
        assert next_page.json()["items"][0]["id"] == second.id
        assert next_page.json()["items"][0]["price"] is None


def test_checkout_lists_only_own_active_orders_with_historical_selections(
    client: TestClient, db: Session, headers: dict[str, str], user: User
) -> None:
    other_user = User(name="Other", email="other@example.com", password="hash")
    size = CakeSize(name="Size", stripe_id=f"prod_{uuid4().hex}", active=False)
    flavor = CakeFlavor(name="Flavor", active=False)
    decoration = CakeDecoration(
        name="Decoration", stripe_id=f"prod_{uuid4().hex}", active=False
    )
    accompaniment = Accompaniment(
        name="Accompaniment", stripe_id=f"prod_{uuid4().hex}", active=False
    )
    unpaid = CheckoutOrder(user=user, cake_size=size, cake_flavor=flavor)
    paid = CheckoutOrder(
        user=user,
        cake_size=size,
        cake_flavor=flavor,
        cake_decoration=decoration,
        accompaniment=accompaniment,
        accompaniment_quantity=2,
        delivery=True,
        address="Rua de teste",
        paid=True,
        paid_at=datetime.now(UTC),
        cancelled_at=datetime.now(UTC),
        uuid=uuid4(),
    )
    inactive = CheckoutOrder(
        user=user, cake_size=size, cake_flavor=flavor, active=False
    )
    someone_else = CheckoutOrder(user=other_user, cake_size=size, cake_flavor=flavor)
    db.add_all([unpaid, paid, inactive, someone_else])
    db.commit()

    first = client.get(PREFIX + "/checkout", headers=headers, params={"page_size": 1})
    second = client.get(
        PREFIX + "/checkout", headers=headers, params={"page": 2, "page_size": 1}
    )
    assert first.status_code == second.status_code == 200
    assert first.json()["total"] == second.json()["total"] == 2
    first_item = first.json()["items"][0]
    second_item = second.json()["items"][0]
    assert first_item["id"] == paid.id
    assert second_item["id"] == unpaid.id
    assert first_item["cake_size"]["id"] == size.id
    assert first_item["cake_flavor"]["id"] == flavor.id
    assert first_item["cake_decoration"]["id"] == decoration.id
    assert first_item["accompaniment"]["id"] == accompaniment.id
    assert first_item["accompaniment_quantity"] == 2
    assert first_item["delivery"] is True
    assert first_item["address"] == paid.address
    assert first_item["paid"] is True
    assert first_item["cancelled_at"] is not None
    assert first_item["uuid"] == str(paid.uuid)
    assert second_item["paid"] is False
    assert second_item["uuid"] is None
    assert second_item["cake_decoration"] is None
    assert second_item["accompaniment"] is None


@pytest.fixture()
def selections(
    db: Session,
) -> tuple[CakeSize, CakeFlavor, CakeDecoration, Accompaniment]:
    size = CakeSize(name="Size", stripe_id=f"prod_{uuid4().hex}")
    flavor = CakeFlavor(name="Flavor")
    decoration = CakeDecoration(name="Decoration", stripe_id=f"prod_{uuid4().hex}")
    accompaniment = Accompaniment(name="Accompaniment", stripe_id=f"prod_{uuid4().hex}")
    db.add_all(
        [
            size,
            flavor,
            decoration,
            accompaniment,
            Price(cake_size=size, amount=12000, stripe_id=f"price_{uuid4().hex}"),
            Price(
                cake_decoration=decoration,
                amount=1000,
                stripe_id=f"price_{uuid4().hex}",
            ),
            Price(
                accompaniment=accompaniment,
                amount=500,
                stripe_id=f"price_{uuid4().hex}",
            ),
        ]
    )
    db.commit()
    return size, flavor, decoration, accompaniment


def test_customer_creates_updates_and_deletes_unpaid_checkout(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    user: User,
    selections: tuple[CakeSize, CakeFlavor, CakeDecoration, Accompaniment],
) -> None:
    size, flavor, decoration, accompaniment = selections
    address = "Rua de teste"
    response = client.post(
        PREFIX + "/checkout",
        headers=headers,
        json={
            "cake_size_id": size.id,
            "cake_flavor_id": flavor.id,
            "cake_decoration_id": decoration.id,
            "accompaniment_id": accompaniment.id,
            "accompaniment_quantity": 2,
            "delivery": True,
            "address": address,
        },
    )
    assert response.status_code == 201
    order_id = response.json()["id"]
    order = db.get(CheckoutOrder, order_id)
    assert order is not None
    assert order.user_id == user.id
    assert order.paid is False
    assert order.active is True
    assert response.json()["cake_size"]["id"] == size.id
    assert response.json()["accompaniment_quantity"] == 2
    assert response.json()["address"] == address

    updated = client.put(
        f"{PREFIX}/checkout/{order_id}",
        headers=headers,
        json={
            "cake_decoration_id": None,
            "accompaniment_id": None,
            "delivery": False,
            "address": None,
        },
    )
    assert updated.status_code == 200
    assert updated.json()["cake_decoration"] is None
    assert updated.json()["accompaniment"] is None
    assert updated.json()["accompaniment_quantity"] is None
    assert updated.json()["address"] is None
    db.refresh(order)
    assert order.accompaniment_id is None
    assert order.accompaniment_quantity is None
    assert order.delivery is False
    assert (
        client.delete(f"{PREFIX}/checkout/{order_id}", headers=headers).status_code
        == 204
    )
    db.expire_all()
    assert db.get(CheckoutOrder, order_id) is None


@pytest.mark.parametrize(
    "extra",
    [
        {"delivery": True},
        {"accompaniment_quantity": 1},
        {"accompaniment_quantity": 0},
        {"cake_size_id": None},
        {"paid": True},
        {"delivery": 1},
    ],
)
def test_invalid_checkout_create_does_not_save(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    selections: tuple[CakeSize, CakeFlavor, CakeDecoration, Accompaniment],
    extra: dict[str, object],
) -> None:
    size, flavor, _, _ = selections
    payload = {"cake_size_id": size.id, "cake_flavor_id": flavor.id, **extra}
    assert (
        client.post(PREFIX + "/checkout", headers=headers, json=payload).status_code
        == 422
    )
    assert db.scalar(select(func.count()).select_from(CheckoutOrder)) == 0


@pytest.mark.parametrize(
    "kind",
    [
        "inactive_size",
        "missing_price",
        "inactive_price",
        "inactive_flavor",
        "inactive_decoration",
        "inactive_accompaniment",
    ],
)
def test_checkout_creation_rejects_unavailable_selections(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    selections: tuple[CakeSize, CakeFlavor, CakeDecoration, Accompaniment],
    kind: str,
) -> None:
    size, flavor, decoration, accompaniment = selections
    assert size.price is not None
    if kind == "inactive_size":
        size.active = False
    elif kind == "missing_price":
        db.delete(size.price)
    elif kind == "inactive_price":
        size.price.active = False
    elif kind == "inactive_flavor":
        flavor.active = False
    elif kind == "inactive_decoration":
        decoration.active = False
    else:
        accompaniment.active = False
    db.commit()
    payload = {
        "cake_size_id": size.id,
        "cake_flavor_id": flavor.id,
        "cake_decoration_id": decoration.id,
        "accompaniment_id": accompaniment.id,
        "accompaniment_quantity": 1,
    }
    assert (
        client.post(PREFIX + "/checkout", headers=headers, json=payload).status_code
        == 422
    )
    assert db.scalar(select(func.count()).select_from(CheckoutOrder)) == 0


def test_checkout_update_validates_merged_fields_and_new_selections(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    user: User,
    selections: tuple[CakeSize, CakeFlavor, CakeDecoration, Accompaniment],
) -> None:
    size, flavor, _, accompaniment = selections
    order = CheckoutOrder(user=user, cake_size=size, cake_flavor=flavor)
    unavailable = CakeFlavor(name="Inactive", active=False)
    db.add_all([order, unavailable])
    db.commit()
    path = f"{PREFIX}/checkout/{order.id}"
    for payload in [
        {"delivery": True},
        {"accompaniment_id": accompaniment.id},
        {"cake_flavor_id": unavailable.id},
        {"cake_size_id": None},
        {"active": False},
    ]:
        assert client.put(path, headers=headers, json=payload).status_code == 422
    db.refresh(order)
    assert order.delivery is False
    assert order.accompaniment_id is None
    assert order.cake_flavor_id == flavor.id

    size.active = False
    db.commit()
    response = client.put(
        path,
        headers=headers,
        json={"accompaniment_id": accompaniment.id, "accompaniment_quantity": 3},
    )
    assert response.status_code == 200
    assert response.json()["accompaniment_quantity"] == 3
    assert response.json()["cake_size"]["id"] == size.id


def test_checkout_update_requires_usable_price_for_new_product(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    user: User,
    selections: tuple[CakeSize, CakeFlavor, CakeDecoration, Accompaniment],
) -> None:
    size, flavor, _, _ = selections
    order = CheckoutOrder(user=user, cake_size=size, cake_flavor=flavor)
    replacement = CakeSize(name="Other", stripe_id=f"prod_{uuid4().hex}")
    price = Price(
        cake_size=replacement,
        amount=100,
        active=False,
        stripe_id=f"price_{uuid4().hex}",
    )
    db.add_all([order, replacement, price])
    db.commit()
    path = f"{PREFIX}/checkout/{order.id}"
    assert (
        client.put(
            path, headers=headers, json={"cake_size_id": replacement.id}
        ).status_code
        == 422
    )
    db.refresh(order)
    assert order.cake_size_id == size.id
    price.active = True
    db.commit()
    response = client.put(path, headers=headers, json={"cake_size_id": replacement.id})
    assert response.status_code == 200
    assert response.json()["cake_size"]["id"] == replacement.id


@pytest.mark.parametrize(
    "state", ["paid", "cancelled", "inactive", "session", "attempt"]
)
def test_checkout_cannot_be_edited_after_freeze_or_conclusion(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    user: User,
    selections: tuple[CakeSize, CakeFlavor, CakeDecoration, Accompaniment],
    state: str,
) -> None:
    size, flavor, _, _ = selections
    order = CheckoutOrder(user=user, cake_size=size, cake_flavor=flavor)
    if state == "paid":
        order.paid = True
    elif state == "cancelled":
        order.cancelled_at = datetime.now(UTC)
    elif state == "inactive":
        order.active = False
    elif state == "session":
        order.stripe_id = f"cs_{uuid4().hex}"
    else:
        order.session_attempts.append(
            CheckoutSessionAttempt(stripe_id=f"cs_{uuid4().hex}")
        )
    db.add(order)
    db.commit()
    path = f"{PREFIX}/checkout/{order.id}"
    assert (
        client.put(path, headers=headers, json={"delivery": False}).status_code == 409
    )
    if state in {"paid", "session", "attempt"}:
        assert client.delete(path, headers=headers).status_code == 409
        assert db.get(CheckoutOrder, order.id) is not None
    else:
        assert client.delete(path, headers=headers).status_code == 204


def test_checkout_owner_authorization_and_existing_cancellation(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    user: User,
    selections: tuple[CakeSize, CakeFlavor, CakeDecoration, Accompaniment],
) -> None:
    size, flavor, _, _ = selections
    another = User(name="Other", email="other@example.com", password="hash")
    foreign_order = CheckoutOrder(user=another, cake_size=size, cake_flavor=flavor)
    own_order = CheckoutOrder(user=user, cake_size=size, cake_flavor=flavor, paid=True)
    db.add_all([foreign_order, own_order])
    db.commit()
    path = f"{PREFIX}/checkout/{foreign_order.id}"
    assert client.post(PREFIX + "/checkout", json={}).status_code == 401
    assert client.put(path, json={}).status_code == 401
    assert client.delete(path).status_code == 401
    assert client.put(path, headers=headers, json={}).status_code == 404
    assert client.delete(path, headers=headers).status_code == 404
    assert (
        client.post(
            f"{PREFIX}/orders/{foreign_order.id}/cancel", headers=headers
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"{PREFIX}/orders/{own_order.id}/cancel", headers=headers
        ).status_code
        == 200
    )
    db.refresh(own_order)
    assert own_order.cancelled_at is not None
    assert own_order.active is True
    assert db.get(CheckoutOrder, foreign_order.id) is not None


def test_financial_record_blocks_deletion_even_if_order_paid_flag_is_inconsistent(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    user: User,
    selections: tuple[CakeSize, CakeFlavor, CakeDecoration, Accompaniment],
) -> None:
    size, flavor, _, _ = selections
    order = CheckoutOrder(user=user, cake_size=size, cake_flavor=flavor)
    db.add(order)
    db.flush()
    payment = FinanceRecord(
        checkout_order_id=order.id, amount=100, stripe_session_id=f"cs_{uuid4().hex}"
    )
    db.add(payment)
    db.commit()
    path = f"{PREFIX}/checkout/{order.id}"
    assert client.delete(path, headers=headers).status_code == 409
    assert (
        client.put(path, headers=headers, json={"delivery": False}).status_code == 409
    )
    assert db.get(CheckoutOrder, order.id) is not None
    assert db.get(FinanceRecord, payment.id) is not None


@pytest.mark.parametrize(
    ("method", "path"),
    [("POST", "/checkout"), ("PUT", "/checkout/1"), ("DELETE", "/checkout/1")],
)
def test_checkout_writes_reject_inactive_user(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    user: User,
    method: str,
    path: str,
) -> None:
    user.active = False
    db.commit()
    assert (
        client.request(method, PREFIX + path, headers=headers, json={}).status_code
        == 403
    )


def test_checkout_writes_roll_back_on_commit_failure(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    user: User,
    selections: tuple[CakeSize, CakeFlavor, CakeDecoration, Accompaniment],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    size, flavor, _, _ = selections
    payload = {"cake_size_id": size.id, "cake_flavor_id": flavor.id}
    with monkeypatch.context() as patch:
        patch.setattr(db, "commit", MagicMock(side_effect=SQLAlchemyError()))
        assert (
            client.post(PREFIX + "/checkout", headers=headers, json=payload).status_code
            == 500
        )
    assert db.scalar(select(func.count()).select_from(CheckoutOrder)) == 0
    order = CheckoutOrder(user=user, cake_size=size, cake_flavor=flavor)
    db.add(order)
    db.commit()
    order_id = order.id
    with monkeypatch.context() as patch:
        patch.setattr(db, "commit", MagicMock(side_effect=SQLAlchemyError()))
        assert (
            client.put(
                f"{PREFIX}/checkout/{order_id}",
                headers=headers,
                json={"address": "Rua"},
            ).status_code
            == 500
        )
    db.refresh(order)
    assert order.address is None
    with monkeypatch.context() as patch:
        patch.setattr(db, "commit", MagicMock(side_effect=SQLAlchemyError()))
        assert (
            client.delete(f"{PREFIX}/checkout/{order_id}", headers=headers).status_code
            == 500
        )
    assert db.get(CheckoutOrder, order_id) is not None


@pytest.mark.parametrize("operation", ["update", "delete"])
@pytest.mark.parametrize("session_kind", ["current", "attempt"])
def test_session_created_before_mutation_prevents_checkout_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str, session_kind: str
) -> None:
    engine = create_engine(
        URL.create("sqlite", database=str(tmp_path / "checkout-concurrency.db")),
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    ready = Event()
    proceed = Event()
    try:
        with Session(engine) as session:
            order = CheckoutOrder(
                user=User(name="Customer", email="race@example.com", password="hash"),
                cake_size=CakeSize(name="Size", stripe_id=f"prod_{uuid4().hex}"),
                cake_flavor=CakeFlavor(name="Flavor"),
            )
            session.add(order)
            session.commit()
            order_id, user_id = order.id, order.user_id

        original_owned_order = customer_checkout._owned_order

        def wait_after_lookup(
            db: Session, target_id: int, owner_id: int
        ) -> CheckoutOrder:
            result = original_owned_order(db, target_id, owner_id)
            ready.set()
            if not proceed.wait(timeout=10):
                raise TimeoutError
            return result

        monkeypatch.setattr(customer_checkout, "_owned_order", wait_after_lookup)

        def mutate() -> int:
            from fastapi import HTTPException

            with Session(engine) as session:
                try:
                    if operation == "update":
                        customer_checkout.update_checkout(
                            session, user_id, order_id, CheckoutUpdate(delivery=False)
                        )
                    else:
                        customer_checkout.delete_checkout(session, user_id, order_id)
                except HTTPException as exc:
                    return exc.status_code
            return 200

        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(mutate)
            assert ready.wait(timeout=10)
            with Session(engine) as session:
                existing = session.get(CheckoutOrder, order_id)
                assert existing is not None
                if session_kind == "current":
                    existing.stripe_id = f"cs_{uuid4().hex}"
                else:
                    session.add(
                        CheckoutSessionAttempt(
                            order_id=order_id, stripe_id=f"cs_{uuid4().hex}"
                        )
                    )
                session.commit()
            proceed.set()
            assert future.result(timeout=10) == 409
        with Session(engine) as session:
            preserved = session.get(CheckoutOrder, order_id)
            assert preserved is not None
            assert (
                preserved.stripe_id is not None
                or session.scalar(
                    select(func.count())
                    .select_from(CheckoutSessionAttempt)
                    .where(CheckoutSessionAttempt.order_id == order_id)
                )
                == 1
            )
    finally:
        proceed.set()
        engine.dispose()


@pytest.fixture()
def payable_order(
    db: Session,
    user: User,
    settings: Settings,
    selections: tuple[CakeSize, CakeFlavor, CakeDecoration, Accompaniment],
) -> CheckoutOrder:
    size, flavor, decoration, accompaniment = selections
    user.stripe_id = f"cus_{uuid4().hex}"
    settings.FRONTEND_URL = "http://localhost:4200/user/cart"
    order = CheckoutOrder(
        user=user,
        cake_size=size,
        cake_flavor=flavor,
        cake_decoration=decoration,
        accompaniment=accompaniment,
        accompaniment_quantity=2,
    )
    db.add(order)
    db.commit()
    return order


def stripe_session(
    session_id: str, *, state: str = "open", payment: str = "unpaid"
) -> stripe.checkout.Session:
    return stripe.checkout.Session.construct_from(
        {
            "id": session_id,
            "mode": "payment",
            "status": state,
            "payment_status": payment,
            "url": f"https://checkout.stripe.com/{session_id}"
            if state == "open"
            else None,
        },
        None,
    )


def test_session_creation_reuses_open_session_and_webhook_records_payment(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    user: User,
    settings: Settings,
    payable_order: CheckoutOrder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = stripe_session(f"cs_{uuid4().hex}")
    create = MagicMock(return_value=session)
    retrieve = MagicMock(return_value=session)
    monkeypatch.setattr(stripe.checkout.Session, "create", create)
    monkeypatch.setattr(stripe.checkout.Session, "retrieve", retrieve)
    payload = {"checkout_order_id": payable_order.id}

    assert client.post(PREFIX + "/checkout-session", json=payload).status_code == 401
    response = client.post(PREFIX + "/checkout-session", headers=headers, json=payload)
    assert response.status_code == 200
    assert response.json()["url"] == session.url
    assert create.call_count == 1
    args = create.call_args.kwargs
    assert args["customer"] == user.stripe_id
    assert args["success_url"] == args["cancel_url"] == settings.FRONTEND_URL
    assert args["client_reference_id"] == str(payable_order.id)
    assert payable_order.cake_size.price is not None
    assert payable_order.cake_decoration is not None
    assert payable_order.cake_decoration.price is not None
    assert payable_order.accompaniment is not None
    assert payable_order.accompaniment.price is not None
    assert args["line_items"] == [
        {"price": payable_order.cake_size.price.stripe_id, "quantity": 1},
        {"price": payable_order.cake_decoration.price.stripe_id, "quantity": 1},
        {"price": payable_order.accompaniment.price.stripe_id, "quantity": 2},
    ]
    assert db.get(CheckoutSessionReservation, payable_order.id) is None
    assert payable_order.stripe_id == session.id
    assert db.scalar(select(func.count()).select_from(CheckoutSessionAttempt)) == 1

    again = client.post(PREFIX + "/checkout-session", headers=headers, json=payload)
    assert again.status_code == 200
    assert again.json()["url"] == response.json()["url"]
    assert create.call_count == retrieve.call_count == 1

    process_event(
        WebhookEvent.model_validate(
            {
                "id": f"evt_{uuid4().hex}",
                "type": "checkout.session.completed",
                "data": {
                    "object": {
                        "id": session.id,
                        "mode": "payment",
                        "payment_status": "paid",
                        "amount_total": 14000,
                        "currency": "brl",
                    }
                },
            }
        ),
        db,
    )
    db.refresh(payable_order)
    payment = db.scalar(select(FinanceRecord))
    assert payable_order.paid and payable_order.uuid is not None
    assert payment is not None
    assert payment.checkout_order_id == payable_order.id
    assert payment.amount == 14000


@pytest.mark.parametrize(
    "reason",
    ["inactive", "paid", "cancelled", "other", "customer", "url", "price", "zero"],
)
def test_session_rejects_unpayable_orders(
    reason: str,
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    settings: Settings,
    payable_order: CheckoutOrder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create = MagicMock()
    monkeypatch.setattr(stripe.checkout.Session, "create", create)
    if reason == "inactive":
        payable_order.active = False
    elif reason == "paid":
        payable_order.paid = True
    elif reason == "cancelled":
        payable_order.cancelled_at = datetime.now(UTC)
    elif reason == "other":
        payable_order.user = User(
            name="Other", email="other@example.com", password="hash"
        )
    elif reason == "customer":
        payable_order.user.stripe_id = None
    elif reason == "url":
        settings.FRONTEND_URL = "http://["
    elif reason == "price":
        assert payable_order.cake_size.price is not None
        payable_order.cake_size.price.active = False
    elif reason == "zero":
        for item in (
            payable_order.cake_size,
            payable_order.cake_decoration,
            payable_order.accompaniment,
        ):
            assert item is not None and item.price is not None
            item.price.amount = 0
    db.commit()
    response = client.post(
        PREFIX + "/checkout-session",
        headers=headers,
        json={"checkout_order_id": payable_order.id},
    )
    assert response.status_code in {404, 409, 422, 503}
    create.assert_not_called()
    assert db.get(CheckoutSessionReservation, payable_order.id) is None


def test_uncertain_stripe_failure_retries_snapshot_and_freezes_order(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    payable_order: CheckoutOrder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = stripe_session(f"cs_{uuid4().hex}")
    create = MagicMock(side_effect=[stripe.APIConnectionError("timeout"), session])
    monkeypatch.setattr(stripe.checkout.Session, "create", create)
    path = PREFIX + "/checkout-session"
    payload = {"checkout_order_id": payable_order.id}
    assert client.post(path, headers=headers, json=payload).status_code == 502
    assert db.get(CheckoutSessionReservation, payable_order.id) is not None
    assert (
        client.put(
            f"{PREFIX}/checkout/{payable_order.id}",
            headers=headers,
            json={"delivery": False},
        ).status_code
        == 409
    )
    assert (
        client.delete(
            f"{PREFIX}/checkout/{payable_order.id}", headers=headers
        ).status_code
        == 409
    )
    assert payable_order.cake_size.price is not None
    payable_order.cake_size.price.stripe_id = f"price_{uuid4().hex}"
    db.commit()

    response = client.post(path, headers=headers, json=payload)
    assert response.status_code == 200
    assert create.call_args_list[0] == create.call_args_list[1]
    assert db.get(CheckoutSessionReservation, payable_order.id) is None
    assert db.scalar(select(func.count()).select_from(CheckoutSessionAttempt)) == 1


def test_commit_failure_after_stripe_success_is_recoverable(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    payable_order: CheckoutOrder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = stripe_session(f"cs_{uuid4().hex}")
    create = MagicMock(return_value=session)
    monkeypatch.setattr(stripe.checkout.Session, "create", create)
    original_commit = db.commit
    commits = 0

    def fail_second_commit() -> None:
        nonlocal commits
        commits += 1
        if commits == 2:
            raise SQLAlchemyError()
        original_commit()

    payload = {"checkout_order_id": payable_order.id}
    with monkeypatch.context() as patch:
        patch.setattr(db, "commit", fail_second_commit)
        assert (
            client.post(
                PREFIX + "/checkout-session", headers=headers, json=payload
            ).status_code
            == 500
        )
    assert db.get(CheckoutSessionReservation, payable_order.id) is not None
    assert (
        client.post(
            PREFIX + "/checkout-session", headers=headers, json=payload
        ).status_code
        == 200
    )
    assert create.call_args_list[0] == create.call_args_list[1]
    assert db.scalar(select(func.count()).select_from(CheckoutSessionAttempt)) == 1


@pytest.mark.parametrize(
    ("state", "payment", "expected"),
    [
        ("complete", "unpaid", 409),
        ("complete", "paid", 409),
        ("expired", "unpaid", 200),
    ],
)
def test_historical_sessions_guard_against_duplicate_payment(
    state: str,
    payment: str,
    expected: int,
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    payable_order: CheckoutOrder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    previous = stripe_session(f"cs_{uuid4().hex}", state=state, payment=payment)
    payable_order.stripe_id = previous.id
    db.add(CheckoutSessionAttempt(order_id=payable_order.id, stripe_id=previous.id))
    db.commit()
    assert payable_order.cake_size.price is not None
    payable_order.cake_size.price.stripe_id = f"price_{uuid4().hex}"
    db.commit()
    replacement = stripe_session(f"cs_{uuid4().hex}")
    create = MagicMock(return_value=replacement)
    monkeypatch.setattr(
        stripe.checkout.Session, "retrieve", MagicMock(return_value=previous)
    )
    monkeypatch.setattr(stripe.checkout.Session, "create", create)
    response = client.post(
        PREFIX + "/checkout-session",
        headers=headers,
        json={"checkout_order_id": payable_order.id},
    )
    assert response.status_code == expected
    assert create.call_count == (1 if expected == 200 else 0)
    if expected == 200:
        assert (
            create.call_args.kwargs["line_items"][0]["price"]
            == payable_order.cake_size.price.stripe_id
        )
    assert db.scalar(select(func.count()).select_from(CheckoutSessionAttempt)) == (
        2 if expected == 200 else 1
    )


@pytest.mark.parametrize("age_hours", [24, -1])
def test_old_uncertain_reservation_and_invalid_response_fail_closed(
    age_hours: int,
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    payable_order: CheckoutOrder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    invalid = stripe_session(f"cs_{uuid4().hex}")
    invalid.url = "https://["
    create = MagicMock(return_value=invalid)
    monkeypatch.setattr(stripe.checkout.Session, "create", create)
    payload = {"checkout_order_id": payable_order.id}
    assert (
        client.post(
            PREFIX + "/checkout-session", headers=headers, json=payload
        ).status_code
        == 502
    )
    reservation = db.get(CheckoutSessionReservation, payable_order.id)
    assert reservation is not None
    reservation.created_at = datetime.now(UTC) - timedelta(hours=age_hours)
    db.commit()
    assert (
        client.post(
            PREFIX + "/checkout-session", headers=headers, json=payload
        ).status_code
        == 409
    )
    assert create.call_count == 1


def test_multiple_open_sessions_require_reconciliation(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    payable_order: CheckoutOrder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = stripe_session(f"cs_{uuid4().hex}")
    second = stripe_session(f"cs_{uuid4().hex}")
    payable_order.stripe_id = first.id
    db.add_all(
        [
            CheckoutSessionAttempt(order_id=payable_order.id, stripe_id=first.id),
            CheckoutSessionAttempt(order_id=payable_order.id, stripe_id=second.id),
        ]
    )
    db.commit()
    sessions = {first.id: first, second.id: second}
    create = MagicMock()
    monkeypatch.setattr(
        stripe.checkout.Session, "retrieve", lambda session_id: sessions[session_id]
    )
    monkeypatch.setattr(stripe.checkout.Session, "create", create)
    response = client.post(
        PREFIX + "/checkout-session",
        headers=headers,
        json={"checkout_order_id": payable_order.id},
    )
    assert response.status_code == 409
    create.assert_not_called()


def test_concurrent_session_requests_create_only_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = create_engine(
        URL.create("sqlite", database=str(tmp_path / "session-concurrency.db")),
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    entered = Event()
    proceed = Event()
    second_started = Event()
    stripe_result = stripe_session(f"cs_{uuid4().hex}")
    try:
        with Session(engine) as db:
            order = CheckoutOrder(
                user=User(
                    name="Customer",
                    email="race@example.com",
                    password="hash",
                    stripe_id=f"cus_{uuid4().hex}",
                ),
                cake_size=CakeSize(
                    name="Size",
                    stripe_id=f"prod_{uuid4().hex}",
                    price=Price(amount=100, stripe_id=f"price_{uuid4().hex}"),
                ),
                cake_flavor=CakeFlavor(name="Flavor"),
            )
            db.add(order)
            db.commit()
            order_id, user_id = order.id, order.user_id

        def create_session(**_kwargs: object) -> stripe.checkout.Session:
            entered.set()
            if not proceed.wait(timeout=10):
                raise TimeoutError
            return stripe_result

        create = MagicMock(side_effect=create_session)
        monkeypatch.setattr(stripe.checkout.Session, "create", create)
        monkeypatch.setattr(
            stripe.checkout.Session, "retrieve", MagicMock(return_value=stripe_result)
        )

        def submit(started: Event | None = None) -> str:
            with Session(engine) as db:
                if started is not None:
                    started.set()
                return checkout_session.create_checkout_session(
                    db, user_id, order_id, "http://localhost:4200/user/cart"
                )

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(submit)
            assert entered.wait(timeout=10)
            second = executor.submit(submit, second_started)
            assert second_started.wait(timeout=10)
            proceed.set()
            assert (
                first.result(timeout=10)
                == second.result(timeout=10)
                == stripe_result.url
            )
        assert create.call_count == 1
        with Session(engine) as db:
            assert (
                db.scalar(select(func.count()).select_from(CheckoutSessionAttempt)) == 1
            )
            assert db.get(CheckoutSessionReservation, order_id) is None
    finally:
        proceed.set()
        engine.dispose()
