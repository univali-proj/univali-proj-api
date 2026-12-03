import os
from collections.abc import Generator
from datetime import UTC, datetime
from uuid import uuid4

os.environ.setdefault("APP_ENV", "testing")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("SECRET_KEY", "test-secret-key-with-at-least-32-bytes")

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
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
    Price,
)
from app.models.user import User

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
def client(db: Session, settings: Settings) -> Generator[TestClient]:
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
