import os
from collections.abc import Generator
from datetime import timedelta
from typing import Annotated
from unittest.mock import MagicMock
from uuid import uuid4

# Garante valores mínimos antes de importar `app.core.database` em ambiente sem `.env`.
os.environ.setdefault("APP_ENV", "testing")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("SECRET_KEY", "test-secret-key-with-at-least-32-bytes")

import jwt
import pytest
import stripe
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Environment, Settings
from app.core.database import Base, get_db
from app.core.security import (
    AdminUser,
    CurrentUser,
    create_access_token,
    get_current_user,
    hash_password,
)
from app.main import create_app
from app.models.user import User, UserRole

TEST_SECRET_KEY = "test-secret-key-with-at-least-32-bytes"
REAL_STRIPE_CUSTOMER_CREATE = stripe.Customer.create


@pytest.fixture()
def test_settings() -> Settings:
    return Settings(
        APP_ENV=Environment.TESTING,
        DATABASE_URL="sqlite:///:memory:",
        SECRET_KEY=TEST_SECRET_KEY,
        JWT_ALGORITHM="HS256",
        ACCESS_TOKEN_EXPIRE_MINUTES=30,
        CORS_ORIGINS=["http://localhost:4200"],
    )


@pytest.fixture()
def db_session() -> Generator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture()
def stripe_customer_create(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    create = MagicMock(side_effect=lambda **_: stripe.Customer(f"cus_{uuid4().hex}"))
    monkeypatch.setattr(stripe.Customer, "create", create)
    return create


@pytest.fixture()
def client(
    test_settings: Settings,
    db_session: Session,
    stripe_customer_create: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[TestClient]:
    monkeypatch.setattr("app.main.initialize_admin", lambda _settings: None)
    app = create_app(test_settings)

    def override_get_db() -> Generator[Session]:
        yield db_session

    app.dependency_overrides[get_db] = override_get_db

    @app.get("/api/v1/protected-demo")
    def protected_demo(current_user: CurrentUser) -> dict[str, int | str]:
        return {"user_id": current_user.id, "email": current_user.email}

    @app.get("/api/v1/protected-depends-demo")
    def protected_depends_demo(
        user: Annotated[User, Depends(get_current_user)],
    ) -> dict[str, str]:
        return {"email": user.email}

    @app.get("/api/v1/admin-demo")
    def admin_demo(admin_user: AdminUser) -> dict[str, str]:
        return {"admin_email": admin_user.email}

    with TestClient(app) as test_client:
        yield test_client


def _register_and_login(
    client: TestClient,
    *,
    name: str = "Davi",
    email: str = "davi@example.com",
    password: str = "segredo123",
) -> dict[str, object]:
    register_res = client.post(
        "/api/v1/auth/register",
        json={"name": name, "email": email, "password": password},
    )
    assert register_res.status_code == 201

    login_res = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login_res.status_code == 200
    return login_res.json()


def test_public_endpoints_do_not_require_authentication(client: TestClient) -> None:
    health_res = client.get("/test")
    assert health_res.status_code == 200
    assert health_res.text == "hello world"

    register_res = client.post(
        "/api/v1/auth/register",
        json={"name": "Maria", "email": "Maria@Example.COM", "password": "segredo123"},
    )
    assert register_res.status_code == 201
    body = register_res.json()
    assert body["name"] == "Maria"
    assert body["email"] == "maria@example.com"
    assert body["role"] == "user"
    assert body["active"] is True
    assert "password" not in body


def test_registration_creates_and_associates_stripe_customer(
    client: TestClient,
    db_session: Session,
    stripe_customer_create: MagicMock,
) -> None:
    name = "Maria"
    email = "maria@example.com"
    customer = stripe.Customer(f"cus_{uuid4().hex}")
    stripe_customer_create.side_effect = None
    stripe_customer_create.return_value = customer
    response = client.post(
        "/api/v1/auth/register",
        json={"name": name, "email": email.upper(), "password": "segredo123"},
    )

    assert response.status_code == 201
    user = db_session.scalar(select(User).where(User.email == email))
    assert user is not None
    assert stripe_customer_create.call_count == 1
    assert stripe_customer_create.call_args.kwargs == {"name": name, "email": email}
    assert user.stripe_id == customer.id

    duplicate = client.post(
        "/api/v1/auth/register",
        json={"name": name, "email": email, "password": "segredo123"},
    )
    assert duplicate.status_code == 409
    assert stripe_customer_create.call_count == 1


@pytest.mark.parametrize("invalid_customer", [False, True])
def test_registration_rolls_back_if_stripe_fails(
    client: TestClient,
    db_session: Session,
    stripe_customer_create: MagicMock,
    invalid_customer: bool,
) -> None:
    email = "maria@example.com"
    if invalid_customer:
        stripe_customer_create.side_effect = None
        stripe_customer_create.return_value = stripe.Customer()
    else:
        stripe_customer_create.side_effect = stripe.APIConnectionError("Falha na conexão")

    response = client.post(
        "/api/v1/auth/register",
        json={"name": "Maria", "email": email, "password": "segredo123"},
    )

    assert response.status_code == 502
    assert db_session.scalar(select(User).where(User.email == email)) is None


def test_registration_without_stripe_key_does_not_create_user(
    client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    email = "maria@example.com"
    monkeypatch.setattr(stripe, "api_key", None)
    monkeypatch.setattr(stripe.Customer, "create", REAL_STRIPE_CUSTOMER_CREATE)

    response = client.post(
        "/api/v1/auth/register",
        json={"name": "Maria", "email": email, "password": "segredo123"},
    )

    assert response.status_code == 502
    assert db_session.scalar(select(User).where(User.email == email)) is None


def test_registration_rolls_back_if_database_commit_fails(
    client: TestClient,
    db_session: Session,
    stripe_customer_create: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    email = "maria@example.com"
    customer = stripe.Customer(f"cus_{uuid4().hex}\n")
    stripe_customer_create.side_effect = None
    stripe_customer_create.return_value = customer
    monkeypatch.setattr(db_session, "commit", MagicMock(side_effect=SQLAlchemyError()))

    with pytest.raises(SQLAlchemyError):
        client.post(
            "/api/v1/auth/register",
            json={"name": "Maria", "email": email, "password": "segredo123"},
        )

    assert db_session.scalar(select(User).where(User.email == email)) is None
    assert repr(customer.id) in caplog.text


def test_register_hashes_password_and_rejects_duplicate_or_extra_fields(
    client: TestClient,
    db_session: Session,
) -> None:
    res = client.post(
        "/api/v1/auth/register",
        json={"name": "Ana", "email": "ana@example.com", "password": "segredo123"},
    )
    assert res.status_code == 201

    user = db_session.scalar(select(User).where(User.email == "ana@example.com"))
    assert user is not None
    assert user.password != "segredo123"
    assert user.password.startswith("$argon2")

    duplicate_res = client.post(
        "/api/v1/auth/register",
        json={"name": "Ana 2", "email": "ANA@example.com", "password": "outra123"},
    )
    assert duplicate_res.status_code == 409

    role_escalation_res = client.post(
        "/api/v1/auth/register",
        json={
            "name": "Hacker",
            "email": "hacker@example.com",
            "password": "segredo123",
            "role": "admin",
        },
    )
    assert role_escalation_res.status_code == 422

    short_password_res = client.post(
        "/api/v1/auth/register",
        json={"name": "Curta", "email": "curta@example.com", "password": "123"},
    )
    assert short_password_res.status_code == 422


def test_login_issues_valid_jwt_and_rejects_invalid_credentials(
    client: TestClient,
    test_settings: Settings,
) -> None:
    payload = _register_and_login(client)
    token = payload["access_token"]
    assert isinstance(token, str)
    assert payload["token_type"] == "bearer"

    decoded = jwt.decode(
        token,
        test_settings.SECRET_KEY,
        algorithms=[test_settings.JWT_ALGORITHM],
    )
    assert decoded["sub"] == str(payload["user"]["id"])  # type: ignore[index]
    assert decoded["type"] == "access"
    assert decoded["role"] == "user"
    assert "exp" in decoded

    wrong_password = client.post(
        "/api/v1/auth/login",
        json={"email": "davi@example.com", "password": "errada"},
    )
    assert wrong_password.status_code == 401
    assert wrong_password.headers.get("www-authenticate") == "Bearer"

    unknown_email = client.post(
        "/api/v1/auth/login",
        json={"email": "naoexiste@example.com", "password": "errada"},
    )
    assert unknown_email.status_code == 401


def test_protected_endpoints_require_bearer_token_and_validate_it(
    client: TestClient,
    test_settings: Settings,
    db_session: Session,
) -> None:
    assert client.get("/api/v1/auth/me").status_code == 401
    assert client.get("/api/v1/protected-demo").status_code == 401
    assert client.get("/api/v1/protected-depends-demo").status_code == 401

    invalid_scheme = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": "Basic dXNlcjpwYXNz"},
    )
    assert invalid_scheme.status_code == 401

    malformed = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": "Bearer token-invalido"},
    )
    assert malformed.status_code == 401

    empty_bearer = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": "Bearer    "},
    )
    assert empty_bearer.status_code == 401

    wrong_type_token = jwt.encode(
        {
            "sub": "1",
            "type": "refresh",
            "exp": 9999999999,
        },
        test_settings.SECRET_KEY,
        algorithm=test_settings.JWT_ALGORITHM,
    )
    assert (
        client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {wrong_type_token}"},
        ).status_code
        == 401
    )

    payload = _register_and_login(client)
    token = payload["access_token"]
    assert isinstance(token, str)

    me_res = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert me_res.status_code == 200
    me_body = me_res.json()
    assert me_body == {
        "id": payload["user"]["id"],  # type: ignore[index]
        "name": "Davi",
        "email": "davi@example.com",
        "active": True,
        "role": "user",
    }

    demo_res = client.get(
        "/api/v1/protected-demo",
        headers={"Authorization": f"bearer {token}"},
    )
    assert demo_res.status_code == 200
    assert demo_res.json()["email"] == "davi@example.com"

    depends_res = client.get(
        "/api/v1/protected-depends-demo",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert depends_res.status_code == 200
    assert depends_res.json()["email"] == "davi@example.com"

    expired_token = create_access_token(
        subject=payload["user"]["id"],  # type: ignore[index]
        settings=test_settings,
        expires_delta=timedelta(seconds=-5),
    )
    expired_res = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {expired_token}"},
    )
    assert expired_res.status_code == 401
    assert expired_res.json()["detail"] == "Token expirado."

    user = db_session.scalar(select(User).where(User.email == "davi@example.com"))
    assert user is not None
    user.active = False
    db_session.commit()

    inactive_me = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert inactive_me.status_code == 403

    inactive_login = client.post(
        "/api/v1/auth/login",
        json={"email": "davi@example.com", "password": "segredo123"},
    )
    assert inactive_login.status_code == 403

    db_session.delete(user)
    db_session.commit()

    deleted_user_me = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert deleted_user_me.status_code == 401


def test_require_admin_dependency_checks_role(
    client: TestClient,
    db_session: Session,
) -> None:
    user_payload = _register_and_login(client, email="comum@example.com")
    user_token = user_payload["access_token"]
    assert client.get(
        "/api/v1/admin-demo",
        headers={"Authorization": f"Bearer {user_token}"},
    ).status_code == 403

    admin = User(
        name="Admin",
        email="admin@example.com",
        password=hash_password("admin123"),
        active=True,
        role=UserRole.ADMIN,
    )
    db_session.add(admin)
    db_session.commit()

    admin_login = client.post(
        "/api/v1/auth/login",
        json={"email": "admin@example.com", "password": "admin123"},
    )
    assert admin_login.status_code == 200
    admin_token = admin_login.json()["access_token"]

    admin_res = client.get(
        "/api/v1/admin-demo",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert admin_res.status_code == 200
    assert admin_res.json()["admin_email"] == "admin@example.com"


def test_openapi_marks_only_protected_routes_with_bearer_auth(client: TestClient) -> None:
    schema = client.get("/api/v1/openapi.json").json()
    assert "HTTPBearer" in schema["components"]["securitySchemes"]

    paths = schema["paths"]
    assert "security" not in paths["/api/v1/auth/register"]["post"]
    assert "security" not in paths["/api/v1/auth/login"]["post"]
    assert "security" not in paths["/test"]["get"]
    assert paths["/api/v1/auth/me"]["get"]["security"] == [{"HTTPBearer": []}]


def test_cors_allows_frontend_origin_and_authorization_header(client: TestClient) -> None:
    preflight = client.options(
        "/api/v1/auth/me",
        headers={
            "Origin": "http://localhost:4200",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Authorization, Content-Type",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers.get("access-control-allow-origin") == "http://localhost:4200"
