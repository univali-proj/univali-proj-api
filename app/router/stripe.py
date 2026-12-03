import json
import logging
from typing import Annotated

import stripe
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.database import get_db
from app.core.security import get_app_settings
from app.schemas.stripe_event import WebhookEvent
from app.services.stripe_webhook import process_event

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/stripe", tags=["Stripe"])


@router.post(
    "/event",
    status_code=status.HTTP_200_OK,
    summary="Recebe eventos da Stripe",
    description="Valida a assinatura e processa eventos de pagamento de forma idempotente.",
    response_class=Response,
)
async def stripe_webhook(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    stripe_signature: Annotated[str | None, Header(alias="Stripe-Signature")] = None,
) -> Response:
    secret = settings.STRIPE_WEBHOOK_SECRET
    if secret is None or not secret.get_secret_value():
        logger.error(
            'event="stripe_webhook_unconfigured" message="webhook signing secret is missing"'
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="O webhook de pagamento não está configurado.",
        )

    payload = await request.body()
    try:
        if not isinstance(json.loads(payload), dict):
            raise TypeError("O payload deve ser um objeto JSON.")
        stripe_event = stripe.Webhook.construct_event(
            payload=payload,
            sig_header=stripe_signature,
            secret=secret.get_secret_value(),
        )
        event = WebhookEvent.model_validate(stripe_event.to_dict())
    except stripe.SignatureVerificationError as exc:
        logger.warning(
            'event="stripe_webhook_signature_invalid" message="webhook signature rejected"'
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Assinatura do webhook inválida.",
        ) from exc
    except (ValueError, TypeError) as exc:
        logger.warning(
            'event="stripe_webhook_payload_invalid" message="webhook payload rejected"'
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Payload do webhook inválido.",
        ) from exc

    await run_in_threadpool(process_event, event, db)
    return Response(status_code=status.HTTP_200_OK)
