"""Dinero — FASE-3-CONTRATO §1.5. Todo en centavos `BIGINT` y puntos básicos (X3).

**[corregir]** R-O-026: un segundo cobro pisaba al primero. Acá los cobros son 1:N y el saldo,
el estado de pago y la seña pagada se DERIVAN de `payments` (X9): no hay columna que se
desincronice.
"""

import uuid
from datetime import date, datetime

from sqlalchemy import BigInteger, Date, DateTime, Integer, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.enums import (
    CASH_DIRECTION_ENUM,
    CASH_MOVEMENT_KIND_ENUM,
    PAYMENT_KIND_ENUM,
    CashDirection,
    CashMovementKind,
    PaymentKind,
)
from app.persistence.db.base import PGTEXTARRAY, TenantScopedModel
from app.persistence.models._constraints import (
    check,
    parent_key,
    pg_check,
    pg_enum,
    tenant_fk,
    tenant_index,
    unique_alive,
    voidable_table_args,
)

#: Un cobro nunca se duplica: reenviar con la misma clave choca acá.
PAYMENTS_IDEMPOTENCY_UNIQUE = "uq_payments_tenant_id_idempotency_key"
CASH_MOVEMENTS_IDEMPOTENCY_UNIQUE = "uq_cash_movements_tenant_id_idempotency_key"
CASH_CLOSINGS_IDEMPOTENCY_UNIQUE = "uq_cash_closings_tenant_id_idempotency_key"

#: A lo sumo un origen, y cada tipo de egreso exige el suyo (y solo el suyo). `kind::text` para no
#: usar un valor nuevo del enum en la misma transacción que lo agrega (como la 0012).
ORIGEN_COHERENTE_SQL = (
    "num_nonnulls(payment_id, expense_id, withdrawal_id, staff_payment_id) <= 1 "
    "AND (kind::text <> 'GASTO' OR expense_id IS NOT NULL) "
    "AND (kind::text <> 'RETIRO' OR withdrawal_id IS NOT NULL) "
    "AND (kind::text <> 'PAGO_EMPLEADO' OR staff_payment_id IS NOT NULL) "
    "AND (expense_id IS NULL OR kind::text = 'GASTO') "
    "AND (withdrawal_id IS NULL OR kind::text = 'RETIRO') "
    "AND (staff_payment_id IS NULL OR kind::text = 'PAGO_EMPLEADO')"
)


class Payment(TenantScopedModel):
    """Un cobro, seña o devolución. `amount_cents` siempre > 0: el signo lo da `kind`.

    La seña se cobra antes de que exista el job (R-O-030); al recibir el auto, el servicio
    vincula las señas del turno al job. Anular un cobro = `VoidableMixin` más el evento
    `PAYMENT_VOIDED` con motivo cuando el pago es de un job.
    """

    __tablename__ = "payments"
    __table_args__ = voidable_table_args(
        parent_key(),
        tenant_fk("job_id", "jobs"),
        tenant_fk("booking_id", "bookings"),
        tenant_fk("payment_method_id", "payment_methods"),
        tenant_fk("actor_user_id", "users"),
        tenant_index("payments", "job_id"),
        tenant_index("payments", "booking_id"),
        tenant_index("payments", "payment_method_id"),
        tenant_index("payments", "actor_user_id"),
        UniqueConstraint("tenant_id", "idempotency_key"),
        check("job_id IS NOT NULL OR booking_id IS NOT NULL", "con_job_o_turno"),
        check("amount_cents > 0", "importe_positivo"),
        check("commission_bps BETWEEN 0 AND 10000", "comision_bps_rango"),
        check("commission_cents >= 0", "comision_no_negativa"),
        # F7 (D7-1): una propina siempre es de un job (se reparte por el trabajo, no por el turno).
        check("kind <> 'PROPINA' OR job_id IS NOT NULL", "propina_con_job"),
    )

    job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    booking_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    #: `DEVOLUCION` resta.
    kind: Mapped[PaymentKind] = mapped_column(
        pg_enum(PaymentKind, PAYMENT_KIND_ENUM), nullable=False
    )
    amount_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    #: Nunca "A definir" (R-O-028).
    payment_method_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    #: Snapshot de la tasa del medio.
    commission_bps: Mapped[int] = mapped_column(Integer, nullable=False)
    #: SIEMPRE calculado; costo interno, no toca el precio al cliente (**[corregir]** C-5).
    commission_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    #: Del cliente.
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    actor_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    reference: Mapped[str | None] = mapped_column(Text, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    legacy_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: D-008.
    legacy_review_flags: Mapped[list[str] | None] = mapped_column(PGTEXTARRAY, nullable=True)


class CashMovement(TenantScopedModel):
    """Libro de caja mínimo. Apertura, cierre y arqueo son F7 ([abierto]).

    La comisión NO es un movimiento de caja. F7B agrega `kind`s por migración.
    """

    __tablename__ = "cash_movements"
    __table_args__ = voidable_table_args(
        tenant_fk("payment_method_id", "payment_methods"),
        tenant_fk("payment_id", "payments"),
        tenant_fk("actor_user_id", "users"),
        tenant_index("cash_movements", "payment_method_id"),
        tenant_index("cash_movements", "payment_id"),
        tenant_index("cash_movements", "actor_user_id"),
        # Un movimiento vivo por pago.
        unique_alive("cash_movements", "payment_id", where="payment_id IS NOT NULL"),
        # F7B: los egresos nacen de su propio registro, no de un `payments`. Un movimiento vivo
        # por origen (R2) y los nombres de FK entran en 63 caracteres (de ahí `staff_payment_id`).
        tenant_fk("expense_id", "expenses"),
        tenant_fk("withdrawal_id", "withdrawals"),
        tenant_fk("staff_payment_id", "staff_payments"),
        tenant_index("cash_movements", "expense_id"),
        tenant_index("cash_movements", "withdrawal_id"),
        tenant_index("cash_movements", "staff_payment_id"),
        unique_alive("cash_movements", "expense_id", where="expense_id IS NOT NULL"),
        unique_alive("cash_movements", "withdrawal_id", where="withdrawal_id IS NOT NULL"),
        unique_alive("cash_movements", "staff_payment_id", where="staff_payment_id IS NOT NULL"),
        UniqueConstraint("tenant_id", "idempotency_key"),
        check("amount_cents > 0", "importe_positivo"),
        pg_check(ORIGEN_COHERENTE_SQL, "origen_coherente"),
    )

    direction: Mapped[CashDirection] = mapped_column(
        pg_enum(CashDirection, CASH_DIRECTION_ENUM), nullable=False
    )
    kind: Mapped[CashMovementKind] = mapped_column(
        pg_enum(CashMovementKind, CASH_MOVEMENT_KIND_ENUM), nullable=False
    )
    amount_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    payment_method_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    payment_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    #: F7B: el origen de un egreso. A lo sumo uno de los cuatro (con `payment_id`) está cargado.
    expense_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    withdrawal_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    staff_payment_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    actor_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class CashClosing(TenantScopedModel):
    """Cierre y arqueo **opcional** de la caja de un medio de pago en un día (F7, D7-3).

    Es un registro, no un cálculo (M11): `expected_cents` es lo que decía el sistema **al cerrar**
    y no se reescribe aunque después entre un cobro; `difference_cents` (contado − esperado) se
    muestra, nunca se corrige solo. Corregir un cierre = anularlo y cargar otro.
    """

    __tablename__ = "cash_closings"
    __table_args__ = voidable_table_args(
        tenant_fk("payment_method_id", "payment_methods"),
        tenant_fk("actor_user_id", "users"),
        tenant_index("cash_closings", "payment_method_id"),
        tenant_index("cash_closings", "actor_user_id"),
        # Un cierre vivo por día y medio.
        unique_alive("cash_closings", "business_date", "payment_method_id"),
        UniqueConstraint("tenant_id", "idempotency_key"),
        check("opening_cents >= 0", "apertura_no_negativa"),
        check("counted_cents >= 0", "contado_no_negativo"),
        check("difference_cents = counted_cents - expected_cents", "diferencia_coherente"),
    )

    #: Fecha **local** del negocio.
    business_date: Mapped[date] = mapped_column(Date, nullable=False)
    payment_method_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    opening_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    #: Snapshot al cerrar: apertura + entradas − salidas vivas del medio en el día.
    expected_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    counted_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    difference_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    actor_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
