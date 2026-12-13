"""Consultas de clientes y vehículos — FASE-7-CONTRATO §3.3 y §5.3 a §5.5.

**Las estadísticas se derivan al leer, nunca se guardan** (D7-6; la trampa de `CLIENTES`, la tabla
que el legacy borraba y reconstruía en cada cierre). Un "lavado cobrado" es un job vivo en `COBRADO`
o `RETIRADO` con saldo derivado `<= 0` (§5.4): no se usa `settled_at`, que queda `NULL` cuando la
deuda de un `RETIRADO` se cobró después (R4 de la F3).

Toda búsqueda es parametrizada: el `%` y el `_` que tipea el usuario se escapan (`autoescape`), así
que `%` no devuelve a todos los clientes. El nombre se compara sin tildes ni mayúsculas.
"""

import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.deposit import SERVICE_PAYMENT_KINDS
from app.domain.enums import JobStatus, PaymentKind
from app.persistence.models.customer import Customer, CustomerVehicle, Vehicle
from app.persistence.models.job import Job, JobItem
from app.persistence.models.money import Payment

BILLABLE = (JobStatus.FINALIZADO, JobStatus.COBRADO, JobStatus.RETIRADO)
_CLOSED = (JobStatus.COBRADO, JobStatus.RETIRADO)
#: Mínimos para que un texto cuente como teléfono o patente (§5.5).
MIN_PHONE_DIGITS = 6
MIN_PLATE_PREFIX = 3

_ACCENTS = {
    "á": "a", "é": "e", "í": "i", "ó": "o", "ú": "u", "ü": "u", "ñ": "n",
    "Á": "A", "É": "E", "Í": "I", "Ó": "O", "Ú": "U", "Ü": "U", "Ñ": "N",
}  # fmt: skip


_PUNCTUATION = ("'", "’", "-", ".")


@dataclass(frozen=True, slots=True)
class Stats:
    washes: int = 0
    invoiced_cents: int = 0
    last_visit_at: datetime | None = None
    debt_cents: int = 0


@dataclass(frozen=True, slots=True)
class HistoryRow:
    job: Job
    paid_cents: int
    balance_cents: int


def folded(column: Any) -> ColumnElement[str]:
    """La columna sin tildes y en minúscula (el mismo plegado que `domain.search.normalize`).

    Se reemplazan las tildes **antes** de pasar a minúscula: `lower()` de SQLite es solo ASCII y el
    de Postgres depende de la configuración regional.
    """
    expr: Any = column
    for accented, plain in _ACCENTS.items():
        expr = func.replace(expr, accented, plain)
    # `O'Brien` se encuentra como `obrien`; `López-García` y `S.A.`, por sus palabras.
    for punct in _PUNCTUATION:
        expr = func.replace(expr, punct, "")
    return func.lower(expr)


def _total() -> ColumnElement[int]:
    return (
        Job.base_price_cents + Job.surcharge_cents - Job.discount_cents - Job.reward_discount_cents
    )


class CrmRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ── Búsqueda ──────────────────────────────────────────────────────────────

    async def search(
        self,
        tenant_id: uuid.UUID,
        *,
        name_words: Sequence[str],
        e164: str | None,
        phone_digits: str | None,
        plate: str | None,
        limit: int,
        offset: int,
    ) -> tuple[list[Customer], int]:
        """Clientes vivos que coinciden por nombre, teléfono o patente (cualquiera de las tres)."""
        conditions: list[ColumnElement[bool]] = []
        if name_words:
            # Cada palabra de la búsqueda tiene que estar en el nombre, en cualquier orden:
            # `lopez-garcia`, `Ana  Maria` y `S.A.` se encuentran aunque el nombre guarde la
            # puntuación y los espacios como se tipearon (la columna no se pliega igual que
            # `domain.search.normalize`, que colapsa todo lo que no es alfanumérico).
            conditions.append(
                and_(*(folded(Customer.name).contains(w, autoescape=True) for w in name_words))
            )
        if e164:
            conditions.append(Customer.phone_e164 == e164)
        if phone_digits and len(phone_digits) >= MIN_PHONE_DIGITS:
            conditions.append(Customer.phone_e164.endswith(phone_digits, autoescape=True))
        if plate:
            by_plate = (
                select(CustomerVehicle.customer_id)
                .join(
                    Vehicle,
                    and_(
                        Vehicle.id == CustomerVehicle.vehicle_id,
                        Vehicle.tenant_id == CustomerVehicle.tenant_id,
                    ),
                )
                .where(
                    CustomerVehicle.tenant_id == tenant_id,
                    CustomerVehicle.voided_at.is_(None),
                    CustomerVehicle.valid_to.is_(None),
                    Vehicle.voided_at.is_(None),
                    Vehicle.plate_normalized.is_not(None),
                    or_(
                        Vehicle.plate_normalized == plate,
                        Vehicle.plate_normalized.startswith(plate, autoescape=True)
                        if len(plate) >= MIN_PLATE_PREFIX
                        else Vehicle.plate_normalized == plate,
                    ),
                )
            )
            conditions.append(Customer.id.in_(by_plate))
        if not conditions:
            return [], 0
        where = [Customer.tenant_id == tenant_id, Customer.voided_at.is_(None), or_(*conditions)]
        total = int(
            await self._session.scalar(select(func.count()).select_from(Customer).where(*where))
            or 0
        )
        rows = await self._session.scalars(
            select(Customer)
            .where(*where)
            .order_by(Customer.name, Customer.id)
            .limit(limit)
            .offset(offset)
        )
        return list(rows.all()), total

    async def list_all(
        self, tenant_id: uuid.UUID, *, limit: int, offset: int
    ) -> tuple[list[Customer], int]:
        where = [Customer.tenant_id == tenant_id, Customer.voided_at.is_(None)]
        total = int(
            await self._session.scalar(select(func.count()).select_from(Customer).where(*where))
            or 0
        )
        rows = await self._session.scalars(
            select(Customer)
            .where(*where)
            .order_by(Customer.name, Customer.id)
            .limit(limit)
            .offset(offset)
        )
        return list(rows.all()), total

    # ── Vehículos del cliente ─────────────────────────────────────────────────

    async def vehicles_of(
        self, tenant_id: uuid.UUID, customer_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, list[tuple[Vehicle, bool]]]:
        """Los autos vigentes de cada cliente, con si es el principal."""
        found: dict[uuid.UUID, list[tuple[Vehicle, bool]]] = {}
        if not customer_ids:
            return found
        stmt = (
            select(CustomerVehicle.customer_id, Vehicle, CustomerVehicle.is_primary)
            .join(
                Vehicle,
                and_(
                    Vehicle.id == CustomerVehicle.vehicle_id,
                    Vehicle.tenant_id == CustomerVehicle.tenant_id,
                ),
            )
            .where(
                CustomerVehicle.tenant_id == tenant_id,
                CustomerVehicle.customer_id.in_(tuple(customer_ids)),
                CustomerVehicle.voided_at.is_(None),
                CustomerVehicle.valid_to.is_(None),
                Vehicle.voided_at.is_(None),
            )
            .order_by(CustomerVehicle.is_primary.desc(), CustomerVehicle.valid_from, Vehicle.id)
        )
        for customer_id, vehicle, primary in (await self._session.execute(stmt)).all():
            found.setdefault(customer_id, []).append((vehicle, bool(primary)))
        return found

    async def active_links(
        self, tenant_id: uuid.UUID, customer_id: uuid.UUID
    ) -> list[CustomerVehicle]:
        rows = await self._session.scalars(
            select(CustomerVehicle).where(
                CustomerVehicle.tenant_id == tenant_id,
                CustomerVehicle.customer_id == customer_id,
                CustomerVehicle.voided_at.is_(None),
                CustomerVehicle.valid_to.is_(None),
            )
        )
        return list(rows.all())

    async def customers_of_vehicle(
        self, tenant_id: uuid.UUID, vehicle_id: uuid.UUID
    ) -> list[Customer]:
        rows = await self._session.scalars(
            select(Customer)
            .join(
                CustomerVehicle,
                and_(
                    CustomerVehicle.customer_id == Customer.id,
                    CustomerVehicle.tenant_id == Customer.tenant_id,
                ),
            )
            .where(
                Customer.tenant_id == tenant_id,
                Customer.voided_at.is_(None),
                CustomerVehicle.vehicle_id == vehicle_id,
                CustomerVehicle.voided_at.is_(None),
                CustomerVehicle.valid_to.is_(None),
            )
            .order_by(Customer.name, Customer.id)
        )
        return list(rows.all())

    # ── Estadísticas derivadas (§5.3) ─────────────────────────────────────────

    def _paid_per_job(self, tenant_id: uuid.UUID) -> Any:
        """Lo pagado neto vivo de cada job: solo pagos del servicio (M4), la devolución resta."""
        signed = case(
            (Payment.kind == PaymentKind.DEVOLUCION, -Payment.amount_cents),
            else_=Payment.amount_cents,
        )
        return (
            select(Payment.job_id.label("job_id"), func.sum(signed).label("paid"))
            .where(
                Payment.tenant_id == tenant_id,
                Payment.voided_at.is_(None),
                Payment.job_id.is_not(None),
                Payment.kind.in_(SERVICE_PAYMENT_KINDS),
            )
            .group_by(Payment.job_id)
            .subquery()
        )

    async def stats(
        self, tenant_id: uuid.UUID, customer_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, Stats]:
        """Lavados cobrados, facturado, última visita y deuda de cada cliente, derivados al leer.
        Un cliente sin jobs no aparece: quien llama le da `Stats()` (ceros y `None`)."""
        found: dict[uuid.UUID, Stats] = {}
        if not customer_ids:
            return found
        paid = self._paid_per_job(tenant_id)
        balance = _total() - func.coalesce(paid.c.paid, 0)
        is_wash = and_(Job.status.in_(_CLOSED), balance <= 0)
        stmt = (
            select(
                Job.customer_id,
                func.coalesce(func.sum(case((is_wash, 1), else_=0)), 0),
                func.coalesce(func.sum(case((is_wash, _total()), else_=0)), 0),
                func.max(Job.finished_at),
                func.coalesce(func.sum(case((balance > 0, balance), else_=0)), 0),
            )
            .outerjoin(paid, paid.c.job_id == Job.id)
            .where(
                Job.tenant_id == tenant_id,
                Job.voided_at.is_(None),
                Job.customer_id.in_(tuple(customer_ids)),
                Job.status.in_(BILLABLE),
            )
            .group_by(Job.customer_id)
        )
        for row in (await self._session.execute(stmt)).all():
            found[row[0]] = Stats(
                washes=int(row[1]),
                invoiced_cents=int(row[2]),
                last_visit_at=row[3],
                debt_cents=int(row[4]),
            )
        return found

    # ── Historial ─────────────────────────────────────────────────────────────

    def _history_stmt(self, tenant_id: uuid.UUID) -> Select[Any]:
        paid = self._paid_per_job(tenant_id)
        paid_value = func.coalesce(paid.c.paid, 0)
        return select(
            Job, paid_value.label("paid"), (_total() - paid_value).label("balance")
        ).outerjoin(paid, paid.c.job_id == Job.id)

    async def history(
        self, tenant_id: uuid.UUID, customer_id: uuid.UUID, *, limit: int, offset: int
    ) -> tuple[list[HistoryRow], int]:
        where = [
            Job.tenant_id == tenant_id,
            Job.customer_id == customer_id,
            Job.voided_at.is_(None),
        ]
        total = int(
            await self._session.scalar(select(func.count()).select_from(Job).where(*where)) or 0
        )
        stmt = (
            self._history_stmt(tenant_id)
            .where(*where)
            .order_by(func.coalesce(Job.finished_at, Job.arrived_at).desc(), Job.id)
            .limit(limit)
            .offset(offset)
        )
        rows = (await self._session.execute(stmt)).all()
        return [HistoryRow(r[0], int(r[1]), int(r[2])) for r in rows], total

    async def last_job_of_vehicle(
        self, tenant_id: uuid.UUID, vehicle_id: uuid.UUID
    ) -> HistoryRow | None:
        stmt = (
            self._history_stmt(tenant_id)
            .where(
                Job.tenant_id == tenant_id, Job.vehicle_id == vehicle_id, Job.voided_at.is_(None)
            )
            .order_by(func.coalesce(Job.finished_at, Job.arrived_at).desc(), Job.id)
            .limit(1)
        )
        row = (await self._session.execute(stmt)).first()
        return HistoryRow(row[0], int(row[1]), int(row[2])) if row is not None else None

    async def service_names(
        self, tenant_id: uuid.UUID, job_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, list[str]]:
        found: dict[uuid.UUID, list[str]] = {}
        if not job_ids:
            return found
        rows = await self._session.execute(
            select(JobItem.job_id, JobItem.service_name_snapshot)
            .where(
                JobItem.tenant_id == tenant_id,
                JobItem.job_id.in_(tuple(job_ids)),
                JobItem.voided_at.is_(None),
            )
            .order_by(JobItem.job_id, JobItem.position)
        )
        for job_id, name in rows.all():
            found.setdefault(job_id, []).append(name)
        return found
