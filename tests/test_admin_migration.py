import logging.config
import os
from collections.abc import Generator
from pathlib import Path

os.environ.setdefault("APP_ENV", "testing")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("SECRET_KEY", "test-secret-key-with-at-least-32-bytes")

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Environment, Settings, get_settings
from app.core.database import get_db
from app.core.security import AdminUser, verify_password
from app.main import create_app
from app.models.user import User, UserRole


@pytest.fixture()
def migration_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[str]:
    database_url = str(URL.create("sqlite", database=str(tmp_path / "migration.db")))
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("SECRET_KEY", "test-secret-key-with-at-least-32-bytes")
    monkeypatch.setenv("ADMIN_EMAIL", "admin@example.com")
    monkeypatch.setenv("ADMIN_PASSWORD", "a-test-password")
    monkeypatch.setattr(logging.config, "fileConfig", lambda *_args, **_kwargs: None)
    get_settings.cache_clear()
    yield database_url
    get_settings.cache_clear()


def test_admin_migration_creates_login_enabled_admin(migration_env: str) -> None:
    config = Config("alembic.ini")
    command.upgrade(config, "head")
    command.upgrade(config, "head")
    engine = create_engine(migration_env)
    try:
        with Session(engine) as session:
            admin = session.get(User, 0)
            assert admin is not None
            assert admin.role == UserRole.ADMIN
            assert admin.active
            assert admin.stripe_id is None
            assert admin.email == os.environ["ADMIN_EMAIL"]
            assert admin.password != os.environ["ADMIN_PASSWORD"]
            assert verify_password(os.environ["ADMIN_PASSWORD"], admin.password)

            settings = Settings(
                APP_ENV=Environment.TESTING,
                DATABASE_URL=migration_env,
                SECRET_KEY=os.environ["SECRET_KEY"],
            )
            app = create_app(settings)
            app.dependency_overrides[get_db] = lambda: session

            @app.get("/admin-test")
            def admin_endpoint(user: AdminUser) -> int:
                return user.id

            with TestClient(app) as client:
                response = client.post(
                    "/api/v1/auth/login",
                    json={
                        "email": os.environ["ADMIN_EMAIL"],
                        "password": os.environ["ADMIN_PASSWORD"],
                    },
                )
                assert response.status_code == 200
                assert response.json()["user"]["id"] == 0
                token = response.json()["access_token"]
                profile = client.get(
                    "/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
                )
                assert profile.status_code == 200
                assert profile.json()["id"] == 0
                protected = client.get(
                    "/admin-test", headers={"Authorization": f"Bearer {token}"}
                )
                assert protected.status_code == 200
                assert protected.json() == 0
    finally:
        engine.dispose()


def test_admin_migration_does_not_replace_existing_user(migration_env: str) -> None:
    config = Config("alembic.ini")
    command.upgrade(config, "a34c61fbc192")
    engine = create_engine(migration_env)
    existing_email = "existing@example.com"
    try:
        with Session(engine) as session:
            existing = User(
                id=0,
                name="Existing",
                email=existing_email,
                password="existing-hash",
                role=UserRole.USER,
                active=True,
            )
            session.add(existing)
            session.commit()

        with pytest.raises(IntegrityError):
            command.upgrade(config, "head")

        with Session(engine) as session:
            user = session.get(User, 0)
            assert user is not None
            assert user.email == existing_email
            assert user.role == UserRole.USER
    finally:
        engine.dispose()


@pytest.mark.parametrize("variable", ["ADMIN_EMAIL", "ADMIN_PASSWORD"])
def test_admin_migration_requires_credentials(
    migration_env: str, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    monkeypatch.delenv(variable)
    get_settings.cache_clear()
    with pytest.raises(RuntimeError):
        command.upgrade(Config("alembic.ini"), "head")

    engine = create_engine(migration_env)
    try:
        with Session(engine) as session:
            assert session.scalar(select(User).where(User.id == 0)) is None
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("ADMIN_EMAIL", "not-an-email"),
        ("ADMIN_PASSWORD", "short"),
        ("ADMIN_PASSWORD", "x" * 129),
    ],
)
def test_admin_migration_rejects_invalid_credentials(
    migration_env: str, monkeypatch: pytest.MonkeyPatch, variable: str, value: str
) -> None:
    monkeypatch.setenv(variable, value)
    get_settings.cache_clear()
    with pytest.raises(RuntimeError):
        command.upgrade(Config("alembic.ini"), "head")

    engine = create_engine(migration_env)
    try:
        with Session(engine) as session:
            assert session.scalar(select(User).where(User.id == 0)) is None
    finally:
        engine.dispose()
