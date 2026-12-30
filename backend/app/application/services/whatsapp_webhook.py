"""Lo que Meta nos avisa (FASE-7C-CONTRATO §5): entregas, bajas, plantillas y desconexión.

Sin sesión: el negocio sale del `waba_id` y todo se hace con su `app.tenant_id`. El historial,
los contactos y los ecos de coexistencia se ignoran y **no se guardan**.
"""

import re
import uuid
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.services.consent_service import ConsentService
from app.application.services.whatsapp_service import PROBLEM_PAYMENT, PROBLEM_RECONNECT
from app.domain.enums import ConsentSource, NotificationStatus
from app.domain.phone import normalize_phone_ar
from app.domain.whatsapp_templates import TEMPLATES
from app.observability.logger import get_logger
from app.persistence.db.rls import WHATSAPP_TENANT_FUNCTION
from app.persistence.db.session import SessionFactory
from app.persistence.db.tenant_context import set_tenant_context
from app.persistence.models import Customer
from app.persistence.models.whatsapp import Notification, WhatsappAccount

logger = get_logger(__name__)

_OPT_OUT_WORD = "baja"
_PAYMENT_CODE = 131042
_DISCONNECTED_EVENTS = frozenset({"PARTNER_REMOVED", "ACCOUNT_DELETED", "ACCOUNT_OFFBOARDED"})
_DELIVERED = frozenset({"delivered", "read"})
#: Desde dónde puede avanzar un aviso: uno entregado no retrocede.
_OPEN = (NotificationStatus.ENVIADO, NotificationStatus.INCIERTO)


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _is_opt_out(body: str) -> bool:
    return body.strip(" \t\r\n.,;:!¡?¿\"'").casefold() == _OPT_OUT_WORD


def _e164(sender: str) -> str | None:
    """Meta manda los móviles argentinos como `549…` y a veces sin el 9."""
    digits = re.sub(r"\D", "", sender)
    if digits.startswith("549") and len(digits) == 13:
        return f"+{digits}"
    if digits.startswith("54") and len(digits) == 12:
        return f"+549{digits[2:]}"
    return normalize_phone_ar(digits).e164


async def _account(session: AsyncSession, tenant_id: uuid.UUID) -> WhatsappAccount | None:
    found: WhatsappAccount | None = await session.scalar(
        select(WhatsappAccount)
        .where(WhatsappAccount.tenant_id == tenant_id, WhatsappAccount.voided_at.is_(None))
        .with_for_update()
    )
    return found


async def _statuses(
    session: AsyncSession, tenant_id: uuid.UUID, account: WhatsappAccount, value: dict[str, Any]
) -> None:
    for status in _dicts(value.get("statuses")):
        message_id, state = status.get("id"), status.get("status")
        if not isinstance(message_id, str) or state not in _DELIVERED | {"failed"}:
            continue
        row = await session.scalar(
            select(Notification)
            .where(
                Notification.tenant_id == tenant_id,
                Notification.meta_message_id == message_id,
                Notification.status.in_(_OPEN),
            )
            .with_for_update()
        )
        if row is None:
            continue
        if state in _DELIVERED:
            row.status, row.last_error = NotificationStatus.ENTREGADO, None
            continue
        errors = _dicts(status.get("errors"))
        code = errors[0].get("code") if errors else None
        row.status = NotificationStatus.FALLIDO
        row.last_error = str(code) if isinstance(code, int) else None
        if code == _PAYMENT_CODE:
            account.problem = PROBLEM_PAYMENT


async def _opt_outs(session: AsyncSession, tenant_id: uuid.UUID, value: dict[str, Any]) -> None:
    consents = ConsentService(session, tenant_id, None)
    for message in _dicts(value.get("messages")):
        body = message.get("text")
        content = body.get("body") if isinstance(body, dict) else None
        sender = message.get("from")
        if not isinstance(content, str) or not isinstance(sender, str) or not _is_opt_out(content):
            continue
        phone = _e164(sender)
        if phone is None:
            continue
        customers = await session.scalars(
            select(Customer).where(
                Customer.tenant_id == tenant_id,
                Customer.phone_e164 == phone,
                Customer.voided_at.is_(None),
            )
        )
        for customer in customers.all():
            last = await consents.state(customer)
            if last is None or last.source != ConsentSource.BAJA:
                await consents.record(customer, False, ConsentSource.BAJA)


def _template(account: WhatsappAccount, value: dict[str, Any], key: str, new: Any) -> None:
    name = value.get("message_template_name")
    for kind, template in TEMPLATES.items():
        if template.name == name and isinstance(new, str):
            current = {
                "name": template.name,
                "status": "PENDING",
                "category": "",
                **account.templates.get(kind.value, {}),
            }
            current[key] = new
            account.templates = {**account.templates, kind.value: current}


async def _change(
    session: AsyncSession, tenant_id: uuid.UUID, field: Any, value: dict[str, Any]
) -> None:
    account = await _account(session, tenant_id)
    if account is None:
        return
    if field == "messages":
        await _statuses(session, tenant_id, account, value)
        await _opt_outs(session, tenant_id, value)
    elif field == "message_template_status_update":
        event = value.get("event")
        # `FLAGGED` avisa que baja la calidad, pero se sigue pudiendo mandar.
        if event != "FLAGGED":
            _template(account, value, "status", "APPROVED" if event == "REINSTATED" else event)
    elif field == "template_category_update":
        _template(account, value, "category", value.get("new_category"))
    elif field == "account_update" and value.get("event") in _DISCONNECTED_EVENTS:
        account.problem = PROBLEM_RECONNECT


async def _tenant_of(session: AsyncSession, waba_id: str) -> uuid.UUID | None:
    if session.get_bind().dialect.name == "postgresql":
        query: Any = text(f"SELECT {WHATSAPP_TENANT_FUNCTION}(:w)").bindparams(w=waba_id)
    else:
        query = select(WhatsappAccount.tenant_id).where(
            WhatsappAccount.waba_id == waba_id, WhatsappAccount.voided_at.is_(None)
        )
    found: uuid.UUID | None = await session.scalar(query)
    return found


async def process(factory: SessionFactory, payload: Any) -> None:
    """Un cambio por transacción. Repetir el mismo aviso no cambia nada."""
    entries = payload.get("entry") if isinstance(payload, dict) else None
    for entry in _dicts(entries):
        for change in _dicts(entry.get("changes")):
            value = change.get("value")
            if not isinstance(value, dict):
                continue
            info = value.get("waba_info")
            waba_id = info.get("waba_id") if isinstance(info, dict) else None
            waba_id = waba_id or entry.get("id")
            if not isinstance(waba_id, str):
                continue
            async with factory() as session:
                tenant_id = await _tenant_of(session, waba_id)
                if tenant_id is not None:
                    await set_tenant_context(session, tenant_id)
                    await _change(session, tenant_id, change.get("field"), value)
                await session.commit()
    logger.info("whatsapp.webhook.processed", entries=len(_dicts(entries)))
