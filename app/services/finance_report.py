import base64
import logging
from collections.abc import Sequence
from datetime import UTC, date, datetime
from io import BytesIO
from pathlib import Path

from fastapi import HTTPException, status
from jinja2 import (
    Environment,
    FileSystemLoader,
    StrictUndefined,
    TemplateError,
    select_autoescape,
)
from reportlab.platypus import LayoutError
from xhtml2pdf import pisa
from xhtml2pdf.config.resources import ResourceAccessPolicy
from xhtml2pdf.context import pisaContext

from app.models.finance_record import FinanceRecord

logger = logging.getLogger(__name__)
APP_DIR = Path(__file__).resolve().parent.parent
templates = Environment(
    loader=FileSystemLoader(APP_DIR / "templates"),
    autoescape=select_autoescape(("html",)),
    undefined=StrictUndefined,
)


def _brl(amount: int) -> str:
    sign = "-" if amount < 0 else ""
    reais, cents = divmod(abs(amount), 100)
    return f"{sign}R$ {reais:,}".replace(",", ".") + f",{cents:02d}"


def _amount(amount: int) -> str:
    reais, cents = divmod(amount, 100)
    return f"{reais:,}".replace(",", ".") + f",{cents:02d}"


def _payment_date(value: datetime | None) -> str:
    if value is None:
        return "Não informado"
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).strftime("%d/%m/%Y %H:%M UTC")


def render_finance_report(
    records: Sequence[FinanceRecord], date_from: date | None, date_to: date | None
) -> bytes:
    payments = sum(record.amount for record in records if not record.refund)
    refunds = sum(record.amount for record in records if record.refund)
    if date_from is None and date_to is None:
        period = "Todo o período"
    else:
        start = date_from.strftime("%d/%m/%Y") if date_from else "Início"
        end = date_to.strftime("%d/%m/%Y") if date_to else "Presente"
        period = f"{start} — {end}"
    try:
        logo = base64.b64encode((APP_DIR / "static" / "logo.png").read_bytes()).decode(
            "ascii"
        )
        html = templates.get_template("finance_report.html").render(
            logo=logo,
            records=records,
            brl=_brl,
            amount=_amount,
            payment_date=_payment_date,
            period=period,
            payments=payments,
            refunds=refunds,
            net=payments - refunds,
        )
        output = BytesIO()
        result = pisa.CreatePDF(
            html,
            dest=output,
            encoding="utf-8",
            resource_policy=ResourceAccessPolicy(allow_remote=False, base_dir=None),
        )
        if not isinstance(result, pisaContext) or result.err:
            logger.error(
                'event="finance_report_render_failed" message="PDF renderer reported errors"'
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Não foi possível gerar o relatório financeiro.",
            )
        return output.getvalue()
    except (OSError, TemplateError, LayoutError, ValueError) as exc:
        logger.error(
            'event="finance_report_render_failed" error_type=%r message="PDF generation failed"',
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Não foi possível gerar o relatório financeiro.",
        ) from exc
