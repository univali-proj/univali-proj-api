import os
import re
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from email.message import Message
from io import BytesIO
import mimetypes
from pathlib import Path
from threading import Barrier
from unittest.mock import MagicMock
from uuid import UUID, uuid4

os.environ.setdefault("APP_ENV", "testing")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("SECRET_KEY", "test-secret-key-with-at-least-32-bytes")

import pytest
import stripe
from fastapi import HTTPException
from fastapi.testclient import TestClient
from jinja2 import TemplateNotFound
from pypdf import PdfReader
from pypdf.generic import ContentStream
from sqlalchemy import create_engine, func, select
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Environment, Settings
from app.core.database import Base, get_db
from app.core.security import create_access_token
from app.main import create_app
from app.models.finance_record import FinanceRecord
from app.models.product import (
    Accompaniment,
    CakeDecoration,
    CakeFlavor,
    CakeSize,
    CheckoutOrder,
)
from app.models.user import User, UserRole
from app.services.finance_records import record_refund
from app.services.finance_report import templates as finance_templates

PREFIX = "/api/v1/admin"
SECRET = "test-secret-key-with-at-least-32-bytes"
CATALOG = [
    ("/cake-sizes", CakeSize),
    ("/cake-decorations", CakeDecoration),
    ("/accompaniments", Accompaniment),
]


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
def headers(db: Session, settings: Settings) -> dict[str, str]:
    admin = User(
        name="Admin", email="admin@example.com", password="hash", role=UserRole.ADMIN
    )
    db.add(admin)
    db.commit()
    return {
        "Authorization": f"Bearer {create_access_token(admin.id, settings=settings)}"
    }


@pytest.fixture()
def stripe_calls(monkeypatch: pytest.MonkeyPatch) -> dict[str, MagicMock]:
    calls = {
        "product_create": MagicMock(
            side_effect=lambda **_: stripe.Product(f"prod_{uuid4().hex}")
        ),
        "price_create": MagicMock(
            side_effect=lambda **_: stripe.Price(f"price_{uuid4().hex}")
        ),
        "product_modify": MagicMock(),
        "price_modify": MagicMock(),
    }
    monkeypatch.setattr(stripe.Product, "create", calls["product_create"])
    monkeypatch.setattr(stripe.Price, "create", calls["price_create"])
    monkeypatch.setattr(stripe.Product, "modify", calls["product_modify"])
    monkeypatch.setattr(stripe.Price, "modify", calls["price_modify"])
    return calls


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/orders"),
        ("GET", "/orders/count"),
        ("GET", "/finance-records"),
        ("GET", "/finance-records/download"),
        ("POST", "/orders/1/cancel"),
        ("DELETE", "/orders/1"),
        ("POST", "/orders/1/refund"),
        *[("GET", path) for path, _ in CATALOG],
        *[("POST", path) for path, _ in CATALOG],
        *[("PUT", f"{path}/1") for path, _ in CATALOG],
        ("GET", "/cake-flavors"),
        ("POST", "/cake-flavors"),
        ("PUT", "/cake-flavors/1"),
    ],
)
def test_admin_endpoints_require_admin(
    client: TestClient, db: Session, settings: Settings, method: str, path: str
) -> None:
    assert client.request(method, PREFIX + path).status_code == 401
    user = User(
        name="User", email="user@example.com", password="hash", role=UserRole.USER
    )
    db.add(user)
    db.commit()
    token = create_access_token(user.id, settings=settings)
    assert (
        client.request(
            method, PREFIX + path, headers={"Authorization": f"Bearer {token}"}
        ).status_code
        == 403
    )


@pytest.mark.parametrize(("path", "model"), CATALOG)
def test_priced_catalog_create_list_and_update(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    stripe_calls: dict[str, MagicMock],
    path: str,
    model: type[CakeSize] | type[CakeDecoration] | type[Accompaniment],
) -> None:
    name = "Chocolate"
    initial_amount = 2500
    response = client.post(
        PREFIX + path, headers=headers, json={"name": name, "price": initial_amount}
    )
    assert response.status_code == 201
    item = db.get(model, response.json()["id"])
    assert item is not None
    assert item.price is not None
    assert item.price.amount == initial_amount
    stripe_calls["product_create"].assert_called_once_with(name=name, active=True)
    stripe_calls["price_create"].assert_called_once_with(
        product=item.stripe_id, unit_amount=initial_amount, currency=item.price.currency
    )
    assert response.json()["price"] == initial_amount
    original_price_id = item.price.stripe_id

    listing = client.get(PREFIX + path, headers=headers)
    assert listing.status_code == 200
    assert listing.json()["total"] == 1
    assert listing.json()["items"][0]["price"] == initial_amount

    updated_amount = 3600
    stripe_calls["price_create"].reset_mock()
    updated = client.put(
        f"{PREFIX}{path}/{item.id}",
        headers=headers,
        json={"price": updated_amount, "name": None, "active": None},
    )
    assert updated.status_code == 200
    assert updated.json()["price"] == updated_amount
    assert item.price.amount == updated_amount
    assert item.price.stripe_id != original_price_id
    stripe_calls["price_create"].assert_called_once_with(
        product=item.stripe_id, unit_amount=updated_amount, currency=item.price.currency
    )
    stripe_calls["price_modify"].assert_not_called()
    stripe_calls["product_modify"].assert_not_called()

    stripe_calls["price_create"].reset_mock()
    new_name = "Baunilha"
    renamed = client.put(
        f"{PREFIX}{path}/{item.id}",
        headers=headers,
        json={"name": new_name, "active": False, "price": None},
    )
    assert renamed.status_code == 200
    assert item.name == new_name
    assert item.active is False
    stripe_calls["product_modify"].assert_called_once_with(
        item.stripe_id, name=new_name, active=False
    )
    stripe_calls["price_create"].assert_not_called()
    assert client.get(PREFIX + path, headers=headers).json()["total"] == 1


def test_flavors_are_local_only(
    client: TestClient, headers: dict[str, str], stripe_calls: dict[str, MagicMock]
) -> None:
    name = "Chocolate"
    created = client.post(
        PREFIX + "/cake-flavors", headers=headers, json={"name": name}
    )
    assert created.status_code == 201
    assert created.json()["name"] == name
    assert created.json()["price"] is None
    item_id = created.json()["id"]
    updated = client.put(
        f"{PREFIX}/cake-flavors/{item_id}",
        headers=headers,
        json={"name": None, "active": False},
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == name
    assert updated.json()["active"] is False
    listing = client.get(PREFIX + "/cake-flavors", headers=headers)
    assert listing.json()["items"][0]["price"] is None
    assert all(call.call_count == 0 for call in stripe_calls.values())
    invalid = client.post(
        PREFIX + "/cake-flavors", headers=headers, json={"name": name, "price": 100}
    )
    assert invalid.status_code == 422


@pytest.mark.parametrize("failure_point", ["product_create", "price_create"])
def test_stripe_creation_failure_does_not_save_product(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    stripe_calls: dict[str, MagicMock],
    failure_point: str,
) -> None:
    sensitive_error = "stripe-error-sentinel"
    stripe_calls[failure_point].side_effect = stripe.APIConnectionError(sensitive_error)
    response = client.post(
        PREFIX + "/cake-sizes", headers=headers, json={"name": "Size", "price": 500}
    )
    assert response.status_code == 502
    assert isinstance(response.json()["detail"], str)
    assert sensitive_error not in response.json()["detail"]
    assert db.scalar(select(CakeSize)) is None
    if failure_point == "price_create":
        assert stripe_calls["product_modify"].call_count == 1
    else:
        stripe_calls["price_create"].assert_not_called()


def test_failed_stripe_update_preserves_local_product(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    stripe_calls: dict[str, MagicMock],
) -> None:
    initial_amount = 500
    created = client.post(
        PREFIX + "/cake-sizes",
        headers=headers,
        json={"name": "Size", "price": initial_amount},
    )
    item = db.get(CakeSize, created.json()["id"])
    assert item is not None and item.price is not None
    old_price_id = item.price.stripe_id
    stripe_calls["price_create"].side_effect = stripe.APIConnectionError("failure")
    response = client.put(
        f"{PREFIX}/cake-sizes/{item.id}", headers=headers, json={"price": 600}
    )
    assert response.status_code == 502
    assert item.price.amount == initial_amount
    assert item.price.stripe_id == old_price_id
    stripe_calls["product_modify"].assert_not_called()


def test_update_failure_after_price_creation_archives_only_new_price(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    stripe_calls: dict[str, MagicMock],
) -> None:
    old_name = "Size"
    initial_amount = 500
    created = client.post(
        PREFIX + "/cake-sizes",
        headers=headers,
        json={"name": old_name, "price": initial_amount},
    )
    item = db.get(CakeSize, created.json()["id"])
    assert item is not None and item.price is not None
    old_price_id = item.price.stripe_id
    new_price = stripe.Price(f"price_{uuid4().hex}")
    stripe_calls["price_create"].side_effect = None
    stripe_calls["price_create"].return_value = new_price
    stripe_calls["product_modify"].side_effect = stripe.APIConnectionError("failure")

    response = client.put(
        f"{PREFIX}/cake-sizes/{item.id}",
        headers=headers,
        json={"name": "New", "price": 600},
    )
    assert response.status_code == 502
    assert item.name == old_name
    assert item.price.amount == initial_amount
    assert item.price.stripe_id == old_price_id
    stripe_calls["price_modify"].assert_called_once_with(new_price.id, active=False)


def test_missing_stripe_response_id_does_not_save_product(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    stripe_calls: dict[str, MagicMock],
) -> None:
    stripe_calls["product_create"].side_effect = None
    stripe_calls["product_create"].return_value = stripe.Product()
    response = client.post(
        PREFIX + "/cake-sizes", headers=headers, json={"name": "Size", "price": 500}
    )
    assert response.status_code == 502
    assert db.scalar(select(CakeSize)) is None
    stripe_calls["price_create"].assert_not_called()


def test_single_field_and_empty_updates(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    stripe_calls: dict[str, MagicMock],
) -> None:
    created = client.post(
        PREFIX + "/cake-sizes", headers=headers, json={"name": "Size", "price": 500}
    )
    item = db.get(CakeSize, created.json()["id"])
    assert item is not None
    path = f"{PREFIX}/cake-sizes/{item.id}"
    renamed = "Renamed"
    assert client.put(path, headers=headers, json={"name": renamed}).status_code == 200
    stripe_calls["product_modify"].assert_called_once_with(item.stripe_id, name=renamed)
    stripe_calls["product_modify"].reset_mock()
    assert client.put(path, headers=headers, json={"active": False}).status_code == 200
    stripe_calls["product_modify"].assert_called_once_with(item.stripe_id, active=False)
    stripe_calls["product_modify"].reset_mock()
    stripe_calls["price_create"].reset_mock()
    response = client.put(
        path, headers=headers, json={"name": None, "active": None, "price": None}
    )
    assert response.status_code == 200
    assert response.json()["name"] == renamed
    assert response.json()["active"] is False
    stripe_calls["product_modify"].assert_not_called()
    stripe_calls["price_create"].assert_not_called()


def test_missing_catalog_price_is_reported(
    client: TestClient, db: Session, headers: dict[str, str]
) -> None:
    item = CakeSize(name="Size", stripe_id=f"prod_{uuid4().hex}")
    db.add(item)
    db.commit()
    response = client.put(
        f"{PREFIX}/cake-sizes/{item.id}", headers=headers, json={"price": 500}
    )
    assert response.status_code == 409


def test_commit_failure_reports_uncertain_state_without_disabling_remote_product(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    stripe_calls: dict[str, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(db, "commit", MagicMock(side_effect=SQLAlchemyError()))
    response = client.post(
        PREFIX + "/cake-sizes", headers=headers, json={"name": "Size", "price": 500}
    )
    assert response.status_code == 500
    assert db.scalar(select(CakeSize)) is None
    stripe_calls["product_modify"].assert_not_called()
    stripe_calls["price_modify"].assert_not_called()


def test_update_commit_failure_keeps_remote_objects_for_reconciliation(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    stripe_calls: dict[str, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initial_amount = 500
    created = client.post(
        PREFIX + "/cake-sizes",
        headers=headers,
        json={"name": "Size", "price": initial_amount},
    )
    item = db.get(CakeSize, created.json()["id"])
    assert item is not None and item.price is not None
    old_price_id = item.price.stripe_id
    monkeypatch.setattr(db, "commit", MagicMock(side_effect=SQLAlchemyError()))
    response = client.put(
        f"{PREFIX}/cake-sizes/{item.id}", headers=headers, json={"price": 600}
    )
    assert response.status_code == 500
    assert item.price.amount == initial_amount
    assert item.price.stripe_id == old_price_id
    stripe_calls["price_modify"].assert_not_called()
    stripe_calls["product_modify"].assert_not_called()


def test_paid_active_orders_and_pagination(
    client: TestClient, db: Session, headers: dict[str, str]
) -> None:
    user = User(name="Customer", email="customer@example.com", password="hash")
    size = CakeSize(name="Size", stripe_id="prod_size")
    flavor = CakeFlavor(name="Flavor")
    decoration = CakeDecoration(name="Decoration", stripe_id="prod_decoration")
    accompaniment = Accompaniment(name="Accompaniment", stripe_id="prod_accompaniment")
    orders = [
        CheckoutOrder(
            user=user, cake_size=size, cake_flavor=flavor, paid=paid, active=active
        )
        for paid, active in [(True, True), (True, True), (True, False), (False, True)]
    ]
    orders[1].cake_decoration = decoration
    orders[1].accompaniment = accompaniment
    orders[1].accompaniment_quantity = 2
    delivery_address = "Rua de teste, 123"
    orders[1].delivery = True
    orders[1].address = delivery_address
    db.add_all(orders)
    db.commit()

    count = client.get(PREFIX + "/orders/count", headers=headers)
    assert count.status_code == 200
    assert count.json()["count"] == 2
    first = client.get(PREFIX + "/orders", headers=headers, params={"page_size": 1})
    second = client.get(
        PREFIX + "/orders", headers=headers, params={"page_size": 1, "page": 2}
    )
    assert first.status_code == second.status_code == 200
    assert first.json()["total"] == second.json()["total"] == count.json()["count"]
    assert first.json()["items"][0]["id"] == orders[1].id
    assert second.json()["items"][0]["id"] == orders[0].id
    assert first.json()["items"][0]["user"]["id"] == user.id
    assert first.json()["items"][0]["cake_flavor"]["id"] == flavor.id
    assert first.json()["items"][0]["cake_decoration"]["id"] == decoration.id
    assert first.json()["items"][0]["accompaniment"]["id"] == accompaniment.id
    assert first.json()["items"][0]["accompaniment_quantity"] == 2
    assert second.json()["items"][0]["cake_decoration"] is None
    assert second.json()["items"][0]["accompaniment"] is None
    assert first.json()["items"][0]["delivery"] is True
    assert first.json()["items"][0]["address"] == delivery_address
    assert second.json()["items"][0]["delivery"] is False
    assert second.json()["items"][0]["address"] is None


def test_catalog_pagination_and_validation(
    client: TestClient, db: Session, headers: dict[str, str]
) -> None:
    db.add_all([CakeFlavor(name=f"Flavor {index}") for index in range(3)])
    db.commit()
    response = client.get(
        PREFIX + "/cake-flavors", headers=headers, params={"page": 2, "page_size": 2}
    )
    assert response.status_code == 200
    assert response.json()["total"] == 3
    assert len(response.json()["items"]) == 1
    assert (
        client.get(
            PREFIX + "/cake-flavors", headers=headers, params={"page_size": 101}
        ).status_code
        == 422
    )
    assert (
        client.post(
            PREFIX + "/cake-sizes", headers=headers, json={"name": "Size", "price": -1}
        ).status_code
        == 422
    )


def test_order_uuid_filter_matches_exactly_and_preserves_paid_active_filter(
    client: TestClient, db: Session, headers: dict[str, str]
) -> None:
    user = User(name="Customer", email="customer@example.com", password="hash")
    size = CakeSize(name="Size", stripe_id=f"prod_{uuid4().hex}")
    flavor = CakeFlavor(name="Flavor")
    orders = [
        CheckoutOrder(
            user=user,
            cake_size=size,
            cake_flavor=flavor,
            paid=paid,
            active=active,
            uuid=uuid4(),
        )
        for paid, active in [(True, True), (True, True), (True, False), (False, True)]
    ]
    db.add_all(orders)
    db.commit()
    target_uuid = orders[0].uuid
    assert target_uuid is not None
    response = client.get(
        PREFIX + "/orders",
        headers=headers,
        params={"filter": str(target_uuid).upper(), "page_size": 1},
    )
    assert response.status_code == 200
    result = response.json()
    assert result["total"] == 1
    assert len(result["items"]) == 1
    assert result["items"][0]["id"] == orders[0].id
    assert UUID(result["items"][0]["uuid"]) == target_uuid
    second_page = client.get(
        PREFIX + "/orders",
        headers=headers,
        params={"filter": str(target_uuid), "page": 2, "page_size": 1},
    ).json()
    assert second_page["total"] == 1
    assert not second_page["items"]
    for unmatched_uuid in [uuid4(), orders[2].uuid, orders[3].uuid]:
        unmatched = client.get(
            PREFIX + "/orders", headers=headers, params={"filter": str(unmatched_uuid)}
        )
        assert unmatched.status_code == 200
        assert unmatched.json()["total"] == 0
        assert not unmatched.json()["items"]
    for invalid_filter in ["", "not-a-uuid"]:
        assert (
            client.get(
                PREFIX + "/orders", headers=headers, params={"filter": invalid_filter}
            ).status_code
            == 422
        )
    assert client.get(PREFIX + "/orders", headers=headers).json()["total"] == 2
    assert client.get(PREFIX + "/orders/count", headers=headers).json()["count"] == 2


@pytest.fixture()
def cancellable_order(db: Session) -> CheckoutOrder:
    order = CheckoutOrder(
        user=User(name="Customer", email="customer@example.com", password="hash"),
        cake_size=CakeSize(name="Size", stripe_id=f"prod_{uuid4().hex}"),
        cake_flavor=CakeFlavor(name="Flavor"),
    )
    db.add(order)
    db.commit()
    return order


@pytest.mark.parametrize("admin_first", [False, True])
@pytest.mark.parametrize(
    ("paid", "active"), [(False, True), (True, True), (True, False)]
)
def test_cancellation_records_utc_time_without_changing_payment_or_activity(
    client: TestClient,
    db: Session,
    settings: Settings,
    headers: dict[str, str],
    cancellable_order: CheckoutOrder,
    monkeypatch: pytest.MonkeyPatch,
    admin_first: bool,
    paid: bool,
    active: bool,
) -> None:
    order = cancellable_order
    payment_time = datetime.now(UTC) - timedelta(days=1) if paid else None
    order.paid = paid
    order.paid_at = payment_time
    order.active = active
    order_uuid = uuid4() if paid else None
    order.uuid = order_uuid
    db.commit()
    owner_token = create_access_token(order.user_id, settings=settings)
    owner_headers = {"Authorization": f"Bearer {owner_token}"}
    owner_path = f"/api/v1/orders/{order.id}/cancel"
    admin_path = f"{PREFIX}/orders/{order.id}/cancel"
    first_path, first_headers = (
        (admin_path, headers) if admin_first else (owner_path, owner_headers)
    )
    before = datetime.now(UTC)
    response = client.post(first_path, headers=first_headers)
    after = datetime.now(UTC)
    assert response.status_code == 200
    first_time = datetime.fromisoformat(response.json()["cancelled_at"])
    assert first_time.utcoffset() == timedelta(0)
    assert before <= first_time <= after
    assert response.json()["paid"] is paid
    assert response.json()["active"] is active
    if order_uuid is None:
        assert response.json()["uuid"] is None
    else:
        assert UUID(response.json()["uuid"]) == order_uuid

    clock = MagicMock()
    clock.now.return_value = after + timedelta(hours=1)
    monkeypatch.setattr("app.services.checkout_orders.datetime", clock)
    second_path, second_headers = (
        (owner_path, owner_headers) if admin_first else (admin_path, headers)
    )
    repeated = client.post(second_path, headers=second_headers)
    assert repeated.status_code == 200
    assert datetime.fromisoformat(repeated.json()["cancelled_at"]) == first_time
    if order_uuid is None:
        assert repeated.json()["uuid"] is None
    else:
        assert UUID(repeated.json()["uuid"]) == order_uuid
    with Session(db.get_bind()) as persisted_db:
        persisted = persisted_db.get(CheckoutOrder, order.id)
        assert persisted is not None
        assert persisted.cancelled_at is not None
        assert persisted.cancelled_at.replace(tzinfo=UTC) == first_time
        assert persisted.paid is paid
        assert persisted.active is active
        assert persisted.uuid == order_uuid
        if payment_time is None:
            assert persisted.paid_at is None
        else:
            assert persisted.paid_at is not None
            assert persisted.paid_at.replace(tzinfo=UTC) == payment_time
    if paid and active:
        listing = client.get(PREFIX + "/orders", headers=headers).json()
        assert listing["total"] == 1
        item = listing["items"][0]
        assert datetime.fromisoformat(item["cancelled_at"]) == first_time
        assert datetime.fromisoformat(item["paid_at"]) == payment_time
        assert (
            client.get(PREFIX + "/orders/count", headers=headers).json()["count"] == 1
        )


def test_cancellation_requires_ownership_and_active_authentication(
    client: TestClient,
    db: Session,
    settings: Settings,
    headers: dict[str, str],
    cancellable_order: CheckoutOrder,
) -> None:
    order = cancellable_order
    owner_path = f"/api/v1/orders/{order.id}/cancel"
    assert client.post(owner_path).status_code == 401
    assert client.post(owner_path, headers=headers).status_code == 404
    assert (
        client.post(
            f"{PREFIX}/orders/{order.id + 1}/cancel", headers=headers
        ).status_code
        == 404
    )
    owner_token = create_access_token(order.user_id, settings=settings)
    owner_headers = {"Authorization": f"Bearer {owner_token}"}
    assert (
        client.post(
            f"/api/v1/orders/{order.id + 1}/cancel", headers=owner_headers
        ).status_code
        == 404
    )
    order.user.active = False
    db.commit()
    assert client.post(owner_path, headers=owner_headers).status_code == 403
    db.refresh(order)
    assert order.cancelled_at is None


@pytest.mark.parametrize("admin", [False, True])
def test_cancellation_commit_failure_rolls_back_and_allows_retry(
    client: TestClient,
    db: Session,
    settings: Settings,
    headers: dict[str, str],
    cancellable_order: CheckoutOrder,
    monkeypatch: pytest.MonkeyPatch,
    admin: bool,
) -> None:
    order = cancellable_order
    owner_token = create_access_token(order.user_id, settings=settings)
    request_headers = headers if admin else {"Authorization": f"Bearer {owner_token}"}
    prefix = PREFIX if admin else "/api/v1"
    path = f"{prefix}/orders/{order.id}/cancel"
    with monkeypatch.context() as patch:
        patch.setattr(db, "commit", MagicMock(side_effect=SQLAlchemyError()))
        failed = client.post(path, headers=request_headers)
        assert failed.status_code == 500
        assert isinstance(failed.json()["detail"], str)
    db.refresh(order)
    assert order.cancelled_at is None
    assert order.paid is False
    assert order.active is True
    assert client.post(path, headers=request_headers).status_code == 200
    db.refresh(order)
    assert order.cancelled_at is not None


@pytest.mark.parametrize("cancelled", [False, True])
def test_conclusion_keeps_order_history_and_removes_it_from_active_orders(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    cancellable_order: CheckoutOrder,
    cancelled: bool,
) -> None:
    order = cancellable_order
    order_uuid = uuid4()
    payment_time = datetime.now(UTC) - timedelta(days=1)
    cancellation_time = datetime.now(UTC) if cancelled else None
    order.uuid = order_uuid
    order.paid = True
    order.paid_at = payment_time
    order.cancelled_at = cancellation_time
    db.commit()
    assert client.get(PREFIX + "/orders/count", headers=headers).json()["count"] == 1
    path = f"{PREFIX}/orders/{order.id}"
    response = client.delete(path, headers=headers)
    assert response.status_code == 200
    result = response.json()
    assert result["id"] == order.id
    assert result["active"] is False
    assert result["paid"] is True
    assert UUID(result["uuid"]) == order_uuid
    assert datetime.fromisoformat(result["paid_at"]) == payment_time
    if cancellation_time is None:
        assert result["cancelled_at"] is None
    else:
        assert datetime.fromisoformat(result["cancelled_at"]) == cancellation_time
    assert client.delete(path, headers=headers).status_code == 200
    with Session(db.get_bind()) as persisted_db:
        persisted = persisted_db.get(CheckoutOrder, order.id)
        assert persisted is not None
        assert persisted.active is False
        assert persisted.paid is True
        assert persisted.uuid == order_uuid
        assert persisted.paid_at is not None
        assert persisted.paid_at.replace(tzinfo=UTC) == payment_time
        if cancellation_time is None:
            assert persisted.cancelled_at is None
        else:
            assert persisted.cancelled_at is not None
            assert persisted.cancelled_at.replace(tzinfo=UTC) == cancellation_time
    listing = client.get(
        PREFIX + "/orders", headers=headers, params={"filter": str(order_uuid)}
    ).json()
    assert listing["total"] == 0
    assert not listing["items"]
    assert client.get(PREFIX + "/orders", headers=headers).json()["total"] == 0
    assert client.get(PREFIX + "/orders/count", headers=headers).json()["count"] == 0


def test_conclusion_reports_missing_order_and_invalid_id(
    client: TestClient, headers: dict[str, str], cancellable_order: CheckoutOrder
) -> None:
    assert (
        client.delete(
            f"{PREFIX}/orders/{cancellable_order.id + 1}", headers=headers
        ).status_code
        == 404
    )
    invalid = client.delete(f"{PREFIX}/orders/{uuid4()}", headers=headers)
    assert invalid.status_code == 422
    assert isinstance(invalid.json()["detail"], str)


def test_conclusion_commit_failure_preserves_activity_and_allows_retry(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    cancellable_order: CheckoutOrder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order = cancellable_order
    path = f"{PREFIX}/orders/{order.id}"
    with monkeypatch.context() as patch:
        patch.setattr(db, "commit", MagicMock(side_effect=SQLAlchemyError()))
        failed = client.delete(path, headers=headers)
        assert failed.status_code == 500
        assert isinstance(failed.json()["detail"], str)
    db.refresh(order)
    assert order.active is True
    assert order.paid is False
    assert order.cancelled_at is None
    assert client.delete(path, headers=headers).status_code == 200
    db.refresh(order)
    assert order.active is False


@pytest.fixture()
def recorded_payment(db: Session, cancellable_order: CheckoutOrder) -> FinanceRecord:
    cancellable_order.paid = True
    payment = FinanceRecord(
        checkout_order_id=cancellable_order.id,
        amount=12_000,
        stripe_session_id=f"cs_{uuid4().hex}",
    )
    db.add(payment)
    db.commit()
    return payment


def test_finance_records_paginate_payments_and_refunds_including_concluded_orders(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    cancellable_order: CheckoutOrder,
    recorded_payment: FinanceRecord,
) -> None:
    cancellable_order.cancelled_at = datetime.now(UTC)
    cancellable_order.active = False
    other_order = CheckoutOrder(
        user=cancellable_order.user,
        cake_size=cancellable_order.cake_size,
        cake_flavor=cancellable_order.cake_flavor,
        paid=True,
    )
    db.add(other_order)
    db.commit()
    other_payment = FinanceRecord(
        checkout_order_id=other_order.id,
        amount=8000,
        stripe_session_id=f"cs_{uuid4().hex}",
    )
    refund = FinanceRecord(
        checkout_order_id=cancellable_order.id,
        amount=recorded_payment.amount // 2,
        refund=True,
    )
    db.add_all([other_payment, refund])
    db.commit()
    expected_ids = sorted(
        [recorded_payment.id, other_payment.id, refund.id], reverse=True
    )
    path = PREFIX + "/finance-records"
    first = client.get(path, headers=headers, params={"page_size": 2})
    second = client.get(path, headers=headers, params={"page": 2, "page_size": 2})
    beyond = client.get(path, headers=headers, params={"page": 3, "page_size": 2})
    default = client.get(path, headers=headers)
    assert (
        first.status_code
        == second.status_code
        == beyond.status_code
        == default.status_code
        == 200
    )
    assert (
        first.json()["total"]
        == second.json()["total"]
        == beyond.json()["total"]
        == len(expected_ids)
    )
    assert [item["id"] for item in first.json()["items"]] == expected_ids[:2]
    assert [item["id"] for item in second.json()["items"]] == expected_ids[2:]
    assert not beyond.json()["items"]
    assert [item["id"] for item in default.json()["items"]] == expected_ids
    assert sum(item["refund"] for item in default.json()["items"]) == 1
    assert all(item["checkout_order_uuid"] is None for item in default.json()["items"])


@pytest.mark.parametrize(
    "params",
    [{"page": 0}, {"page": 1_000_001}, {"page_size": 0}, {"page_size": 101}],
)
def test_finance_records_reject_invalid_pagination(
    client: TestClient, headers: dict[str, str], params: dict[str, int]
) -> None:
    response = client.get(PREFIX + "/finance-records", headers=headers, params=params)
    assert response.status_code == 422


def test_finance_record_filters_use_order_payment_date_and_uuid(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    cancellable_order: CheckoutOrder,
    recorded_payment: FinanceRecord,
) -> None:
    target_uuid = uuid4()
    cancellable_order.uuid = target_uuid
    cancellable_order.paid_at = datetime(2026, 12, 1, tzinfo=UTC)
    cancellable_order.active = False
    timestamps = [
        datetime(2026, 11, 30, 23, 59, 59, 999999, tzinfo=UTC),
        datetime(2026, 12, 3, 23, 59, 59, 999999, tzinfo=UTC),
        datetime(2026, 12, 4, tzinfo=UTC),
        None,
    ]
    other_orders = [
        CheckoutOrder(
            user=cancellable_order.user,
            cake_size=cancellable_order.cake_size,
            cake_flavor=cancellable_order.cake_flavor,
            paid=True,
            paid_at=timestamp,
            uuid=uuid4(),
        )
        for timestamp in timestamps
    ]
    db.add_all(other_orders)
    db.flush()
    other_payments = [
        FinanceRecord(
            checkout_order_id=order.id,
            amount=100,
            stripe_session_id=f"cs_{uuid4().hex}",
        )
        for order in other_orders
    ]
    refund = FinanceRecord(
        checkout_order_id=cancellable_order.id, amount=100, refund=True
    )
    db.add_all([*other_payments, refund])
    db.commit()
    path = PREFIX + "/finance-records"

    unfiltered = client.get(path, headers=headers).json()
    assert unfiltered["total"] == 6
    target_items = [
        item
        for item in unfiltered["items"]
        if item["checkout_order_id"] == cancellable_order.id
    ]
    assert {item["id"] for item in target_items} == {recorded_payment.id, refund.id}
    assert all(
        UUID(item["checkout_order_uuid"]) == target_uuid for item in target_items
    )

    within = client.get(
        path, headers=headers, params={"from": "2026-12-01", "to": "2026-12-03"}
    ).json()
    expected = {recorded_payment.id, refund.id, other_payments[1].id}
    assert within["total"] == len(expected)
    assert {item["id"] for item in within["items"]} == expected

    after = client.get(path, headers=headers, params={"from": "2026-12-04"}).json()
    assert {item["id"] for item in after["items"]} == {other_payments[2].id}
    before = client.get(path, headers=headers, params={"to": "2026-11-30"}).json()
    assert {item["id"] for item in before["items"]} == {other_payments[0].id}

    filtered = client.get(
        path,
        headers=headers,
        params={
            "from": "2026-12-01",
            "to": "2026-12-03",
            "filter": str(target_uuid).upper(),
            "page_size": 1,
        },
    ).json()
    assert filtered["total"] == 2
    assert len(filtered["items"]) == 1
    assert UUID(filtered["items"][0]["checkout_order_uuid"]) == target_uuid
    missing = client.get(path, headers=headers, params={"filter": str(uuid4())}).json()
    assert missing["total"] == 0
    assert not missing["items"]


@pytest.mark.parametrize(
    "params",
    [
        {"from": "invalid"},
        {"to": "2026-02-30"},
        {"filter": "invalid"},
        {"from": "2026-12-04", "to": "2026-12-03"},
    ],
)
def test_finance_records_reject_invalid_filters(
    client: TestClient, headers: dict[str, str], params: dict[str, str]
) -> None:
    assert (
        client.get(
            PREFIX + "/finance-records", headers=headers, params=params
        ).status_code
        == 422
    )


def test_finance_report_exports_all_matching_records_and_totals(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    cancellable_order: CheckoutOrder,
    recorded_payment: FinanceRecord,
) -> None:
    cancellable_order.uuid = uuid4()
    cancellable_order.paid_at = datetime(2026, 12, 1, tzinfo=UTC)
    other_orders = [
        CheckoutOrder(
            user=User(
                name="Customer",
                email=f"customer-{index}@example.com",
                password="hash",
            ),
            cake_size=cancellable_order.cake_size,
            cake_flavor=cancellable_order.cake_flavor,
            paid=True,
            paid_at=datetime(2026, 12, 2, tzinfo=UTC),
            uuid=uuid4(),
        )
        for index in range(103)
    ]
    db.add_all(other_orders)
    db.flush()
    payments = [
        FinanceRecord(
            checkout_order_id=order.id,
            amount=101 + index,
            stripe_session_id=f"cs_{uuid4().hex}",
        )
        for index, order in enumerate(other_orders)
    ]
    refund = FinanceRecord(
        checkout_order_id=cancellable_order.id, amount=345, refund=True
    )
    db.add_all([*payments, refund])
    db.commit()

    path = PREFIX + "/finance-records/download"
    response = client.get(path, headers=headers)
    assert response.status_code == 200
    assert response.headers["content-type"] == mimetypes.guess_type("report.pdf")[0]
    headers_message = Message()
    headers_message["Content-Disposition"] = response.headers["content-disposition"]
    assert headers_message.get_content_disposition()
    assert Path(
        headers_message.get_filename() or ""
    ).suffix == mimetypes.guess_extension(response.headers["content-type"])
    pdf = PdfReader(BytesIO(response.content))
    assert len(pdf.pages) > 1
    assert pdf.pages[0].images
    colors = [
        tuple(float(value) for value in operands)
        for operands, operator in ContentStream(
            pdf.pages[0].get_contents(), pdf
        ).operations
        if operator == b"rg" and len(operands) == 3
    ]
    canvas = (255, 253, 250)
    secondary = (214, 204, 162)
    stripe = tuple(
        (0.8 * base + 0.2 * accent) / 255 for base, accent in zip(canvas, secondary)
    )
    assert any(
        all(abs(actual - target) < 0.01 for actual, target in zip(color, stripe))
        for color in colors
    )
    text = "\n".join(page.extract_text() for page in pdf.pages)
    assert text.count(cancellable_order.user.email) == 2
    assert all(text.count(order.user.email) == 1 for order in other_orders)
    signed_amounts = [
        (-1 if sign == "-" else 1) * Decimal(value.replace(".", "").replace(",", "."))
        for sign, value in re.findall(r"([+-])\s+([\d.]+,\d{2})", text)
    ]
    expected_amounts = [
        Decimal(recorded_payment.amount) / 100,
        *(Decimal(payment.amount) / 100 for payment in payments),
        -Decimal(refund.amount) / 100,
    ]
    assert sorted(signed_amounts) == sorted(expected_amounts)
    amounts = [
        Decimal(value.replace(".", "").replace(",", "."))
        for value in re.findall(r"R\$\s*([\d.]+,\d{2})", text)
    ]
    payment_total = (
        Decimal(recorded_payment.amount + sum(p.amount for p in payments)) / 100
    )
    refund_total = Decimal(refund.amount) / 100
    assert amounts[-3:] == [payment_total, refund_total, payment_total - refund_total]

    filters = {
        "from": "2026-12-01",
        "to": "2026-12-01",
        "filter": str(cancellable_order.uuid),
    }
    listed = client.get(PREFIX + "/finance-records", headers=headers, params=filters)
    filtered = client.get(path, headers=headers, params=filters)
    assert listed.status_code == filtered.status_code == 200
    filtered_text = "\n".join(
        page.extract_text() for page in PdfReader(BytesIO(filtered.content)).pages
    )
    assert (
        filtered_text.count(cancellable_order.user.email) == listed.json()["total"] == 2
    )
    assert all(order.user.email not in filtered_text for order in other_orders)
    assert datetime.fromisoformat(filters["from"]).strftime("%d/%m/%Y") in filtered_text
    filtered_amounts = [
        Decimal(value.replace(".", "").replace(",", "."))
        for value in re.findall(r"R\$\s*([\d.]+,\d{2})", filtered_text)
    ]
    target_payment = Decimal(recorded_payment.amount) / 100
    assert filtered_amounts[-3:] == [
        target_payment,
        refund_total,
        target_payment - refund_total,
    ]


def test_finance_report_handles_empty_results_and_render_failure(
    client: TestClient, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = PREFIX + "/finance-records/download"
    empty = client.get(path, headers=headers, params={"filter": str(uuid4())})
    assert empty.status_code == 200
    assert len(PdfReader(BytesIO(empty.content)).pages) > 0
    assert (
        client.get(
            path, headers=headers, params={"from": "2026-12-04", "to": "2026-12-03"}
        ).status_code
        == 422
    )
    monkeypatch.setattr(
        finance_templates,
        "get_template",
        MagicMock(side_effect=TemplateNotFound("missing")),
    )
    assert client.get(path, headers=headers).status_code == 500


def test_finance_report_subtitle_represents_each_date_bound(
    client: TestClient, headers: dict[str, str]
) -> None:
    start = datetime(2026, 1, 2)
    end = datetime(2026, 12, 3)
    params = [
        {},
        {"from": start.date().isoformat()},
        {"to": end.date().isoformat()},
        {"from": start.date().isoformat(), "to": end.date().isoformat()},
    ]
    subtitles = []
    for query in params:
        response = client.get(
            PREFIX + "/finance-records/download", headers=headers, params=query
        )
        assert response.status_code == 200
        subtitles.append(
            PdfReader(BytesIO(response.content)).pages[0].extract_text().splitlines()[1]
        )
    assert len(set(subtitles)) == len(params)
    assert start.strftime("%d/%m/%Y") in subtitles[1]
    assert end.strftime("%d/%m/%Y") in subtitles[2]
    assert start.strftime("%d/%m/%Y") in subtitles[3]
    assert end.strftime("%d/%m/%Y") in subtitles[3]


@pytest.mark.parametrize("full_refund", [False, True])
def test_refund_records_one_reimbursement_without_modifying_order_or_payment(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    cancellable_order: CheckoutOrder,
    recorded_payment: FinanceRecord,
    monkeypatch: pytest.MonkeyPatch,
    full_refund: bool,
) -> None:
    order = cancellable_order
    cancellation_time = datetime.now(UTC)
    payment_time = cancellation_time - timedelta(days=1)
    order.cancelled_at = cancellation_time
    order.paid_at = payment_time
    original_active = not full_refund
    order.active = original_active
    order_uuid = uuid4()
    order.uuid = order_uuid
    db.commit()
    stripe_refund = MagicMock()
    monkeypatch.setattr(stripe.Refund, "create", stripe_refund)
    original_amount = recorded_payment.amount
    amount = original_amount if full_refund else original_amount // 2
    path = f"{PREFIX}/orders/{order.id}/refund"
    response = client.post(path, headers=headers, json={"amount": amount})
    assert response.status_code == 201
    refund = db.get(FinanceRecord, response.json()["id"])
    assert refund is not None
    assert refund.refund is True
    assert refund.amount == amount
    assert refund.checkout_order_id == order.id
    assert refund.id != recorded_payment.id
    assert refund.stripe_session_id is None
    assert (
        client.post(path, headers=headers, json={"amount": amount}).status_code == 409
    )
    assert client.post(path, headers=headers, json={"amount": 1}).status_code == 409
    assert db.scalar(select(func.count()).select_from(FinanceRecord)) == 2
    stripe_refund.assert_not_called()
    db.refresh(order)
    assert order.paid is True
    assert order.active is original_active
    stored_cancellation = order.cancelled_at
    stored_payment_time = order.paid_at
    assert stored_cancellation is not None
    assert stored_cancellation.replace(tzinfo=UTC) == cancellation_time
    assert stored_payment_time is not None
    assert stored_payment_time.replace(tzinfo=UTC) == payment_time
    assert order.uuid == order_uuid
    assert UUID(response.json()["checkout_order_uuid"]) == order_uuid
    db.refresh(recorded_payment)
    assert recorded_payment.refund is False
    assert recorded_payment.amount == original_amount


def test_refund_requires_cancellation_payment_and_amount_within_received_total(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    cancellable_order: CheckoutOrder,
) -> None:
    order = cancellable_order
    path = f"{PREFIX}/orders/{order.id}/refund"
    assert client.post(path, headers=headers, json={"amount": 1}).status_code == 409
    order.cancelled_at = datetime.now(UTC)
    order.paid = True
    db.commit()
    assert client.post(path, headers=headers, json={"amount": 1}).status_code == 409
    payment = FinanceRecord(
        checkout_order_id=order.id, amount=500, stripe_session_id=f"cs_{uuid4().hex}"
    )
    db.add(payment)
    db.commit()
    assert client.post(path, headers=headers, json={"amount": 501}).status_code == 422
    assert (
        client.post(
            f"{PREFIX}/orders/{order.id + 1}/refund",
            headers=headers,
            json={"amount": 1},
        ).status_code
        == 404
    )
    assert db.scalar(select(func.count()).select_from(FinanceRecord)) == 1


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"amount": 0},
        {"amount": -1},
        {"amount": True},
        {"amount": "1"},
        {"amount": 1.5},
        {"amount": 9_223_372_036_854_775_808},
        {"amount": 1, "refund": False},
    ],
)
def test_invalid_refund_input_does_not_create_financial_records(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    cancellable_order: CheckoutOrder,
    payload: dict[str, object],
) -> None:
    response = client.post(
        f"{PREFIX}/orders/{cancellable_order.id}/refund", headers=headers, json=payload
    )
    assert response.status_code == 422
    assert db.scalar(select(FinanceRecord)) is None


def test_refund_commit_failure_rolls_back_and_allows_retry(
    client: TestClient,
    db: Session,
    headers: dict[str, str],
    cancellable_order: CheckoutOrder,
    recorded_payment: FinanceRecord,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cancellable_order.cancelled_at = datetime.now(UTC)
    db.commit()
    amount = recorded_payment.amount // 2
    path = f"{PREFIX}/orders/{cancellable_order.id}/refund"
    with monkeypatch.context() as patch:
        patch.setattr(db, "commit", MagicMock(side_effect=SQLAlchemyError()))
        assert (
            client.post(path, headers=headers, json={"amount": amount}).status_code
            == 500
        )
    assert db.scalar(select(func.count()).select_from(FinanceRecord)) == 1
    assert (
        client.post(path, headers=headers, json={"amount": amount}).status_code == 201
    )
    assert db.scalar(select(func.count()).select_from(FinanceRecord)) == 2


def test_concurrent_refunds_allow_only_one_financial_record(tmp_path: Path) -> None:
    engine = create_engine(URL.create("sqlite", database=str(tmp_path / "refunds.db")))
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as session:
            order = CheckoutOrder(
                user=User(
                    name="Customer", email="customer@example.com", password="hash"
                ),
                cake_size=CakeSize(name="Size", stripe_id=f"prod_{uuid4().hex}"),
                cake_flavor=CakeFlavor(name="Flavor"),
                paid=True,
                cancelled_at=datetime.now(UTC),
            )
            session.add(order)
            session.flush()
            order_id = order.id
            session.add(
                FinanceRecord(
                    checkout_order_id=order_id,
                    amount=500,
                    stripe_session_id=f"cs_{uuid4().hex}",
                )
            )
            session.commit()
        barrier = Barrier(2)

        def refund() -> int:
            with Session(engine) as session:
                barrier.wait(timeout=5)
                try:
                    record_refund(session, order_id, 100)
                except HTTPException as exc:
                    return exc.status_code
                return 201

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(refund) for _ in range(2)]
            statuses = [future.result(timeout=10) for future in futures]
        assert sorted(statuses) == [201, 409]
        with Session(engine) as session:
            assert session.scalar(select(func.count()).select_from(FinanceRecord)) == 2
            session.add(
                FinanceRecord(checkout_order_id=order_id, amount=1, refund=True)
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()
    finally:
        engine.dispose()
