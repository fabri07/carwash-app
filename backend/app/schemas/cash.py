"""Caja — FASE-7-CONTRATO §3.2. Todo importe es un entero en centavos (M9)."""

import datetime as dt
import uuid
from typing import Annotated

from pydantic import Field

from app.application.services.cash_service import (
    DaySummary,
    DebtLine,
    LedgerRow,
    MethodCash,
    TipLine,
    TipsBag,
)
from app.domain.enums import CashDirection, CashMovementKind, JobStatus, PaymentKind
from app.persistence.models.money import CashClosing
from app.schemas.bookings import MAX_AMOUNT_CENTS
from app.schemas.catalog import _Body
from app.schemas.common import CamelModel

#: Lo que hay en la caja puede ser 0 (apertura sin fondo); un importe de cobro nunca.
Cents = Annotated[int, Field(ge=0, le=MAX_AMOUNT_CENTS)]
Notes = Annotated[str, Field(max_length=500)]


class ClosingResponse(CamelModel):
    id: uuid.UUID
    business_date: dt.date
    payment_method_id: uuid.UUID
    opening_cents: int
    #: Lo que decía el sistema **al cerrar**: un cobro posterior no lo reescribe (M11).
    expected_cents: int
    counted_cents: int
    #: Contado − esperado. Positivo = sobrante; negativo = faltante. Se muestra, no se corrige.
    difference_cents: int
    notes: str | None
    voided: bool

    @classmethod
    def of(cls, c: CashClosing) -> "ClosingResponse":
        return cls(
            id=c.id,
            business_date=c.business_date,
            payment_method_id=c.payment_method_id,
            opening_cents=c.opening_cents,
            expected_cents=c.expected_cents,
            counted_cents=c.counted_cents,
            difference_cents=c.difference_cents,
            notes=c.notes,
            voided=c.voided_at is not None,
        )


class MethodCashResponse(CamelModel):
    payment_method_id: uuid.UUID
    code: str
    label: str
    entries_cents: int
    exits_cents: int
    #: Parte de `exits_cents` que es plata devuelta a clientes.
    refunds_cents: int
    net_cents: int
    commission_cents: int
    net_after_commission_cents: int
    closing: ClosingResponse | None

    @classmethod
    def of(cls, m: MethodCash) -> "MethodCashResponse":
        return cls(
            payment_method_id=m.payment_method_id,
            code=m.code,
            label=m.label,
            entries_cents=m.entries_cents,
            exits_cents=m.exits_cents,
            refunds_cents=m.refunds_cents,
            net_cents=m.net_cents,
            commission_cents=m.commission_cents,
            net_after_commission_cents=m.net_after_commission_cents,
            closing=ClosingResponse.of(m.closing) if m.closing is not None else None,
        )


class CashDayResponse(CamelModel):
    date: dt.date
    timezone: str
    #: Σ total pactado de los jobs terminados ese día (D7-5). Sin propinas.
    invoiced_cents: int
    invoiced_jobs: int
    #: Señas y saldos cobrados menos devoluciones. **Sin propinas.**
    collected_cents: int
    tips_cents: int
    #: Comisión de señas, saldos y propinas del día (D7-4: la de devoluciones va aparte).
    commissions_cents: int
    refund_commission_cents: int
    #: Entradas − salidas de todos los medios, propinas incluidas.
    cash_cents: int
    #: Caja del día − comisiones.
    net_cents: int
    #: El "debe" acumulado de cualquier fecha, al momento de la consulta.
    pending_cents: int
    pending_generated_cents: int
    debtors: int
    #: La parte del "debe" que ya es mora (retirados o cobrados con un cobro anulado): lo que
    #: queda es trabajo todavía en el mostrador.
    arrears_cents: int
    arrears_debtors: int
    methods: list[MethodCashResponse]
    #: Hay algún cierre en la historia: recién ahí "sin cerrar" es un aviso.
    uses_closings: bool

    @classmethod
    def of(cls, d: DaySummary) -> "CashDayResponse":
        return cls(
            date=d.day,
            timezone=d.timezone,
            invoiced_cents=d.invoiced_cents,
            invoiced_jobs=d.invoiced_jobs,
            collected_cents=d.collected_cents,
            tips_cents=d.tips_cents,
            commissions_cents=d.commissions_cents,
            refund_commission_cents=d.refund_commission_cents,
            cash_cents=d.cash_cents,
            net_cents=d.net_cents,
            pending_cents=d.pending_cents,
            pending_generated_cents=d.pending_generated_cents,
            debtors=d.debtors,
            arrears_cents=d.arrears_cents,
            arrears_debtors=d.arrears_debtors,
            methods=[MethodCashResponse.of(m) for m in d.methods],
            uses_closings=d.uses_closings,
        )


class MovementResponse(CamelModel):
    id: uuid.UUID
    occurred_at: dt.datetime
    direction: CashDirection
    kind: CashMovementKind
    amount_cents: int
    payment_method_id: uuid.UUID
    payment_method_label: str
    payment_id: uuid.UUID | None
    payment_kind: PaymentKind | None
    commission_cents: int | None
    job_id: uuid.UUID | None
    notes: str | None

    @classmethod
    def of(cls, r: LedgerRow) -> "MovementResponse":
        m, p = r.movement, r.payment
        return cls(
            id=m.id,
            occurred_at=m.occurred_at,
            direction=m.direction,
            kind=m.kind,
            amount_cents=m.amount_cents,
            payment_method_id=m.payment_method_id,
            payment_method_label=r.method_label,
            payment_id=m.payment_id,
            payment_kind=p.kind if p is not None else None,
            commission_cents=p.commission_cents if p is not None else None,
            job_id=p.job_id if p is not None else None,
            notes=m.notes,
        )


class TipLineResponse(CamelModel):
    payment_id: uuid.UUID
    job_id: uuid.UUID | None
    occurred_at: dt.datetime
    payment_method_id: uuid.UUID
    payment_method_label: str
    amount_cents: int
    commission_cents: int
    #: Solo los últimos 3 caracteres: la bolsa se comparte con el equipo.
    plate_masked: str | None

    @classmethod
    def of(cls, t: TipLine) -> "TipLineResponse":
        p = t.payment
        return cls(
            payment_id=p.id,
            job_id=p.job_id,
            occurred_at=p.occurred_at,
            payment_method_id=p.payment_method_id,
            payment_method_label=t.method_label,
            amount_cents=p.amount_cents,
            commission_cents=p.commission_cents,
            plate_masked=t.plate_masked,
        )


class TipMethodResponse(CamelModel):
    payment_method_id: uuid.UUID
    label: str
    gross_cents: int
    commission_cents: int
    net_cents: int


class TipsBagResponse(CamelModel):
    date_from: dt.date
    date_to: dt.date
    gross_cents: int
    commission_cents: int
    net_cents: int
    #: F7B (D7B-6): lo ya repartido (pagos al personal de reparto, pagados) y lo que queda.
    distributed_cents: int
    undistributed_cents: int
    by_method: list[TipMethodResponse]
    lines: list[TipLineResponse]
    truncated: bool

    @classmethod
    def of(cls, b: TipsBag) -> "TipsBagResponse":
        return cls(
            date_from=b.date_from,
            date_to=b.date_to,
            gross_cents=b.gross_cents,
            commission_cents=b.commission_cents,
            net_cents=b.net_cents,
            distributed_cents=b.distributed_cents,
            undistributed_cents=b.undistributed_cents,
            by_method=[
                TipMethodResponse(
                    payment_method_id=m.payment_method_id,
                    label=m.label,
                    gross_cents=m.gross_cents,
                    commission_cents=m.commission_cents,
                    net_cents=m.net_cents,
                )
                for m in b.by_method
            ],
            lines=[TipLineResponse.of(t) for t in b.lines],
            truncated=b.truncated,
        )


class DebtResponse(CamelModel):
    job_id: uuid.UUID
    #: `FINALIZADO` = todavía en el mostrador; `COBRADO`/`RETIRADO` = mora.
    status: JobStatus
    finished_at: dt.datetime | None
    customer_id: uuid.UUID | None
    customer_name: str | None
    vehicle_plate: str | None
    total_cents: int
    paid_cents: int
    balance_cents: int

    @classmethod
    def of(cls, d: DebtLine) -> "DebtResponse":
        j = d.row.job
        return cls(
            job_id=j.id,
            status=j.status,
            finished_at=j.finished_at,
            customer_id=j.customer_id,
            customer_name=d.customer_name,
            vehicle_plate=d.plate,
            total_cents=(
                j.base_price_cents + j.surcharge_cents - j.discount_cents - j.reward_discount_cents
            ),
            paid_cents=d.row.paid_cents,
            balance_cents=d.row.balance_cents,
        )


class CloseBody(_Body):
    business_date: dt.date
    payment_method_id: uuid.UUID
    opening_cents: Cents
    counted_cents: Cents
    notes: Notes | None = None


class VoidClosingBody(_Body):
    reason: Annotated[str, Field(min_length=1, max_length=300)]
