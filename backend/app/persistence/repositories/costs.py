"""Consultas de los costos — FASE-7B-CONTRATO §2 y §3.

**Una sola base con la caja (R3/R4):** los egresos del resultado salen de sus propias tablas por su
**fecha local** y los del libro por su instante; `egress_instant` (C4) hace que caigan en el mismo
día. Ningún importe pasa por `float` (R7).
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import ColumnElement, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enums import StaffPaymentStatus
from app.persistence.models.catalog import PaymentMethod
from app.persistence.models.costs import Employee, Expense, StaffPayment, Withdrawal
from app.persistence.models.money import CashMovement
from app.persistence.repositories.base import BaseRepository, one_or_none


@dataclass(frozen=True, slots=True)
class CategoryTotal:
    category: str
    amount_cents: int
    count: int


class ExpenseRepository(BaseRepository[Expense]):
    model = Expense

    async def by_key(self, tenant_id: uuid.UUID, key: str) -> Expense | None:
        return await one_or_none(
            self._session,
            select(Expense).where(Expense.tenant_id == tenant_id, Expense.idempotency_key == key),
        )

    async def any_for_update(self, tenant_id: uuid.UUID, id: uuid.UUID) -> Expense | None:
        """Incluye las anuladas: anular dos veces devuelve lo ya anulado, no un 404."""
        return await one_or_none(
            self._session,
            select(Expense)
            .where(Expense.tenant_id == tenant_id, Expense.id == id)
            .with_for_update()
            .execution_options(populate_existing=True),
        )

    def _filters(
        self,
        tenant_id: uuid.UUID,
        day_from: date,
        day_to: date,
        category: str | None,
        *,
        include_voided: bool = False,
    ) -> list[ColumnElement[bool]]:
        conditions = [
            *self._scope(tenant_id, include_voided),
            Expense.expense_date >= day_from,
            Expense.expense_date <= day_to,
        ]
        if category is not None:
            conditions.append(func.lower(Expense.category) == category.lower())
        return conditions

    async def page(
        self,
        tenant_id: uuid.UUID,
        day_from: date,
        day_to: date,
        category: str | None,
        *,
        limit: int,
        offset: int,
    ) -> tuple[list[tuple[Expense, str]], int]:
        conditions = self._filters(tenant_id, day_from, day_to, category, include_voided=True)
        total = int(
            await self._session.scalar(select(func.count()).select_from(Expense).where(*conditions))
            or 0
        )
        rows = (
            await self._session.execute(
                select(Expense, PaymentMethod.label)
                .join(
                    PaymentMethod,
                    and_(
                        PaymentMethod.id == Expense.payment_method_id,
                        PaymentMethod.tenant_id == Expense.tenant_id,
                    ),
                )
                .where(*conditions)
                .order_by(Expense.expense_date.desc(), Expense.created_at.desc(), Expense.id)
                .limit(limit)
                .offset(offset)
            )
        ).all()
        return [(r[0], r[1]) for r in rows], total

    async def row_of(self, tenant_id: uuid.UUID, id: uuid.UUID) -> tuple[Expense, str] | None:
        """Un gasto (anulado o no) con la etiqueta de su medio, por id (sin paginar)."""
        row = (
            await self._session.execute(
                select(Expense, PaymentMethod.label)
                .join(
                    PaymentMethod,
                    and_(
                        PaymentMethod.id == Expense.payment_method_id,
                        PaymentMethod.tenant_id == Expense.tenant_id,
                    ),
                )
                .where(Expense.tenant_id == tenant_id, Expense.id == id)
            )
        ).first()
        return None if row is None else (row[0], row[1])

    async def total(
        self, tenant_id: uuid.UUID, day_from: date, day_to: date
    ) -> tuple[int, list[CategoryTotal]]:
        """Σ de los gastos vivos del período y su desglose por categoría (sin distinguir
        mayúsculas, con la primera grafía que aparece)."""
        rows = (
            await self._session.execute(
                select(
                    func.min(Expense.category),
                    func.sum(Expense.amount_cents),
                    func.count(),
                )
                .where(*self._filters(tenant_id, day_from, day_to, None))
                .group_by(func.lower(Expense.category))
                .order_by(func.sum(Expense.amount_cents).desc(), func.min(Expense.category))
            )
        ).all()
        by_category = [CategoryTotal(r[0], int(r[1]), int(r[2])) for r in rows]
        return sum(c.amount_cents for c in by_category), by_category

    async def categories(
        self, tenant_id: uuid.UUID, *, limit: int, offset: int
    ) -> tuple[list[tuple[str, int]], int]:
        """Las categorías ya usadas (sugerencias), de la más usada a la menos."""
        grouped = (
            select(
                func.min(Expense.category).label("category"),
                func.count().label("uses"),
            )
            .where(*self._scope(tenant_id, False))
            .group_by(func.lower(Expense.category))
            .subquery()
        )
        total = int(await self._session.scalar(select(func.count()).select_from(grouped)) or 0)
        rows = (
            await self._session.execute(
                select(grouped.c.category, grouped.c.uses)
                .order_by(grouped.c.uses.desc(), grouped.c.category)
                .limit(limit)
                .offset(offset)
            )
        ).all()
        return [(r[0], int(r[1])) for r in rows], total


class WithdrawalRepository(BaseRepository[Withdrawal]):
    model = Withdrawal

    async def by_key(self, tenant_id: uuid.UUID, key: str) -> Withdrawal | None:
        return await one_or_none(
            self._session,
            select(Withdrawal).where(
                Withdrawal.tenant_id == tenant_id, Withdrawal.idempotency_key == key
            ),
        )

    async def any_for_update(self, tenant_id: uuid.UUID, id: uuid.UUID) -> Withdrawal | None:
        return await one_or_none(
            self._session,
            select(Withdrawal)
            .where(Withdrawal.tenant_id == tenant_id, Withdrawal.id == id)
            .with_for_update()
            .execution_options(populate_existing=True),
        )

    def _filters(
        self, tenant_id: uuid.UUID, day_from: date, day_to: date, *, include_voided: bool
    ) -> list[ColumnElement[bool]]:
        return [
            *self._scope(tenant_id, include_voided),
            Withdrawal.withdrawal_date >= day_from,
            Withdrawal.withdrawal_date <= day_to,
        ]

    async def page(
        self, tenant_id: uuid.UUID, day_from: date, day_to: date, *, limit: int, offset: int
    ) -> tuple[list[tuple[Withdrawal, str]], int]:
        conditions = self._filters(tenant_id, day_from, day_to, include_voided=True)
        total = int(
            await self._session.scalar(
                select(func.count()).select_from(Withdrawal).where(*conditions)
            )
            or 0
        )
        rows = (
            await self._session.execute(
                select(Withdrawal, PaymentMethod.label)
                .join(
                    PaymentMethod,
                    and_(
                        PaymentMethod.id == Withdrawal.payment_method_id,
                        PaymentMethod.tenant_id == Withdrawal.tenant_id,
                    ),
                )
                .where(*conditions)
                .order_by(
                    Withdrawal.withdrawal_date.desc(), Withdrawal.created_at.desc(), Withdrawal.id
                )
                .limit(limit)
                .offset(offset)
            )
        ).all()
        return [(r[0], r[1]) for r in rows], total

    async def row_of(self, tenant_id: uuid.UUID, id: uuid.UUID) -> tuple[Withdrawal, str] | None:
        row = (
            await self._session.execute(
                select(Withdrawal, PaymentMethod.label)
                .join(
                    PaymentMethod,
                    and_(
                        PaymentMethod.id == Withdrawal.payment_method_id,
                        PaymentMethod.tenant_id == Withdrawal.tenant_id,
                    ),
                )
                .where(Withdrawal.tenant_id == tenant_id, Withdrawal.id == id)
            )
        ).first()
        return None if row is None else (row[0], row[1])

    async def total(self, tenant_id: uuid.UUID, day_from: date, day_to: date) -> int:
        return int(
            await self._session.scalar(
                select(func.coalesce(func.sum(Withdrawal.amount_cents), 0)).where(
                    *self._filters(tenant_id, day_from, day_to, include_voided=False)
                )
            )
            or 0
        )


class EmployeeRepository(BaseRepository[Employee]):
    model = Employee

    async def page(
        self, tenant_id: uuid.UUID, *, include_inactive: bool, limit: int, offset: int
    ) -> tuple[list[Employee], int]:
        conditions = self._scope(tenant_id, include_inactive)
        total = int(
            await self._session.scalar(
                select(func.count()).select_from(Employee).where(*conditions)
            )
            or 0
        )
        rows = (
            await self._session.scalars(
                select(Employee)
                .where(*conditions)
                .order_by(func.lower(Employee.name), Employee.id)
                .limit(limit)
                .offset(offset)
            )
        ).all()
        return list(rows), total


class StaffPaymentRepository(BaseRepository[StaffPayment]):
    model = StaffPayment

    async def by_key(self, tenant_id: uuid.UUID, key: str) -> StaffPayment | None:
        return await one_or_none(
            self._session,
            select(StaffPayment).where(
                StaffPayment.tenant_id == tenant_id, StaffPayment.idempotency_key == key
            ),
        )

    async def any_for_update(self, tenant_id: uuid.UUID, id: uuid.UUID) -> StaffPayment | None:
        return await one_or_none(
            self._session,
            select(StaffPayment)
            .where(StaffPayment.tenant_id == tenant_id, StaffPayment.id == id)
            .with_for_update()
            .execution_options(populate_existing=True),
        )

    async def page(
        self,
        tenant_id: uuid.UUID,
        *,
        employee_id: uuid.UUID | None,
        status: StaffPaymentStatus | None,
        limit: int,
        offset: int,
    ) -> tuple[list[tuple[StaffPayment, str]], int]:
        conditions: list[ColumnElement[bool]] = [StaffPayment.tenant_id == tenant_id]
        if employee_id is not None:
            conditions.append(StaffPayment.employee_id == employee_id)
        if status is not None:
            conditions.append(StaffPayment.status == status)
        total = int(
            await self._session.scalar(
                select(func.count()).select_from(StaffPayment).where(*conditions)
            )
            or 0
        )
        rows = (
            await self._session.execute(
                select(StaffPayment, Employee.name)
                .join(
                    Employee,
                    and_(
                        Employee.id == StaffPayment.employee_id,
                        Employee.tenant_id == StaffPayment.tenant_id,
                    ),
                )
                .where(*conditions)
                .order_by(
                    StaffPayment.period_to.desc(), StaffPayment.created_at.desc(), StaffPayment.id
                )
                .limit(limit)
                .offset(offset)
            )
        ).all()
        return [(r[0], r[1]) for r in rows], total

    async def row_of(self, tenant_id: uuid.UUID, id: uuid.UUID) -> tuple[StaffPayment, str] | None:
        row = (
            await self._session.execute(
                select(StaffPayment, Employee.name)
                .join(
                    Employee,
                    and_(
                        Employee.id == StaffPayment.employee_id,
                        Employee.tenant_id == StaffPayment.tenant_id,
                    ),
                )
                .where(StaffPayment.tenant_id == tenant_id, StaffPayment.id == id)
            )
        ).first()
        return None if row is None else (row[0], row[1])

    def _paid_in(
        self, tenant_id: uuid.UUID, start: datetime, end: datetime
    ) -> list[ColumnElement[bool]]:
        return [
            StaffPayment.tenant_id == tenant_id,
            StaffPayment.voided_at.is_(None),
            StaffPayment.status == StaffPaymentStatus.PAGADO,
            StaffPayment.paid_at >= start,
            StaffPayment.paid_at < end,
        ]

    async def paid_total(self, tenant_id: uuid.UUID, start: datetime, end: datetime) -> int:
        """Σ de los pagos al personal ya pagados con `paid_at` en el período (R4)."""
        return int(
            await self._session.scalar(
                select(func.coalesce(func.sum(StaffPayment.amount_cents), 0)).where(
                    *self._paid_in(tenant_id, start, end)
                )
            )
            or 0
        )

    async def tips_distributed(self, tenant_id: uuid.UUID, start: datetime, end: datetime) -> int:
        """Lo repartido de la bolsa de propinas: pagos de reparto ya pagados en el período."""
        return int(
            await self._session.scalar(
                select(func.coalesce(func.sum(StaffPayment.amount_cents), 0)).where(
                    *self._paid_in(tenant_id, start, end), StaffPayment.is_tip_share.is_(True)
                )
            )
            or 0
        )

    async def pending_total(self, tenant_id: uuid.UUID) -> int:
        """Informativo: los compromisos que todavía no salieron de la caja."""
        return int(
            await self._session.scalar(
                select(func.coalesce(func.sum(StaffPayment.amount_cents), 0)).where(
                    StaffPayment.tenant_id == tenant_id,
                    StaffPayment.voided_at.is_(None),
                    StaffPayment.status == StaffPaymentStatus.PENDIENTE,
                )
            )
            or 0
        )

    async def tip_shares_overlapping(
        self,
        tenant_id: uuid.UUID,
        period_from: date,
        period_to: date,
        *,
        exclude_id: uuid.UUID | None = None,
    ) -> int:
        """Lo ya comprometido de la bolsa en un período: reparto vivo (pendiente o pagado) de
        cualquier período que se pise con éste. Conservador: nunca deja repartir de más (R8)."""
        conditions: list[Any] = [
            StaffPayment.tenant_id == tenant_id,
            StaffPayment.voided_at.is_(None),
            StaffPayment.is_tip_share.is_(True),
            StaffPayment.period_from <= period_to,
            StaffPayment.period_to >= period_from,
        ]
        if exclude_id is not None:
            conditions.append(StaffPayment.id != exclude_id)
        return int(
            await self._session.scalar(
                select(func.coalesce(func.sum(StaffPayment.amount_cents), 0)).where(*conditions)
            )
            or 0
        )


class EgressMovementRepository:
    """El movimiento de libro de cada egreso (a lo sumo uno vivo por origen: R2)."""

    _ORIGINS: dict[str, Any] = {
        "expense_id": CashMovement.expense_id,
        "withdrawal_id": CashMovement.withdrawal_id,
        "staff_payment_id": CashMovement.staff_payment_id,
    }

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def live_of(
        self, tenant_id: uuid.UUID, origin: str, origin_id: uuid.UUID
    ) -> CashMovement | None:
        return await one_or_none(
            self._session,
            select(CashMovement).where(
                CashMovement.tenant_id == tenant_id,
                self._ORIGINS[origin] == origin_id,
                CashMovement.voided_at.is_(None),
            ),
        )

    async def by_key(self, tenant_id: uuid.UUID, key: str) -> CashMovement | None:
        return await one_or_none(
            self._session,
            select(CashMovement).where(
                CashMovement.tenant_id == tenant_id, CashMovement.idempotency_key == key
            ),
        )
