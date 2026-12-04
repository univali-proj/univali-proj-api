import logging.config
import os
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path

os.environ.setdefault("APP_ENV", "testing")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("SECRET_KEY", "test-secret-key-with-at-least-32-bytes")

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, event, func, inspect, select, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import Base
from app.models.finance_record import FinanceRecord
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
from app.models.user import User


@pytest.fixture()
def db() -> Generator[Session]:
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(dbapi_connection, _connection_record) -> None:
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def test_order_relationships_and_session_attempts(db: Session) -> None:
    user = User(name="Customer", email="customer@example.com", password="hash")
    size = CakeSize(name="Size", stripe_id="prod_size")
    flavor = CakeFlavor(name="Flavor")
    decoration = CakeDecoration(name="Decoration", stripe_id="prod_decoration")
    accompaniment = Accompaniment(name="Accompaniment", stripe_id="prod_accompaniment")
    size.price = Price(amount=12000, stripe_id="price_size")
    decoration.price = Price(amount=500, stripe_id="price_decoration")
    accompaniment.price = Price(amount=200, stripe_id="price_accompaniment")
    first = CheckoutOrder(
        user=user,
        cake_size=size,
        cake_flavor=flavor,
        cake_decoration=decoration,
        accompaniment=accompaniment,
        accompaniment_quantity=2,
    )
    second = CheckoutOrder(user=user, cake_size=size, cake_flavor=flavor)
    first.session_attempts = [
        CheckoutSessionAttempt(stripe_id="session_1"),
        CheckoutSessionAttempt(stripe_id="session_2"),
    ]
    first.stripe_id = first.session_attempts[-1].stripe_id
    db.add_all([first, second])
    db.commit()
    db.expire_all()

    assert len(user.checkout_orders) == 2
    assert len(size.orders) == 2
    assert len(flavor.orders) == 2
    assert first.cake_decoration is decoration
    assert first.accompaniment is accompaniment
    assert second.cake_decoration is None
    assert second.accompaniment is None
    assert second.accompaniment_quantity is None
    assert first.active is True
    assert first.paid is False
    assert len(first.session_attempts) == 2
    assert all(attempt.order is first for attempt in first.session_attempts)
    assert first.stripe_id == first.session_attempts[-1].stripe_id
    assert size.price is not None
    assert size.price.cake_size is size
    assert decoration.price is not None
    assert decoration.price.cake_decoration is decoration
    assert accompaniment.price is not None
    assert accompaniment.price.accompaniment is accompaniment
    assert size.price.amount == 12000


@pytest.mark.parametrize(
    ("owner", "amount", "currency"),
    [
        ("none", 100, "brl"),
        ("multiple", 100, "brl"),
        ("size", -1, "brl"),
        ("size", 100, "usd"),
    ],
)
def test_invalid_prices_are_rejected(
    db: Session, owner: str, amount: int, currency: str
) -> None:
    size = CakeSize(name="Size", stripe_id="prod_size")
    decoration = CakeDecoration(name="Decoration", stripe_id="prod_decoration")
    db.add_all([size, decoration])
    db.flush()
    price = Price(amount=amount, currency=currency, stripe_id="price_invalid")
    if owner in ("size", "multiple"):
        price.cake_size = size
    if owner == "multiple":
        price.cake_decoration = decoration
    db.add(price)
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


def test_prices_are_unique_per_catalog_item(db: Session) -> None:
    size = CakeSize(name="Size", stripe_id="prod_size")
    db.add(size)
    db.flush()
    db.add_all(
        [
            Price(cake_size_id=size.id, amount=100, stripe_id="price_1"),
            Price(cake_size_id=size.id, amount=200, stripe_id="price_2"),
        ]
    )
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


def test_order_requires_existing_user(db: Session) -> None:
    db.add(
        CheckoutOrder(
            user_id=999,
            cake_size=CakeSize(name="Size", stripe_id="prod_size"),
            cake_flavor=CakeFlavor(name="Flavor"),
        )
    )
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


@pytest.mark.parametrize(
    ("delivery", "address"),
    [(False, None), (False, "Rua de teste, 123"), (True, "Rua de teste, 123")],
)
def test_order_delivery_and_pickup_can_be_persisted(
    db: Session, delivery: bool, address: str | None
) -> None:
    order = CheckoutOrder(
        user=User(name="Customer", email="customer@example.com", password="hash"),
        cake_size=CakeSize(name="Size", stripe_id="prod_size"),
        cake_flavor=CakeFlavor(name="Flavor"),
        delivery=delivery,
        address=address,
    )
    db.add(order)
    db.commit()
    db.expire(order)
    assert order.delivery is delivery
    assert order.address == address


def test_order_delivery_requires_address(db: Session) -> None:
    order = CheckoutOrder(
        user=User(name="Customer", email="customer@example.com", password="hash"),
        cake_size=CakeSize(name="Size", stripe_id="prod_size"),
        cake_flavor=CakeFlavor(name="Flavor"),
        delivery=True,
        address=None,
    )
    db.add(order)
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


def test_session_attempt_ids_are_unique(db: Session) -> None:
    order = CheckoutOrder(
        user=User(name="Customer", email="customer@example.com", password="hash"),
        cake_size=CakeSize(name="Size", stripe_id="prod_size"),
        cake_flavor=CakeFlavor(name="Flavor"),
        session_attempts=[
            CheckoutSessionAttempt(stripe_id="session_duplicate"),
            CheckoutSessionAttempt(stripe_id="session_duplicate"),
        ],
    )
    db.add(order)
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


@pytest.mark.parametrize(
    ("has_accompaniment", "quantity"),
    [(False, 1), (True, None), (True, 0), (True, -1)],
)
def test_invalid_accompaniment_quantity_is_rejected(
    db: Session, has_accompaniment: bool, quantity: int | None
) -> None:
    order = CheckoutOrder(
        user=User(name="Customer", email="customer@example.com", password="hash"),
        cake_size=CakeSize(name="Size", stripe_id="prod_size"),
        cake_flavor=CakeFlavor(name="Flavor"),
        accompaniment_quantity=quantity,
    )
    if has_accompaniment:
        order.accompaniment = Accompaniment(
            name="Accompaniment", stripe_id="prod_accompaniment"
        )
    db.add(order)
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


def test_migration_matches_models_and_preserves_users_on_downgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database_url = str(URL.create("sqlite", database=str(tmp_path / "schema.db")))
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("SECRET_KEY", "test-secret-key-with-at-least-32-bytes")
    monkeypatch.setenv("ADMIN_EMAIL", "admin@example.com")
    monkeypatch.setenv("ADMIN_PASSWORD", "a-test-password")
    monkeypatch.setattr(logging.config, "fileConfig", lambda *_args, **_kwargs: None)
    get_settings.cache_clear()
    engine: Engine = create_engine(database_url)
    config = Config("alembic.ini")
    try:
        command.upgrade(config, "c56e83bde314")
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO users (id, name, email, password, active, role) "
                    "VALUES (0, 'Admin', 'admin@example.com', 'hash', true, 'admin')"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO cake_sizes (id, name, stripe_id) "
                    "VALUES (1, 'Size', 'prod_size')"
                )
            )
            connection.execute(
                text("INSERT INTO cake_flavors (id, name) VALUES (1, 'Flavor')")
            )
            connection.execute(
                text(
                    "INSERT INTO checkout_orders "
                    "(id, user_id, cake_size_id, cake_flavor_id, paid) "
                    "VALUES (1, 0, 1, 1, 0), (2, 0, 1, 1, 1), (3, 0, 1, 1, 1)"
                )
            )
        command.upgrade(config, "head")
        with Session(engine) as session:
            assert session.scalar(select(func.count()).select_from(FinanceRecord)) == 0
            existing_order = session.get(CheckoutOrder, 1)
            assert existing_order is not None
            assert existing_order.delivery is False
            assert existing_order.address is None
            assert existing_order.paid_at is None
            assert existing_order.cancelled_at is None
            assert existing_order.uuid is None
            paid_orders = [session.get(CheckoutOrder, order_id) for order_id in (2, 3)]
            backfilled_uuids = set()
            for paid_order in paid_orders:
                assert paid_order is not None
                assert paid_order.paid is True
                order_uuid = paid_order.uuid
                assert order_uuid is not None
                assert order_uuid.version == 4
                backfilled_uuids.add(order_uuid)
                assert paid_order.paid_at is None
                assert paid_order.cancelled_at is None
            assert len(backfilled_uuids) == 2
            existing_order.paid = True
            existing_order.paid_at = datetime.now(UTC)
            existing_order.cancelled_at = datetime.now(UTC)
            session.commit()
        command.downgrade(config, "e780a5df0536")
        timestamp_columns = {
            column["name"] for column in inspect(engine).get_columns("checkout_orders")
        }
        assert "paid_at" not in timestamp_columns
        assert "cancelled_at" not in timestamp_columns
        assert "uuid" not in timestamp_columns
        with engine.connect() as connection:
            assert connection.execute(
                text("SELECT paid FROM checkout_orders WHERE id = 1")
            ).scalar_one()
        command.upgrade(config, "head")
        with Session(engine) as session:
            migrated_order = session.get(CheckoutOrder, 1)
            assert migrated_order is not None
            assert migrated_order.paid is True
            assert migrated_order.paid_at is None
            assert migrated_order.cancelled_at is None
            assert migrated_order.uuid is not None
        command.downgrade(config, "c56e83bde314")
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT COUNT(*) FROM checkout_orders WHERE id = 1")
                ).scalar_one()
                == 1
            )
        columns = {
            column["name"] for column in inspect(engine).get_columns("checkout_orders")
        }
        assert "delivery" not in columns
        assert "address" not in columns
        command.upgrade(config, "head")
        with engine.connect() as connection:
            differences = compare_metadata(
                MigrationContext.configure(connection), Base.metadata
            )
            assert not differences
        with Session(engine) as session:
            assert session.get(User, 0) is not None
            session.add(
                CheckoutSessionReservation(
                    order_id=1,
                    idempotency_key="pending",
                    parameters={},
                    created_at=datetime.now(UTC),
                )
            )
            session.commit()
        with pytest.raises(RuntimeError):
            command.downgrade(config, "1ab3d80c3869")
        with Session(engine) as session:
            reservation = session.get(CheckoutSessionReservation, 1)
            assert reservation is not None
            session.delete(reservation)
            session.commit()
        command.downgrade(config, "b45d72acd203")
        remaining_tables = set(inspect(engine).get_table_names())
        assert User.__tablename__ in remaining_tables
        assert CheckoutOrder.__tablename__ not in remaining_tables
        assert Price.__tablename__ not in remaining_tables
        with Session(engine) as session:
            assert session.get(User, 0) is not None
    finally:
        engine.dispose()
        get_settings.cache_clear()
