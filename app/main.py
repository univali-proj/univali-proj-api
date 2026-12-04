import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import stripe
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from fastapi.middleware.cors import CORSMiddleware
from starlette.concurrency import run_in_threadpool

from app.core.config import Settings, get_settings, load_environment
from app.core.database import SessionLocal
from app.core.initial_admin import ensure_initial_admin
from app.router import register_routers

logger = logging.getLogger(__name__)


def configure_logging(settings: Settings) -> None:
    logging.basicConfig(
        level=settings.LOG_LEVEL.upper(),
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )


def initialize_admin(settings: Settings) -> None:
    with SessionLocal() as session:
        ensure_initial_admin(session, settings)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    settings: Settings = app.state.settings
    logger.info(
        'event="application_start" app_name=%r environment=%r message="starting application"',
        settings.APP_NAME,
        settings.APP_ENV.value,
    )
    await run_in_threadpool(initialize_admin, settings)
    yield
    logger.info(
        'event="application_shutdown" app_name=%r message="shutting down application"',
        settings.APP_NAME,
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings(load_environment())
    configure_logging(settings)
    stripe.api_key = settings.STRIPE_SECRET_KEY

    app = FastAPI(
        title=settings.APP_NAME,
        version=settings.APP_VERSION,
        debug=bool(settings.DEBUG),
        lifespan=lifespan,
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None if settings.is_production else "/redoc",
        openapi_url=None if settings.is_production else f"{settings.API_V1_PREFIX}/openapi.json",
    )
    app.state.settings = settings

    if settings.CORS_ORIGINS:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.CORS_ORIGINS,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    register_routers(app, prefix=settings.API_V1_PREFIX)

    # Endpoint simples para validar a comunicação com o frontend.
    @app.get("/test", response_class=PlainTextResponse, tags=["Health"])
    async def test_endpoint() -> str:
        return "hello world"

    return app


app = create_app()
