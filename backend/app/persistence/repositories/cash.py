"""Consultas de la caja — FASE-7-CONTRATO §3.2 y §5.1.

**Una sola base para todo (M3).** El libro de movimientos y el resumen del día salen del mismo
`FROM cash_movements ⟕ payments WHERE voided_at IS NULL AND occurred_at ∈ [start, end)`: no
pueden divergir. Ningún importe pasa por `float` (M9) y las comisiones se **suman ya calculadas**
por pago, nunca se recalculan sobre un total (M7).
"""

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import ColumnElement, Select, Subquery, and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.deposit import SERVICE_PAYMENT_KINDS
from app.domain.enums import CashDirection, CashMovementKind, JobStatus, PaymentKind
from app.persistence.models.catalog import PaymentMethod
from app.persistence.models.job import Job
from app.persistence.models.money import CashClosing, CashMovement, Payment

#: Un job "terminado" es el que se factura (D7-5) y el que puede deber.
BILLABLE_STATUSES = (JobStatus.FINALIZADO, JobStatus.COBRADO, JobStatus.RETIRADO)


@dataclass(frozen=True, slots=True)
class BreakdownRow:
    """Σ de los movimientos vivos de un medio, por tipo de pago y dirección."""

    payment_method_id: uuid.UUID
    payment_kind: PaymentKind | None  # `None`: un movimiento sin pago (ajuste)
    direction: CashDirection
    amount_cents: int
    commission_cents: int


#: Un job en estos estados ya salió del mostrador: lo que debe es mora, no un cobro en curso.
ARREARS_STATUSES = (JobStatus.COBRADO, JobStatus.RETIRADO)


@dataclass(frozen=True, slots=True)
class DebtTotals:
    total_cents: int
    count: int
    #: De los jobs terminados en el rango pedido.
    generated_cents: int
    #: La parte del total que es mora (`COBRADO`/`RETIRADO` con saldo).
    arrears_cents: int
    arrears_count: int


@dataclass(frozen=True, slots=True)
class DebtRow:
    job: Job
    paid_cents: int
    balance_cents: int


class CashRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ── Movimientos: la base común ────────────────────────────────────────────

    @staticmethod
    def _live_in_range(
        stmt: Select[Any], tenant_id: uuid.UUID, start: datetime, end: datetime
    ) -> Select[Any]:
        return stmt.where(
            CashMovement.tenant_id == tenant_id,
            CashMovement.voided_at.is_(None),
            CashMovement.occurred_at >= start,
            CashMovement.occurred_at < end,
        )

    @staticmethod
    def _join_payment(stmt: Select[Any]) -> Select[Any]:
        return stmt.select_from(CashMovement).outerjoin(
            Payment,
            and_(
                Payment.id == CashMovement.payment_id,
                Payment.tenant_id == CashMovement.tenant_id,
            ),
        )

    async def breakdown(
        self, tenant_id: uuid.UUID, start: datetime, end: datetime
    ) -> list[BreakdownRow]:
        stmt = self._join_payment(
            select(
                CashMovement.payment_method_id,
                Payment.kind,
                CashMovement.direction,
                func.sum(CashMovement.amount_cents),
                func.coalesce(func.sum(Payment.commission_cents), 0),
            )
        )
        stmt = self._live_in_range(stmt, tenant_id, start, end).group_by(
            CashMovement.payment_method_id, Payment.kind, CashMovement.direction
        )
        rows = (await self._session.execute(stmt)).all()
        return [
            BreakdownRow(
                payment_method_id=r[0],
                payment_kind=r[1],
                direction=r[2],
                amount_cents=int(r[3]),
                commission_cents=int(r[4]),
            )
            for r in rows
        ]

    async def movements(
        self,
        tenant_id: uuid.UUID,
        start: datetime,
        end: datetime,
        *,
        payment_method_id: uuid.UUID | None,
        kind: CashMovementKind | None,
        limit: int,
        offset: int,
    ) -> tuple[list[tuple[CashMovement, Payment | None, str]], int]:
        """El libro: del más nuevo al más viejo, con el pago y el medio de cada uno."""
        filters = []
        if payment_method_id is not None:
            filters.append(CashMovement.payment_method_id == payment_method_id)
        if kind is not None:
            filters.append(CashMovement.kind == kind)
        base = self._live_in_range(
            self._join_payment(select(CashMovement, Payment, PaymentMethod.label)).join(
                PaymentMethod,
                and_(
                    PaymentMethod.id == CashMovement.payment_method_id,
                    PaymentMethod.tenant_id == CashMovement.tenant_id,
                ),
            ),
            tenant_id,
            start,
            end,
        ).where(*filters)
        total = int(
            await self._session.scalar(
                self._live_in_range(
                    select(func.count()).select_from(CashMovement), tenant_id, start, end
                ).where(*filters)
            )
            or 0
        )
        rows = (
            await self._session.execute(
                base.order_by(CashMovement.occurred_at.desc(), CashMovement.id)
                .limit(limit)
                .offset(offset)
            )
        ).all()
        return [(r[0], r[1], r[2]) for r in rows], total

    async def method_labels(
        self, tenant_id: uuid.UUID, ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, PaymentMethod]:
        if not ids:
            return {}
        result = await self._session.scalars(
            select(PaymentMethod).where(
                PaymentMethod.tenant_id == tenant_id, PaymentMethod.id.in_(tuple(ids))
            )
        )
        return {m.id: m for m in result.all()}

    # ── Propinas ──────────────────────────────────────────────────────────────

    async def tip_rows(
        self, tenant_id: uuid.UUID, start: datetime, end: datetime, *, limit: int
    ) -> list[tuple[Payment, str]]:
        stmt = (
            select(Payment, PaymentMethod.label)
            .join(
                PaymentMethod,
                and_(
                    PaymentMethod.id == Payment.payment_method_id,
                    PaymentMethod.tenant_id == Payment.tenant_id,
                ),
            )
            .where(
                Payment.tenant_id == tenant_id,
                Payment.kind == PaymentKind.PROPINA,
                Payment.voided_at.is_(None),
                Payment.occurred_at >= start,
                Payment.occurred_at < end,
            )
            .order_by(Payment.occurred_at, Payment.id)
            .limit(limit)
        )
        return [(r[0], r[1]) for r in (await self._session.execute(stmt)).all()]

    # ── Facturado y deuda ─────────────────────────────────────────────────────

    @staticmethod
    def _total() -> ColumnElement[int]:
        return (
            Job.base_price_cents
            + Job.surcharge_cents
            - Job.discount_cents
            - Job.reward_discount_cents
        )

    def _paid_per_job(self, tenant_id: uuid.UUID) -> Subquery:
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

    async def invoiced(
        self, tenant_id: uuid.UUID, start: datetime, end: datetime
    ) -> tuple[int, int]:
        """(Σ total pactado, cantidad) de los jobs terminados en el rango (D7-5)."""
        row = (
            await self._session.execute(
                select(func.coalesce(func.sum(self._total()), 0), func.count()).where(
                    Job.tenant_id == tenant_id,
                    Job.voided_at.is_(None),
                    Job.status.in_(BILLABLE_STATUSES),
                    Job.finished_at >= start,
                    Job.finished_at < end,
                )
            )
        ).one()
        return int(row[0]), int(row[1])

    def _debts_stmt(self, tenant_id: uuid.UUID) -> tuple[Select[Any], ColumnElement[int]]:
        paid = self._paid_per_job(tenant_id)
        paid_value = func.coalesce(paid.c.paid, 0)
        balance = self._total() - paid_value
        stmt = (
            select(Job, paid_value.label("paid"), balance.label("balance"))
            .outerjoin(paid, paid.c.job_id == Job.id)
            .where(
                Job.tenant_id == tenant_id,
                Job.voided_at.is_(None),
                Job.status.in_(BILLABLE_STATUSES),
                balance > 0,
            )
        )
        return stmt, balance

    async def debts(self, tenant_id: uuid.UUID, *, limit: int, offset: int) -> list[DebtRow]:
        stmt, _ = self._debts_stmt(tenant_id)
        rows = (
            await self._session.execute(
                stmt.order_by(Job.finished_at, Job.id).limit(limit).offset(offset)
            )
        ).all()
        return [DebtRow(job=r[0], paid_cents=int(r[1]), balance_cents=int(r[2])) for r in rows]

    async def debtor_ids(self, tenant_id: uuid.UUID) -> set[uuid.UUID]:
        """Clientes en mora: el "debe" de Caja sin lo que todavía no se retiró."""
        stmt, _ = self._debts_stmt(tenant_id)
        sub = stmt.subquery()
        result = await self._session.scalars(
            select(sub.c.customer_id)
            .where(sub.c.customer_id.is_not(None), sub.c.status.in_(ARREARS_STATUSES))
            .distinct()
        )
        return set(result.all())

    async def debt_totals(
        self, tenant_id: uuid.UUID, start: datetime, end: datetime
    ) -> "DebtTotals":
        """Σ y cantidad del "debe", lo generado por los jobs terminados en el rango y la parte que
        ya es **mora** (el job se retiró, o quedó cobrado y le anularon el cobro)."""
        stmt, _ = self._debts_stmt(tenant_id)
        sub = stmt.subquery()
        generated = case(
            (and_(sub.c.finished_at >= start, sub.c.finished_at < end), sub.c.balance), else_=0
        )
        arrears = sub.c.status.in_(ARREARS_STATUSES)
        row = (
            await self._session.execute(
                select(
                    func.coalesce(func.sum(sub.c.balance), 0),
                    func.count(),
                    func.coalesce(func.sum(generated), 0),
                    func.coalesce(func.sum(case((arrears, sub.c.balance), else_=0)), 0),
                    func.coalesce(func.sum(case((arrears, 1), else_=0)), 0),
                )
            )
        ).one()
        return DebtTotals(*(int(v) for v in row))

    # ── Cierres ───────────────────────────────────────────────────────────────

    async def closings_of(self, tenant_id: uuid.UUID, day: date) -> list[CashClosing]:
        result = await self._session.scalars(
            select(CashClosing).where(
                CashClosing.tenant_id == tenant_id,
                CashClosing.business_date == day,
                CashClosing.voided_at.is_(None),
            )
        )
        return list(result.all())

    async def any_closing(self, tenant_id: uuid.UUID) -> bool:
        found = await self._session.scalar(
            select(CashClosing.id)
            .where(CashClosing.tenant_id == tenant_id, CashClosing.voided_at.is_(None))
            .limit(1)
        )
        return found is not None

    async def closing_by_key(self, tenant_id: uuid.UUID, key: str) -> CashClosing | None:
        result: CashClosing | None = await self._session.scalar(
            select(CashClosing).where(
                CashClosing.tenant_id == tenant_id, CashClosing.idempotency_key == key
            )
        )
        return result
