"""La lista de avisos del negocio y el reenvío a mano (7C.4)."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select

from app.application.services._base import ServiceBase
from app.application.services.errors import NotFoundError
from app.domain.enums import NotificationStatus
from app.domain.exceptions import GuardFailedError
from app.persistence.models import Customer
from app.persistence.models.whatsapp import Notification

RETRYABLE = frozenset(
    {NotificationStatus.FALLIDO, NotificationStatus.INCIERTO, NotificationStatus.CANCELADO}
)


@dataclass(frozen=True, slots=True)
class NotificationLine:
    notification: Notification
    customer_name: str


class NotificationAdminService(ServiceBase):
    async def list(
        self, status: NotificationStatus | None, *, limit: int, offset: int
    ) -> tuple[list[NotificationLine], int]:
        await self._enter()
        where = [Notification.tenant_id == self._tenant_id, Notification.voided_at.is_(None)]
        if status is not None:
            where.append(Notification.status == status)
        total = await self._session.scalar(
            select(func.count()).select_from(Notification).where(*where)
        )
        rows = await self._session.execute(
            select(Notification, Customer.name)
            .join(Customer, Customer.id == Notification.customer_id)
            .where(*where)
            .order_by(Notification.created_at.desc(), Notification.id)
            .limit(limit)
            .offset(offset)
        )
        return [NotificationLine(row, name) for row, name in rows.all()], int(total or 0)

    async def retry(self, notification_id: uuid.UUID) -> NotificationLine:
        """Vuelve a la cola. El worker revisa otra vez si todavía corresponde."""
        await self._enter()
        found = (
            await self._session.execute(
                select(Notification, Customer.name)
                .join(Customer, Customer.id == Notification.customer_id)
                .where(
                    Notification.tenant_id == self._tenant_id,
                    Notification.id == notification_id,
                    Notification.voided_at.is_(None),
                )
                .with_for_update(of=Notification)
            )
        ).one_or_none()
        if found is None:
            raise NotFoundError("notifications", notification_id)
        row, name = found
        if row.status not in RETRYABLE:
            raise GuardFailedError(f"a {row.status} notification cannot be sent again")
        now = datetime.now(UTC)
        row.status, row.attempts, row.last_error = NotificationStatus.PENDIENTE, 0, None
        row.next_attempt_at, row.created_at = now, now
        row.meta_message_id = None
        await self._session.flush()
        return NotificationLine(row, name)
