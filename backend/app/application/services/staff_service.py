"""Personal y pagos al personal — FASE-7B-CONTRATO §2 y D7B-5/6/7.

`employees` es el **personal que cobra**, con o sin cuenta (el equipo con login es de la F4); la
baja es `DESACTIVADO` (ADR-0003) y no toca sus pagos. Un pago nace `PENDIENTE` —un compromiso que no
mueve caja ni resultado— y recién al **marcarlo pagado** (`pay`) sale la plata, una sola vez. El
reparto de la bolsa de propinas es un pago con `is_tip_share` y no puede pasar de la bolsa neta del
período (R8).
"""

import uuid
from dataclasses import dataclass
from datetime import date
from zoneinfo import ZoneInfo

from sqlalchemy import select, text

from app.application.services._base import ServiceBase, alive_unique, first_match, require_key
from app.application.services._egress import (
    MOVEMENT_KEY,
    clean_text,
    egress_instant,
    expense_movement,
    require_expense_method,
    require_positive,
    tenant_timezone,
    void_entity,
)
from app.application.services.cash_service import CashService
from app.application.services.errors import (
    AlreadyExistsError,
    IdempotencyKeyReusedError,
    NotFoundError,
)
from app.domain.enums import CashMovementKind, StaffPaymentModality, StaffPaymentStatus
from app.domain.exceptions import DomainError, GuardFailedError
from app.domain.job_state import require_reason
from app.domain.void import VoidReason
from app.persistence.db._savepoint import (
    SavepointConflictError,
    guarded_savepoint,
    unique_violation_classifier,
)
from app.persistence.models.costs import (
    NAME_MAX,
    STAFF_PAYMENTS_IDEMPOTENCY_UNIQUE,
    Employee,
    StaffPayment,
)
from app.persistence.models.user import User
from app.persistence.repositories.costs import (
    EgressMovementRepository,
    EmployeeRepository,
    StaffPaymentRepository,
)
from app.utils.datetime_utils import utcnow

_EMPLOYEE_NAME_UNIQUE = "ux_employees_tenant_id_name_lower"
_EMPLOYEE_NAME = unique_violation_classifier("employee_name", constraint=_EMPLOYEE_NAME_UNIQUE)
_PAYMENT_KEY = unique_violation_classifier(
    "staff_payment_key",
    constraint=STAFF_PAYMENTS_IDEMPOTENCY_UNIQUE,
    columns=("staff_payments.tenant_id", "staff_payments.idempotency_key"),
)


class EmployeeNameTakenError(AlreadyExistsError):
    """Ya hay una persona viva con ese nombre en el negocio (409 `CONFLICT`)."""


class StaffPaymentAlreadyPaidError(DomainError):
    """El pago ya salió de la caja: pagarlo dos veces no suma (409 `CONFLICT`)."""


@dataclass(frozen=True, slots=True)
class StaffPaymentRow:
    payment: StaffPayment
    employee_name: str


@dataclass(frozen=True, slots=True)
class StaffPaymentPage:
    rows: list[StaffPaymentRow]
    total: int


class TipPoolExceededError(GuardFailedError):
    """El reparto pasa de lo que queda de la bolsa neta (R8). 422 `TIP_POOL_EXCEEDED`."""

    def __init__(self, available_cents: int) -> None:
        super().__init__("the tip share cannot exceed the net tip pool of the period")
        self.available_cents = available_cents


def tip_pool_lock_key(tenant_id: uuid.UUID) -> str:
    """Clave del candado de reparto de un negocio (`pg_advisory_xact_lock`)."""
    return f"tip-pool:{tenant_id}"


class EmployeeService(ServiceBase):
    async def _check_user(self, user_id: uuid.UUID | None) -> None:
        """El vínculo con una cuenta del equipo es opcional y manual; si viene, es del negocio."""
        if user_id is None:
            return
        found = await self._session.scalar(
            select(User.id).where(
                User.tenant_id == self._tenant_id, User.id == user_id, User.voided_at.is_(None)
            )
        )
        if found is None:
            raise NotFoundError("users", user_id)

    async def create(self, *, name: str, user_id: uuid.UUID | None, notes: str | None) -> Employee:
        await self._enter()
        cleaned = clean_text(name, field="name", maximum=NAME_MAX, required=True)
        assert cleaned is not None  # `required=True`
        await self._check_user(user_id)
        employee = Employee(
            tenant_id=self._tenant_id,
            name=cleaned,
            user_id=user_id,
            notes=clean_text(notes, field="notes", maximum=500),
        )
        try:
            async with guarded_savepoint(self._session, _EMPLOYEE_NAME):
                self._session.add(employee)
                await self._session.flush()
        except SavepointConflictError as exc:
            raise EmployeeNameTakenError("an employee with that name already exists") from exc
        return employee

    async def page(
        self, *, include_inactive: bool, limit: int, offset: int
    ) -> tuple[list[Employee], int]:
        await self._enter()
        return await EmployeeRepository(self._session).page(
            self._tenant_id, include_inactive=include_inactive, limit=limit, offset=offset
        )

    async def update(self, employee_id: uuid.UUID, changes: dict[str, object]) -> Employee:
        """Edita nombre, vínculo con una cuenta y notas. Solo cambia lo que viene en `changes`."""
        await self._enter()
        employee = await self._require(EmployeeRepository(self._session), employee_id)
        new_user: uuid.UUID | None = None
        if "user_id" in changes:
            raw_user = changes["user_id"]
            assert raw_user is None or isinstance(raw_user, uuid.UUID)
            new_user = raw_user
            await self._check_user(new_user)
        try:
            async with guarded_savepoint(self._session, _EMPLOYEE_NAME):
                if "name" in changes:
                    if changes["name"] is None:
                        raise GuardFailedError("the name cannot be empty")
                    cleaned = clean_text(
                        str(changes["name"]), field="name", maximum=NAME_MAX, required=True
                    )
                    assert cleaned is not None
                    employee.name = cleaned
                if "user_id" in changes:
                    employee.user_id = new_user
                if "notes" in changes:
                    raw = changes["notes"]
                    employee.notes = clean_text(
                        None if raw is None else str(raw), field="notes", maximum=500
                    )
                await self._session.flush()
        except SavepointConflictError as exc:
            raise EmployeeNameTakenError("an employee with that name already exists") from exc
        return employee

    async def deactivate(self, employee_id: uuid.UUID) -> Employee:
        """La baja (`DESACTIVADO`, ADR-0003): no anula sus pagos ni los saca del resultado."""
        await self._enter()
        employee = await EmployeeRepository(self._session).get_by_id(
            employee_id, self._tenant_id, include_voided=True
        )
        if employee is None:
            raise NotFoundError("employees", employee_id)
        if employee.voided_at is None:
            employee.voided_at = utcnow()
            employee.void_reason = VoidReason.DESACTIVADO
            await self._session.flush()
        return employee


class StaffPaymentService(ServiceBase):
    async def create(
        self,
        *,
        employee_id: uuid.UUID,
        amount_cents: int,
        period_from: date,
        period_to: date,
        modality: StaffPaymentModality,
        is_tip_share: bool,
        notes: str | None,
        idempotency_key: str,
    ) -> StaffPayment:
        """Un pago nuevo siempre nace `PENDIENTE`: ni caja ni resultado hasta marcarlo pagado."""
        await self._enter()
        key = require_key(idempotency_key)
        require_positive(amount_cents)
        if period_to < period_from:
            raise GuardFailedError("the period must end on or after it starts")
        cleaned_notes = clean_text(notes, field="notes", maximum=500)
        repo = StaffPaymentRepository(self._session)

        def _replay(previous: StaffPayment) -> StaffPayment:
            if (
                previous.voided_at is not None
                or previous.employee_id != employee_id
                or previous.amount_cents != amount_cents
                or previous.period_from != period_from
                or previous.period_to != period_to
                or previous.modality != modality
                or previous.is_tip_share != is_tip_share
                or previous.notes != cleaned_notes
            ):
                raise IdempotencyKeyReusedError(key)
            return previous

        previous = await repo.by_key(self._tenant_id, key)
        if previous is not None:
            return _replay(previous)
        # `_require` excluye a quien se dio de baja: no se le cargan pagos nuevos.
        await self._require(EmployeeRepository(self._session), employee_id)
        if is_tip_share:
            await self._check_tip_room(amount_cents, period_from, period_to, exclude_id=None)
        payment = StaffPayment(
            tenant_id=self._tenant_id,
            employee_id=employee_id,
            amount_cents=amount_cents,
            period_from=period_from,
            period_to=period_to,
            modality=modality,
            status=StaffPaymentStatus.PENDIENTE,
            is_tip_share=is_tip_share,
            actor_user_id=self._actor(),
            idempotency_key=key,
            notes=cleaned_notes,
        )
        try:
            async with guarded_savepoint(self._session, _PAYMENT_KEY):
                self._session.add(payment)
                await self._session.flush()
        except SavepointConflictError as exc:
            winner = await repo.by_key(self._tenant_id, key)
            if winner is not None:
                return _replay(winner)
            raise IdempotencyKeyReusedError(
                key
            ) from exc  # pragma: no cover  # el ganador de la carrera siempre existe
        return payment

    async def _lock_tip_pool(self) -> None:
        """Serializa los repartos de propinas del negocio hasta el fin de la transacción: el tope
        (R8) se lee y se suma, y dos pedidos en vuelo leerían lo mismo y pasarían los dos. En
        SQLite (tests rápidos) hay una sola conexión: no hace falta."""
        if self._session.get_bind().dialect.name == "postgresql":
            await self._session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": tip_pool_lock_key(self._tenant_id)},
            )

    async def _check_tip_room(
        self,
        amount_cents: int,
        period_from: date,
        period_to: date,
        *,
        exclude_id: uuid.UUID | None,
    ) -> None:
        """R8: lo repartido no pasa de la bolsa **neta** del período (lo que la pantalla llama
        «Neto a repartir»). Cuenta el reparto vivo pendiente o pagado de períodos que se pisan."""
        await self._lock_tip_pool()
        bag = await CashService(self._session, self._tenant_id, self._actor_user_id).tips(
            period_from, period_to
        )
        committed = await StaffPaymentRepository(self._session).tip_shares_overlapping(
            self._tenant_id, period_from, period_to, exclude_id=exclude_id
        )
        if committed + amount_cents > bag.net_cents:
            raise TipPoolExceededError(max(0, bag.net_cents - committed))

    async def page(
        self,
        *,
        employee_id: uuid.UUID | None,
        status: StaffPaymentStatus | None,
        limit: int,
        offset: int,
    ) -> StaffPaymentPage:
        await self._enter()
        rows, total = await StaffPaymentRepository(self._session).page(
            self._tenant_id, employee_id=employee_id, status=status, limit=limit, offset=offset
        )
        return StaffPaymentPage([StaffPaymentRow(p, name) for p, name in rows], total)

    async def row(self, payment_id: uuid.UUID) -> StaffPaymentRow:
        await self._enter()
        found = await StaffPaymentRepository(self._session).row_of(self._tenant_id, payment_id)
        if found is None:
            raise NotFoundError("staff_payments", payment_id)
        return StaffPaymentRow(*found)

    async def pay(
        self,
        payment_id: uuid.UUID,
        *,
        payment_method_id: uuid.UUID,
        paid_on: date,
        idempotency_key: str,
    ) -> StaffPayment:
        """Marca pagado: elige el medio y la fecha, y recién ahí sale plata (una `SALIDA`)."""
        await self._enter()
        key = require_key(idempotency_key)
        repo = StaffPaymentRepository(self._session)
        movements = EgressMovementRepository(self._session)
        payment = await repo.any_for_update(self._tenant_id, payment_id)
        if payment is None or payment.voided_at is not None:
            raise NotFoundError("staff_payments", payment_id)
        previous = await movements.by_key(self._tenant_id, key)
        if previous is not None:
            # La misma clave sobre este mismo pago es un reenvío (la cola offline); sobre otra
            # operación del libro no lo es.
            if previous.staff_payment_id == payment.id and previous.voided_at is None:
                tz = await tenant_timezone(self._session, self._tenant_id)
                same_day = previous.occurred_at.astimezone(ZoneInfo(tz)).date() == paid_on
                if previous.payment_method_id == payment_method_id and same_day:
                    return payment
            raise IdempotencyKeyReusedError(key)
        if payment.status == StaffPaymentStatus.PAGADO:
            raise StaffPaymentAlreadyPaidError("the payment was already paid")
        tz = await tenant_timezone(self._session, self._tenant_id)
        occurred_at = egress_instant(paid_on, tz)
        method = await require_expense_method(self, self._session, payment_method_id)
        employee = await EmployeeRepository(self._session).get_by_id(
            payment.employee_id, self._tenant_id
        )
        if employee is None:
            raise GuardFailedError("the employee was deactivated")
        if payment.is_tip_share:
            await self._check_tip_room(
                payment.amount_cents,
                payment.period_from,
                payment.period_to,
                exclude_id=payment.id,
            )
        try:
            async with guarded_savepoint(
                self._session,
                first_match(MOVEMENT_KEY, alive_unique("cash_movements", "staff_payment_id")),
            ):
                payment.status = StaffPaymentStatus.PAGADO
                payment.paid_at = occurred_at
                payment.payment_method_id = method.id
                await self._session.flush()
                self._session.add(
                    expense_movement(
                        tenant_id=self._tenant_id,
                        kind=CashMovementKind.PAGO_EMPLEADO,
                        amount_cents=payment.amount_cents,
                        payment_method_id=method.id,
                        occurred_at=occurred_at,
                        actor_user_id=self._actor(),
                        idempotency_key=key,
                        staff_payment_id=payment.id,
                    )
                )
                await self._session.flush()
        except SavepointConflictError as exc:
            raise IdempotencyKeyReusedError(key) from exc
        return payment

    async def void(self, payment_id: uuid.UUID, *, reason: str) -> StaffPayment:
        """Anula el pago; si ya estaba pagado, anula también su movimiento de caja."""
        await self._enter()
        cleaned = require_reason(reason)
        payment = await StaffPaymentRepository(self._session).any_for_update(
            self._tenant_id, payment_id
        )
        if payment is None:
            raise NotFoundError("staff_payments", payment_id)
        if payment.voided_at is None:
            movement = await EgressMovementRepository(self._session).live_of(
                self._tenant_id, "staff_payment_id", payment.id
            )
            void_entity(payment, movement, cleaned, reason_kind=VoidReason.ERROR_DE_CARGA)
            await self._session.flush()
        return payment
