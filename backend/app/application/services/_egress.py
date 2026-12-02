"""Piezas comunes de los egresos de la F7B — FASE-7B-CONTRATO §0 y §5.

Un gasto, un retiro y un pago al personal ya pagado nacen igual (D7B-1): un registro propio más
una `SALIDA` en el libro de caja, en el medio elegido y con su propio origen. Acá vive lo que
comparten: la fecha local → instante del libro (C4), la validación del medio, el movimiento y la
anulación con motivo.
"""

import uuid
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.application.services._base import ServiceBase
from app.application.services.agenda_service import check_day
from app.application.services.errors import NotFoundError
from app.domain.enums import CashDirection, CashMovementKind
from app.domain.exceptions import GuardFailedError
from app.domain.void import VoidReason
from app.persistence.db._savepoint import unique_violation_classifier
from app.persistence.models.catalog import PaymentMethod
from app.persistence.models.costs import Expense, StaffPayment, Withdrawal
from app.persistence.models.money import CASH_MOVEMENTS_IDEMPOTENCY_UNIQUE, CashMovement
from app.persistence.models.tenant import Tenant
from app.persistence.repositories.catalog import PaymentMethodRepository
from app.utils.datetime_utils import utcnow

#: Largo máximo de `notes`: el mismo que el de los cierres de caja (la anulación lo respeta).
NOTES_MAX = 500
#: Hasta cuántos días adelante se acepta la fecha de un egreso (§5: «más de 1 día» es 422).
MAX_DAYS_AHEAD = 1
#: Hora local a la que cae el movimiento de un egreso de otro día (C4).
NOON = time(12, 0)

#: La misma clave que usó el pago o el egreso puede chocar en el libro con la de otra operación.
MOVEMENT_KEY = unique_violation_classifier(
    "movement_key",
    constraint=CASH_MOVEMENTS_IDEMPOTENCY_UNIQUE,
    columns=("cash_movements.tenant_id", "cash_movements.idempotency_key"),
)


class PaymentMethodNotForExpenseError(GuardFailedError):
    """El medio no admite egresos (`for_expense = false`). 422 `PAYMENT_METHOD_NOT_FOR_EXPENSE`."""


def clean_text(
    value: str | None, *, field: str, maximum: int, required: bool = False
) -> str | None:
    """Texto libre sin espacios de borde; vacío es `None` (o error si es obligatorio)."""
    cleaned = (value or "").strip()
    if not cleaned:
        if required:
            raise GuardFailedError(f"{field} is required")
        return None
    if len(cleaned) > maximum:
        raise GuardFailedError(f"{field} must have at most {maximum} characters")
    return cleaned


def require_positive(amount_cents: int) -> int:
    if amount_cents <= 0:
        raise GuardFailedError("the amount must be greater than zero")
    return amount_cents


async def tenant_timezone(session: AsyncSession, tenant_id: uuid.UUID) -> str:
    tenant = await session.get(Tenant, tenant_id)
    if tenant is None or tenant.voided_at is not None:  # pragma: no cover  # el del token
        raise NotFoundError("tenants", tenant_id)
    return tenant.timezone


def egress_instant(day: date, tz: str, now: datetime | None = None) -> datetime:
    """El instante del libro para un egreso fechado `day` (C4).

    Hoy: ahora. Otro día: las **12:00 locales** de ese día, así la caja (que filtra por instante) y
    el resultado (que filtra por fecha) lo cuentan siempre en el mismo día del negocio.
    Una fecha más de un día adelante es 422: casi seguro un error de tipeo del año o del mes.
    """
    zone = ZoneInfo(tz)
    now = now or utcnow()
    check_day(day)
    today = now.astimezone(zone).date()
    if day > today + timedelta(days=MAX_DAYS_AHEAD):
        raise GuardFailedError("the date cannot be more than one day ahead")
    if day == today:
        return now
    return datetime.combine(day, NOON, tzinfo=zone)


async def require_expense_method(
    base: ServiceBase, session: AsyncSession, method_id: uuid.UUID
) -> PaymentMethod:
    """Un medio vivo del negocio y habilitado para egresos (el 404 es el uniforme)."""
    method = await base._require(PaymentMethodRepository(session), method_id)
    if not method.for_expense:
        raise PaymentMethodNotForExpenseError("the payment method is not enabled for expenses")
    return method


def expense_movement(
    *,
    tenant_id: uuid.UUID,
    kind: CashMovementKind,
    amount_cents: int,
    payment_method_id: uuid.UUID,
    occurred_at: datetime,
    actor_user_id: uuid.UUID,
    idempotency_key: str,
    expense_id: uuid.UUID | None = None,
    withdrawal_id: uuid.UUID | None = None,
    staff_payment_id: uuid.UUID | None = None,
) -> CashMovement:
    """La `SALIDA` del libro de un egreso. Sin `payment_id`: el origen es el propio registro."""
    return CashMovement(
        tenant_id=tenant_id,
        direction=CashDirection.SALIDA,
        kind=kind,
        amount_cents=amount_cents,
        payment_method_id=payment_method_id,
        occurred_at=occurred_at,
        actor_user_id=actor_user_id,
        idempotency_key=idempotency_key,
        expense_id=expense_id,
        withdrawal_id=withdrawal_id,
        staff_payment_id=staff_payment_id,
    )


def void_entity(
    entity: Expense | Withdrawal | StaffPayment,
    movement: CashMovement | None,
    reason: str,
    *,
    reason_kind: VoidReason,
) -> None:
    """Anula el registro y su movimiento vivo juntos (ADR-0003); el motivo va a `notes`.

    Igual que `CashService.void_closing`: `void_reason` es el enum cerrado y el texto queda en
    `notes` como `[anulado: …]`, recortando lo anterior para no pasar de `NOTES_MAX`.
    """
    now = utcnow()
    entity.voided_at = now
    entity.void_reason = reason_kind
    tag = f"[anulado: {reason}]"
    room = NOTES_MAX - len(tag) - 1
    kept = (entity.notes or "")[: max(room, 0)].rstrip()
    entity.notes = f"{kept} {tag}".strip()[:NOTES_MAX]
    if movement is not None and movement.voided_at is None:
        movement.voided_at = now
        movement.void_reason = reason_kind
