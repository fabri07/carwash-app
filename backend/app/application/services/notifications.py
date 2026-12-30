"""Encolar un aviso por WhatsApp (FASE-7C-CONTRATO §5). Lo manda el worker, no el pedido.

Corre en su propio SAVEPOINT: una falla acá no se lleva los sellos ni el premio.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enums import NotificationKind, NotificationStatus
from app.observability.logger import get_logger
from app.persistence.models.whatsapp import Notification, WhatsappAccount

logger = get_logger(__name__)


async def enqueue(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    kind: NotificationKind,
    *,
    customer_id: uuid.UUID,
    card_id: uuid.UUID | None = None,
    reward_id: uuid.UUID | None = None,
) -> None:
    """Nada sin cuenta conectada. Una tarjeta y un premio se avisan una sola vez; solo lo
    cancelado (un premio que volvió) se vuelve a poner en la cola."""
    connected = await session.scalar(
        select(WhatsappAccount.id).where(
            WhatsappAccount.tenant_id == tenant_id, WhatsappAccount.voided_at.is_(None)
        )
    )
    if connected is None:
        return
    await session.flush()  # lo pendiente, afuera del SAVEPOINT
    try:
        async with session.begin_nested():
            await _upsert(session, tenant_id, kind, customer_id, card_id, reward_id)
    except Exception as error:  # noqa: BLE001  # avisar nunca rompe la operación
        logger.warning("whatsapp.enqueue_failed", kind=kind.value, error=type(error).__name__)


async def _upsert(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    kind: NotificationKind,
    customer_id: uuid.UUID,
    card_id: uuid.UUID | None,
    reward_id: uuid.UUID | None,
) -> None:
    target = (
        Notification.card_id == card_id
        if card_id is not None
        else Notification.reward_id == reward_id
    )
    existing = await session.scalar(
        select(Notification).where(
            Notification.tenant_id == tenant_id, Notification.kind == kind, target
        )
    )
    if existing is None:
        session.add(
            Notification(
                tenant_id=tenant_id,
                customer_id=customer_id,
                kind=kind,
                card_id=card_id,
                reward_id=reward_id,
                status=NotificationStatus.PENDIENTE,
                next_attempt_at=datetime.now(UTC),
            )
        )
    elif existing.status == NotificationStatus.CANCELADO:
        existing.status = NotificationStatus.PENDIENTE
        existing.customer_id = customer_id
        existing.attempts = 0
        existing.last_error = None
        existing.next_attempt_at = datetime.now(UTC)
        existing.created_at = datetime.now(UTC)
    await session.flush()
