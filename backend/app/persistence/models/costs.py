"""Costos mínimos — FASE-7B-CONTRATO §1: gastos, retiros del dueño, personal y sus pagos.

Todo importe es `BIGINT` en centavos con `CHECK > 0` (M9); el signo lo da el libro de caja, donde
cada uno de estos nace como una `SALIDA` (D7B-1). Las fechas son **locales del negocio**.

**Nombres cortos a propósito:** Postgres corta los identificadores en 63 caracteres y la FK
`(tenant_id, payment_method_id) → payment_methods` de `owner_withdrawals` o `employee_payments`
pasaba de eso; `withdrawals` y `staff_payments` entran justo.

**Anular** es `VoidableMixin` (ADR-0003): el registro queda con `void_reason` y el motivo de texto
se agrega a `notes` como `[anulado: …]`, igual que `CashService.void_closing`. Dar de baja a una
persona del personal es `DESACTIVADO` y **no** anula sus pagos.
"""

import uuid
from datetime import date, datetime

from sqlalchemy import BigInteger, Boolean, Date, DateTime, Index, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.enums import (
    STAFF_PAYMENT_MODALITY_ENUM,
    STAFF_PAYMENT_STATUS_ENUM,
    StaffPaymentModality,
    StaffPaymentStatus,
)
from app.persistence.db.base import TenantScopedModel
from app.persistence.models._constraints import (
    ALIVE,
    check,
    parent_key,
    pg_check,
    pg_enum,
    tenant_fk,
    tenant_index,
    voidable_table_args,
)

EXPENSES_IDEMPOTENCY_UNIQUE = "uq_expenses_tenant_id_idempotency_key"
WITHDRAWALS_IDEMPOTENCY_UNIQUE = "uq_withdrawals_tenant_id_idempotency_key"
STAFF_PAYMENTS_IDEMPOTENCY_UNIQUE = "uq_staff_payments_tenant_id_idempotency_key"

#: Largos de los textos libres (los valida el esquema de entrada; el CHECK es la segunda red).
CATEGORY_MAX = 40
DESCRIPTION_MAX = 200
CONCEPT_MAX = 200
NAME_MAX = 100


class Expense(TenantScopedModel):
    """Un gasto del negocio. Al cargarlo sale plata del medio elegido (D7B-1)."""

    __tablename__ = "expenses"
    __table_args__ = voidable_table_args(
        parent_key(),
        tenant_fk("payment_method_id", "payment_methods"),
        tenant_fk("actor_user_id", "users"),
        tenant_index("expenses", "payment_method_id"),
        tenant_index("expenses", "actor_user_id"),
        tenant_index("expenses", "expense_date"),
        UniqueConstraint("tenant_id", "idempotency_key"),
        check("amount_cents > 0", "importe_positivo"),
        check(f"length(category) BETWEEN 1 AND {CATEGORY_MAX}", "categoria_largo"),
    )

    #: Fecha **local** del negocio.
    expense_date: Mapped[date] = mapped_column(Date, nullable=False)
    #: Texto libre (D7B-4); las ya usadas se ofrecen como sugerencia, no hay tabla de categorías.
    category: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    amount_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    payment_method_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    actor_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class Withdrawal(TenantScopedModel):
    """Un retiro del dueño. **Nunca** entra al resultado operativo (R1)."""

    __tablename__ = "withdrawals"
    __table_args__ = voidable_table_args(
        parent_key(),
        tenant_fk("payment_method_id", "payment_methods"),
        tenant_fk("actor_user_id", "users"),
        tenant_index("withdrawals", "payment_method_id"),
        tenant_index("withdrawals", "actor_user_id"),
        tenant_index("withdrawals", "withdrawal_date"),
        UniqueConstraint("tenant_id", "idempotency_key"),
        check("amount_cents > 0", "importe_positivo"),
        check(f"length(concept) BETWEEN 1 AND {CONCEPT_MAX}", "concepto_largo"),
    )

    withdrawal_date: Mapped[date] = mapped_column(Date, nullable=False)
    #: El motivo del retiro. No se llama `reason` para no confundirlo con `void_reason`.
    concept: Mapped[str] = mapped_column(Text, nullable=False)
    amount_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    payment_method_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    actor_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class Employee(TenantScopedModel):
    """Una persona del personal que cobra (D7B-5). No es un usuario ni tiene permisos.

    Sin columna `status` (ADR-0003): la baja es `void_reason = DESACTIVADO`. `user_id` es un vínculo
    manual y opcional con el equipo con login de F4; no se sincroniza.
    """

    __tablename__ = "employees"
    __table_args__ = voidable_table_args(
        parent_key(),
        tenant_fk("user_id", "users"),
        tenant_index("employees", "user_id"),
        # Una persona viva por nombre (sin distinguir mayúsculas). Índice por expresión: no entra en
        # `unique_alive`, que solo conoce columnas.
        Index(
            "ux_employees_tenant_id_name_lower",
            "tenant_id",
            text("lower(name)"),
            unique=True,
            postgresql_where=text(ALIVE),
            sqlite_where=text(ALIVE),
        ),
        check(f"length(name) BETWEEN 1 AND {NAME_MAX}", "nombre_largo"),
    )

    name: Mapped[str] = mapped_column(Text, nullable=False)
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class StaffPayment(TenantScopedModel):
    """Un pago al personal. `PENDIENTE` es un compromiso: no mueve caja ni resultado (D7B-7)."""

    __tablename__ = "staff_payments"
    __table_args__ = voidable_table_args(
        parent_key(),
        tenant_fk("employee_id", "employees"),
        tenant_fk("payment_method_id", "payment_methods"),
        tenant_fk("actor_user_id", "users"),
        tenant_index("staff_payments", "employee_id"),
        tenant_index("staff_payments", "payment_method_id"),
        tenant_index("staff_payments", "actor_user_id"),
        tenant_index("staff_payments", "period_from"),
        UniqueConstraint("tenant_id", "idempotency_key"),
        check("amount_cents > 0", "importe_positivo"),
        check("period_to >= period_from", "periodo_coherente"),
        # Medio y fecha de pago van juntos; y solo un pago `PAGADO` los tiene.
        check("(paid_at IS NULL) = (payment_method_id IS NULL)", "pago_coherente"),
        pg_check("(status::text = 'PAGADO') = (paid_at IS NOT NULL)", "estado_coherente"),
    )

    employee_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    amount_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    period_from: Mapped[date] = mapped_column(Date, nullable=False)
    period_to: Mapped[date] = mapped_column(Date, nullable=False)
    modality: Mapped[StaffPaymentModality] = mapped_column(
        pg_enum(StaffPaymentModality, STAFF_PAYMENT_MODALITY_ENUM), nullable=False
    )
    status: Mapped[StaffPaymentStatus] = mapped_column(
        pg_enum(StaffPaymentStatus, STAFF_PAYMENT_STATUS_ENUM), nullable=False
    )
    #: D7B-6: el reparto de la bolsa de propinas es un pago al personal, no un `payments`.
    is_tip_share: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    payment_method_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    actor_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
