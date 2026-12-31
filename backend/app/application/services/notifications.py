"""Encolar un aviso por WhatsApp (FASE-7C-CONTRATO §5). Lo manda el worker, no el pedido.

Corre en su propio SAVEPOINT: una falla acá no se lleva los sellos ni el premio.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enums import NotificationKind, NotificationStatus
from app.domain.void import VoidReason
from app.observability.logger import get_logger
from app.persistence.models import LoyaltyCard
from app.persistence.models.whatsapp import Notification, WhatsappAccount

#: Estados en que el mensaje salió, o puede haber salido.
_SENT = (
    NotificationStatus.ENVIANDO,
    NotificationStatus.ENVIADO,
    NotificationStatus.ENTREGADO,
    NotificationStatus.INCIERTO,
)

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
        if card_id is not None and await _already_told(session, tenant_id, customer_id, card_id):
            return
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


async def _already_told(
    session: AsyncSession, tenant_id: uuid.UUID, customer_id: uuid.UUID, card_id: uuid.UUID
) -> bool:
    """Corregir un cobro anula la tarjeta y abre otra: si el aviso de la anulada ya salió, la
    nueva no lo repite. Vale hasta que el cliente complete una tarjeta de esa promo."""
    card = await session.get(LoyaltyCard, card_id)
    assert card is not None  # noqa: S101  # recién abierta
    voided = await session.scalar(
        select(func.max(LoyaltyCard.voided_at))
        .join(
            Notification,
            and_(
                Notification.tenant_id == LoyaltyCard.tenant_id,
                Notification.card_id == LoyaltyCard.id,
            ),
        )
        .where(
            LoyaltyCard.tenant_id == tenant_id,
            LoyaltyCard.customer_id == customer_id,
            LoyaltyCard.promo_id == card.promo_id,
            LoyaltyCard.void_reason == VoidReason.ERROR_DE_CARGA,
            Notification.status.in_(_SENT),
        )
    )
    if voided is None:
        return False
    completed_since = await session.scalar(
        select(LoyaltyCard.id)
        .where(
            LoyaltyCard.tenant_id == tenant_id,
            LoyaltyCard.customer_id == customer_id,
            LoyaltyCard.promo_id == card.promo_id,
            LoyaltyCard.completed_at > voided,
        )
        .limit(1)
    )
    return completed_since is None
