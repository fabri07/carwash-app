"""Costos mínimos — FASE-7B-CONTRATO §2. Todo importe es un entero en centavos (R7)."""

import datetime as dt
import uuid
from typing import Annotated

from pydantic import Field

from app.application.services.expense_service import ExpenseRow, WithdrawalRow
from app.application.services.result_service import ResultView
from app.application.services.staff_service import StaffPaymentRow
from app.domain.enums import StaffPaymentModality, StaffPaymentStatus
from app.persistence.models.costs import (
    CATEGORY_MAX,
    CONCEPT_MAX,
    DESCRIPTION_MAX,
    NAME_MAX,
    Employee,
)
from app.persistence.repositories.costs import CategoryTotal
from app.schemas.bookings import MAX_AMOUNT_CENTS
from app.schemas.catalog import _Body
from app.schemas.common import CamelModel, ErrorDetail

#: Un egreso nunca es 0 ni negativo (CHECK `> 0` en la base).
PositiveCents = Annotated[int, Field(gt=0, le=MAX_AMOUNT_CENTS)]
Notes = Annotated[str, Field(max_length=500)]


# ── Entradas ──────────────────────────────────────────────────────────────────


class ExpenseBody(_Body):
    expense_date: dt.date
    category: Annotated[str, Field(min_length=1, max_length=CATEGORY_MAX)]
    description: Annotated[str, Field(max_length=DESCRIPTION_MAX)] | None = None
    amount_cents: PositiveCents
    payment_method_id: uuid.UUID


class WithdrawalBody(_Body):
    withdrawal_date: dt.date
    concept: Annotated[str, Field(min_length=1, max_length=CONCEPT_MAX)]
    amount_cents: PositiveCents
    payment_method_id: uuid.UUID


class VoidBody(_Body):
    reason: Annotated[str, Field(min_length=1, max_length=300)]


class EmployeeBody(_Body):
    name: Annotated[str, Field(min_length=1, max_length=NAME_MAX)]
    user_id: uuid.UUID | None = None
    notes: Notes | None = None


class EmployeeUpdateBody(_Body):
    """Solo cambia lo que viene: `user_id: null` desvincula la cuenta."""

    name: Annotated[str, Field(min_length=1, max_length=NAME_MAX)] | None = None
    user_id: uuid.UUID | None = None
    notes: Notes | None = None


class StaffPaymentBody(_Body):
    employee_id: uuid.UUID
    amount_cents: PositiveCents
    period_from: dt.date
    period_to: dt.date
    modality: StaffPaymentModality
    is_tip_share: bool = False
    notes: Notes | None = None


class PayBody(_Body):
    payment_method_id: uuid.UUID
    paid_on: dt.date


# ── Salidas ───────────────────────────────────────────────────────────────────


class ExpenseResponse(CamelModel):
    id: uuid.UUID
    expense_date: dt.date
    category: str
    description: str | None
    amount_cents: int
    payment_method_id: uuid.UUID
    payment_method_label: str
    notes: str | None
    voided: bool

    @classmethod
    def of(cls, row: ExpenseRow) -> "ExpenseResponse":
        e = row.expense
        return cls(
            id=e.id,
            expense_date=e.expense_date,
            category=e.category,
            description=e.description,
            amount_cents=e.amount_cents,
            payment_method_id=e.payment_method_id,
            payment_method_label=row.method_label,
            notes=e.notes,
            voided=e.voided_at is not None,
        )


class ExpenseCategoryResponse(CamelModel):
    category: str
    uses: int


class WithdrawalResponse(CamelModel):
    id: uuid.UUID
    withdrawal_date: dt.date
    concept: str
    amount_cents: int
    payment_method_id: uuid.UUID
    payment_method_label: str
    notes: str | None
    voided: bool

    @classmethod
    def of(cls, row: WithdrawalRow) -> "WithdrawalResponse":
        w = row.withdrawal
        return cls(
            id=w.id,
            withdrawal_date=w.withdrawal_date,
            concept=w.concept,
            amount_cents=w.amount_cents,
            payment_method_id=w.payment_method_id,
            payment_method_label=row.method_label,
            notes=w.notes,
            voided=w.voided_at is not None,
        )


class EmployeeResponse(CamelModel):
    id: uuid.UUID
    name: str
    user_id: uuid.UUID | None
    notes: str | None
    #: `false` = dado de baja (`DESACTIVADO`, ADR-0003): no admite pagos nuevos.
    active: bool

    @classmethod
    def of(cls, e: Employee) -> "EmployeeResponse":
        return cls(
            id=e.id, name=e.name, user_id=e.user_id, notes=e.notes, active=e.voided_at is None
        )


class StaffPaymentResponse(CamelModel):
    id: uuid.UUID
    employee_id: uuid.UUID
    employee_name: str
    amount_cents: int
    period_from: dt.date
    period_to: dt.date
    modality: StaffPaymentModality
    status: StaffPaymentStatus
    is_tip_share: bool
    paid_at: dt.datetime | None
    payment_method_id: uuid.UUID | None
    notes: str | None
    voided: bool

    @classmethod
    def of(cls, row: StaffPaymentRow) -> "StaffPaymentResponse":
        p = row.payment
        return cls(
            id=p.id,
            employee_id=p.employee_id,
            employee_name=row.employee_name,
            amount_cents=p.amount_cents,
            period_from=p.period_from,
            period_to=p.period_to,
            modality=p.modality,
            status=p.status,
            is_tip_share=p.is_tip_share,
            paid_at=p.paid_at,
            payment_method_id=p.payment_method_id,
            notes=p.notes,
            voided=p.voided_at is not None,
        )


class CategoryTotalResponse(CamelModel):
    category: str
    amount_cents: int
    count: int

    @classmethod
    def of(cls, c: CategoryTotal) -> "CategoryTotalResponse":
        return cls(category=c.category, amount_cents=c.amount_cents, count=c.count)


class ResultResponse(CamelModel):
    """La cuenta entera, componente por componente, para que la pantalla muestre la fórmula."""

    date_from: dt.date
    date_to: dt.date
    timezone: str
    collected_cents: int
    tips_cents: int
    income_cents: int
    commissions_cents: int
    expenses_cents: int
    staff_paid_cents: int
    operating_result_cents: int
    #: Solo para el dueño (D7B-8): quien ve el resultado sin serlo recibe `null` en estos dos.
    withdrawals_cents: int | None
    available_cents: int | None
    #: Informativos (no entran a la cuenta).
    invoiced_cents: int
    staff_pending_cents: int
    expenses_by_category: list[CategoryTotalResponse]

    @classmethod
    def of(cls, r: ResultView, *, is_owner: bool) -> "ResultResponse":
        return cls(
            date_from=r.date_from,
            date_to=r.date_to,
            timezone=r.timezone,
            collected_cents=r.collected_cents,
            tips_cents=r.tips_cents,
            income_cents=r.income_cents,
            commissions_cents=r.commissions_cents,
            expenses_cents=r.expenses_cents,
            staff_paid_cents=r.staff_paid_cents,
            operating_result_cents=r.operating_result_cents,
            withdrawals_cents=r.withdrawals_cents if is_owner else None,
            available_cents=r.available_cents if is_owner else None,
            invoiced_cents=r.invoiced_cents,
            staff_pending_cents=r.staff_pending_cents,
            expenses_by_category=[CategoryTotalResponse.of(c) for c in r.expenses_by_category],
        )


class TipPoolExceededDetail(ErrorDetail):
    #: Lo que queda sin repartir en el período; solo con `TIP_POOL_EXCEEDED`.
    available_cents: int | None = None


class TipPoolExceededResponse(CamelModel):
    detail: TipPoolExceededDetail
