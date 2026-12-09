"""Caja del día, libro, bolsa de propinas, deuda y cierres — FASE-7-CONTRATO §3.2 y §5.1.

Todo importe es entero en centavos (M9) y todo "día" es **del negocio** (`tenants.timezone`, M8):
nunca el del navegador ni UTC. Las definiciones de facturado, cobrado, pendiente, comisiones y caja
viven **acá, una sola vez** (§5.1). Las consultas parten de la misma base que el libro de
movimientos (`CashRepository`), así el resumen y el libro no pueden diverger (M3).
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.application.services._base import ServiceBase, alive_unique, first_match, require_key
from app.application.services.agenda_service import LocalRange, check_day
from app.application.services.errors import (
    AlreadyExistsError,
    IdempotencyKeyReusedError,
    NotFoundError,
)
from app.domain.enums import CashDirection, CashMovementKind, PaymentKind
from app.domain.exceptions import GuardFailedError
from app.domain.job_state import require_reason
from app.domain.void import VoidReason
from app.persistence.db._savepoint import (
    SavepointConflictError,
    guarded_savepoint,
    unique_violation_classifier,
)
from app.persistence.models.customer import Customer, Vehicle
from app.persistence.models.job import Job
from app.persistence.models.money import (
    CASH_CLOSINGS_IDEMPOTENCY_UNIQUE,
    CashClosing,
    CashMovement,
    Payment,
)
from app.persistence.models.tenant import Tenant
from app.persistence.repositories.cash import BreakdownRow, CashRepository, DebtRow
from app.persistence.repositories.catalog import PaymentMethodRepository
from app.persistence.repositories.costs import StaffPaymentRepository
from app.persistence.repositories.inbox import InboxBookingRepository
from app.utils.datetime_utils import utcnow

#: Rango máximo de las consultas por fechas (§3.2).
MAX_RANGE_DAYS = 93
#: Tope de filas del CSV (§3.2); `truncated` se informa en un encabezado.
CSV_MAX_ROWS = 10_000
#: Largo máximo de `notes` (el del cuerpo de entrada); la anulación lo respeta.
NOTES_MAX = 500
#: Tope del detalle de la bolsa de propinas.
TIPS_DETAIL_CAP = 500

_COLLECTED = (PaymentKind.SENA, PaymentKind.SALDO)
_COMMISSIONED = (PaymentKind.SENA, PaymentKind.SALDO, PaymentKind.PROPINA)


_CLOSING_KEY = unique_violation_classifier(
    "closing_key",
    constraint=CASH_CLOSINGS_IDEMPOTENCY_UNIQUE,
    columns=("cash_closings.tenant_id", "cash_closings.idempotency_key"),
)


class ClosingExistsError(AlreadyExistsError):
    """Ya hay un cierre vivo de ese medio y ese día (409 `CLOSING_EXISTS`)."""


def mask_plate(plate: str | None) -> str | None:
    """Los últimos 3 caracteres (la bolsa de propinas no muestra la patente entera)."""
    if not plate:
        return None
    clean = plate.replace(" ", "")
    return "•••" + clean[-3:]


@dataclass(frozen=True, slots=True)
class MethodCash:
    payment_method_id: uuid.UUID
    code: str
    label: str
    entries_cents: int
    exits_cents: int
    commission_cents: int
    closing: CashClosing | None
    #: La parte de las salidas que es plata devuelta a clientes (el resto son egresos, F7B).
    refunds_cents: int = 0

    @property
    def net_cents(self) -> int:
        return self.entries_cents - self.exits_cents

    @property
    def net_after_commission_cents(self) -> int:
        return self.net_cents - self.commission_cents


@dataclass(frozen=True, slots=True)
class DaySummary:
    day: date
    timezone: str
    invoiced_cents: int
    invoiced_jobs: int
    collected_cents: int
    tips_cents: int
    commissions_cents: int
    #: Informativa (D7-4): la comisión de las devoluciones no entra al neto.
    refund_commission_cents: int
    cash_cents: int
    pending_cents: int
    pending_generated_cents: int
    debtors: int
    #: La parte del "debe" que ya es mora: el job se retiró (o quedó cobrado y le anularon el
    #: cobro) y debe plata. El resto es trabajo todavía en el mostrador.
    arrears_cents: int
    arrears_debtors: int
    methods: list[MethodCash]
    #: Hay algún cierre en la historia del negocio: recién ahí "sin cerrar" es un aviso.
    uses_closings: bool

    @property
    def net_cents(self) -> int:
        return self.cash_cents - self.commissions_cents


@dataclass(frozen=True, slots=True)
class PeriodTotals:
    """Lo que entra, por la **única** definición de §5.1: la usan el resumen del día y el resultado
    de la F7B, así no pueden divergir (R3/R4)."""

    collected_cents: int
    tips_cents: int
    commissions_cents: int
    #: Informativa (D7-4): la comisión de las devoluciones no entra al neto.
    refund_commission_cents: int
    #: Σ entradas − Σ salidas de todos los movimientos vivos (incluye los egresos de la F7B).
    cash_cents: int


def period_totals(rows: list[BreakdownRow]) -> PeriodTotals:
    collected = tips = commissions = refund_commission = cash = 0
    for r in rows:
        cash += r.amount_cents if r.direction == CashDirection.ENTRADA else -r.amount_cents
        if r.payment_kind in _COLLECTED:
            collected += r.amount_cents
        elif r.payment_kind == PaymentKind.DEVOLUCION:
            collected -= r.amount_cents
            refund_commission += r.commission_cents
        elif r.payment_kind == PaymentKind.PROPINA:
            tips += r.amount_cents
        if r.payment_kind in _COMMISSIONED:
            commissions += r.commission_cents
    return PeriodTotals(collected, tips, commissions, refund_commission, cash)


@dataclass(frozen=True, slots=True)
class LedgerRow:
    movement: CashMovement
    payment: Payment | None
    method_label: str


@dataclass(frozen=True, slots=True)
class TipLine:
    payment: Payment
    method_label: str
    plate_masked: str | None


@dataclass(frozen=True, slots=True)
class TipMethod:
    payment_method_id: uuid.UUID
    label: str
    gross_cents: int
    commission_cents: int

    @property
    def net_cents(self) -> int:
        return self.gross_cents - self.commission_cents


@dataclass(frozen=True, slots=True)
class TipsBag:
    date_from: date
    date_to: date
    gross_cents: int
    commission_cents: int
    by_method: list[TipMethod]
    lines: list[TipLine]
    truncated: bool
    #: F7B (D7B-6): lo ya repartido o comprometido de la bolsa: pagos al personal con `is_tip_share`
    #: vivos (pendientes o pagados) de períodos que se pisan con éste. Misma definición que el tope
    #: de reparto (R8), para que la pantalla y el servidor digan lo mismo.
    distributed_cents: int = 0

    @property
    def net_cents(self) -> int:
        return self.gross_cents - self.commission_cents

    @property
    def undistributed_cents(self) -> int:
        return max(0, self.net_cents - self.distributed_cents)


@dataclass(frozen=True, slots=True)
class DebtLine:
    row: DebtRow
    customer_name: str | None
    plate: str | None


@dataclass(frozen=True, slots=True)
class DebtsView:
    lines: list[DebtLine]
    #: Cuántos jobs deben (para paginar) y cuánto suman.
    count: int
    total_cents: int


@dataclass(frozen=True, slots=True)
class LedgerPage:
    rows: list[LedgerRow]
    total: int
    timezone: str
    truncated: bool = False


class CashService(ServiceBase):
    async def _tenant(self) -> Tenant:
        tenant = await self._session.get(Tenant, self._tenant_id)
        if tenant is None or tenant.voided_at is not None:  # pragma: no cover  # el del token
            raise NotFoundError("tenants", self._tenant_id)
        return tenant

    @staticmethod
    def _bounds(tz: str, day_from: date, day_to: date | None = None) -> tuple[datetime, datetime]:
        last = day_to or day_from
        check_day(day_from)
        check_day(last)
        if last < day_from:
            raise GuardFailedError("the range must end on or after it starts")
        if (last - day_from) > timedelta(days=MAX_RANGE_DAYS - 1):
            raise GuardFailedError(f"the range cannot be longer than {MAX_RANGE_DAYS} days")
        return LocalRange(day_from, end_day=last).instants(ZoneInfo(tz))

    # ── Resumen del día (§5.1) ────────────────────────────────────────────────

    async def day(self, day: date) -> DaySummary:
        await self._enter()
        tenant = await self._tenant()
        start, end = self._bounds(tenant.timezone, day)
        repo = CashRepository(self._session)
        rows = await repo.breakdown(self._tenant_id, start, end)

        totals = period_totals(rows)
        entries: dict[uuid.UUID, int] = {}
        exits: dict[uuid.UUID, int] = {}
        method_commission: dict[uuid.UUID, int] = {}
        refunds: dict[uuid.UUID, int] = {}
        for r in rows:
            bucket = entries if r.direction == CashDirection.ENTRADA else exits
            bucket[r.payment_method_id] = bucket.get(r.payment_method_id, 0) + r.amount_cents
            if r.payment_kind == PaymentKind.DEVOLUCION:
                refunds[r.payment_method_id] = refunds.get(r.payment_method_id, 0) + r.amount_cents
            if r.payment_kind in _COMMISSIONED:
                method_commission[r.payment_method_id] = (
                    method_commission.get(r.payment_method_id, 0) + r.commission_cents
                )

        closings = {c.payment_method_id: c for c in await repo.closings_of(self._tenant_id, day)}
        method_ids = set(entries) | set(exits) | set(closings)
        labels = await repo.method_labels(self._tenant_id, method_ids)
        methods = sorted(
            (
                MethodCash(
                    payment_method_id=m,
                    code=labels[m].code if m in labels else "",
                    label=labels[m].label if m in labels else "",
                    entries_cents=entries.get(m, 0),
                    exits_cents=exits.get(m, 0),
                    refunds_cents=refunds.get(m, 0),
                    commission_cents=method_commission.get(m, 0),
                    closing=closings.get(m),
                )
                for m in method_ids
            ),
            key=lambda x: (x.label, str(x.payment_method_id)),
        )
        invoiced, invoiced_jobs = await repo.invoiced(self._tenant_id, start, end)
        debt = await repo.debt_totals(self._tenant_id, start, end)
        return DaySummary(
            day=day,
            timezone=tenant.timezone,
            invoiced_cents=invoiced,
            invoiced_jobs=invoiced_jobs,
            collected_cents=totals.collected_cents,
            tips_cents=totals.tips_cents,
            commissions_cents=totals.commissions_cents,
            refund_commission_cents=totals.refund_commission_cents,
            cash_cents=totals.cash_cents,
            pending_cents=debt.total_cents,
            pending_generated_cents=debt.generated_cents,
            debtors=debt.count,
            arrears_cents=debt.arrears_cents,
            arrears_debtors=debt.arrears_count,
            methods=methods,
            uses_closings=await repo.any_closing(self._tenant_id),
        )

    # ── Libro de movimientos ──────────────────────────────────────────────────

    async def movements(
        self,
        day_from: date,
        day_to: date,
        *,
        payment_method_id: uuid.UUID | None = None,
        kind: CashMovementKind | None = None,
        limit: int,
        offset: int,
    ) -> LedgerPage:
        await self._enter()
        tenant = await self._tenant()
        start, end = self._bounds(tenant.timezone, day_from, day_to)
        rows, total = await CashRepository(self._session).movements(
            self._tenant_id,
            start,
            end,
            payment_method_id=payment_method_id,
            kind=kind,
            limit=limit,
            offset=offset,
        )
        return LedgerPage(
            rows=[LedgerRow(m, p, label) for m, p, label in rows],
            total=total,
            timezone=tenant.timezone,
        )

    async def movements_for_csv(
        self,
        day_from: date,
        day_to: date,
        *,
        payment_method_id: uuid.UUID | None = None,
        kind: CashMovementKind | None = None,
    ) -> LedgerPage:
        """Mismo filtro y mismo orden que el libro, sin paginar, con tope (`truncated`)."""
        page = await self.movements(
            day_from,
            day_to,
            payment_method_id=payment_method_id,
            kind=kind,
            limit=CSV_MAX_ROWS + 1,
            offset=0,
        )
        truncated = len(page.rows) > CSV_MAX_ROWS
        return LedgerPage(
            rows=page.rows[:CSV_MAX_ROWS],
            total=page.total,
            timezone=page.timezone,
            truncated=truncated,
        )

    # ── Bolsa común de propinas ───────────────────────────────────────────────

    async def tips(self, day_from: date, day_to: date) -> TipsBag:
        await self._enter()
        tenant = await self._tenant()
        start, end = self._bounds(tenant.timezone, day_from, day_to)
        repo = CashRepository(self._session)
        rows = await repo.tip_rows(self._tenant_id, start, end, limit=TIPS_DETAIL_CAP + 1)
        truncated = len(rows) > TIPS_DETAIL_CAP
        # Los totales salen de la misma base que el libro (M3), no del detalle recortado.
        totals = [
            r
            for r in await repo.breakdown(self._tenant_id, start, end)
            if r.payment_kind == PaymentKind.PROPINA
        ]
        labels = await repo.method_labels(self._tenant_id, {r.payment_method_id for r in totals})
        by_method = sorted(
            (
                TipMethod(
                    payment_method_id=r.payment_method_id,
                    label=labels[r.payment_method_id].label
                    if r.payment_method_id in labels
                    else "",
                    gross_cents=r.amount_cents,
                    commission_cents=r.commission_cents,
                )
                for r in totals
            ),
            key=lambda m: (m.label, str(m.payment_method_id)),
        )
        shown = rows[:TIPS_DETAIL_CAP]
        jobs = await self._jobs_of([p.job_id for p, _ in shown if p.job_id is not None])
        vehicles = await InboxBookingRepository(self._session).vehicles(
            {j.vehicle_id for j in jobs.values()}, self._tenant_id
        )
        lines = [
            TipLine(
                payment=p,
                method_label=label,
                plate_masked=mask_plate(
                    vehicles[jobs[p.job_id].vehicle_id].plate
                    if p.job_id in jobs and jobs[p.job_id].vehicle_id in vehicles
                    else None
                ),
            )
            for p, label in shown
        ]
        return TipsBag(
            date_from=day_from,
            date_to=day_to,
            gross_cents=sum(m.gross_cents for m in by_method),
            commission_cents=sum(m.commission_cents for m in by_method),
            by_method=by_method,
            lines=lines,
            truncated=truncated,
            distributed_cents=await StaffPaymentRepository(self._session).tip_shares_overlapping(
                self._tenant_id, day_from, day_to
            ),
        )

    async def _jobs_of(self, ids: list[uuid.UUID]) -> dict[uuid.UUID, Job]:
        if not ids:
            return {}
        result = await self._session.scalars(
            select(Job).where(Job.tenant_id == self._tenant_id, Job.id.in_(tuple(set(ids))))
        )
        return {j.id: j for j in result.all()}

    # ── Deuda ("debe") ────────────────────────────────────────────────────────

    async def debts(self, *, limit: int, offset: int) -> DebtsView:
        await self._enter()
        repo = CashRepository(self._session)
        now = utcnow()
        # El rango es irrelevante acá (solo se usan la suma y la cuenta de todos los deudores).
        totals = await repo.debt_totals(self._tenant_id, now, now)
        total_cents, count = totals.total_cents, totals.count
        rows = await repo.debts(self._tenant_id, limit=limit, offset=offset)
        inbox = InboxBookingRepository(self._session)
        customers: dict[uuid.UUID, Customer] = await inbox.customers(
            {r.job.customer_id for r in rows if r.job.customer_id is not None}, self._tenant_id
        )
        vehicles: dict[uuid.UUID, Vehicle] = await inbox.vehicles(
            {r.job.vehicle_id for r in rows}, self._tenant_id
        )
        lines = [
            DebtLine(
                row=r,
                customer_name=customers[r.job.customer_id].name
                if r.job.customer_id in customers
                else None,
                plate=vehicles[r.job.vehicle_id].plate if r.job.vehicle_id in vehicles else None,
            )
            for r in rows
        ]
        return DebtsView(lines=lines, count=count, total_cents=total_cents)

    # ── Apertura y cierre (D7-3) ──────────────────────────────────────────────

    async def close(
        self,
        *,
        business_date: date,
        payment_method_id: uuid.UUID,
        opening_cents: int,
        counted_cents: int,
        notes: str | None,
        idempotency_key: str,
    ) -> CashClosing:
        """Cierra la caja de un medio en un día. Guarda lo esperado **al cerrar** (M11)."""
        await self._enter()
        key = require_key(idempotency_key)
        if opening_cents < 0 or counted_cents < 0:
            raise GuardFailedError("opening and counted amounts cannot be negative")
        repo = CashRepository(self._session)

        def _replay(previous: CashClosing) -> CashClosing:
            """El mismo cierre reenviado (la cola offline) devuelve el guardado. Otra cosa con la
            misma clave —otro día, otro medio, otros importes, o un cierre ya anulado— no es un
            reenvío: devolver el anterior sería mentir (409 `CONFLICT`)."""
            if (
                previous.voided_at is not None
                or previous.business_date != business_date
                or previous.payment_method_id != payment_method_id
                or previous.opening_cents != opening_cents
                or previous.counted_cents != counted_cents
            ):
                raise IdempotencyKeyReusedError(key)
            return previous

        previous = await repo.closing_by_key(self._tenant_id, key)
        if previous is not None:
            return _replay(previous)
        tenant = await self._tenant()
        start, end = self._bounds(tenant.timezone, business_date)
        # `_require` excluye un medio dado de baja: no se cierra la caja de algo que ya no existe.
        await self._require(PaymentMethodRepository(self._session), payment_method_id)
        net = sum(
            r.amount_cents if r.direction == CashDirection.ENTRADA else -r.amount_cents
            for r in await repo.breakdown(self._tenant_id, start, end)
            if r.payment_method_id == payment_method_id
        )
        expected = opening_cents + net
        closing = CashClosing(
            tenant_id=self._tenant_id,
            business_date=business_date,
            payment_method_id=payment_method_id,
            opening_cents=opening_cents,
            expected_cents=expected,
            counted_cents=counted_cents,
            difference_cents=counted_cents - expected,
            notes=(notes or "").strip() or None,
            actor_user_id=self._actor(),
            idempotency_key=key,
        )
        try:
            async with guarded_savepoint(
                self._session,
                first_match(
                    alive_unique("cash_closings", "business_date", "payment_method_id"),
                    _CLOSING_KEY,
                ),
            ):
                self._session.add(closing)
                await self._session.flush()
        except SavepointConflictError as exc:
            # Dos pedidos con la misma clave en vuelo: el que perdió la carrera choca con el
            # único del día o con el de la clave, según cuál mire primero Postgres. Si el
            # ganador es SU cierre, es un reenvío y recibe el guardado, no un 409 ni un 500.
            winner = await repo.closing_by_key(self._tenant_id, key)
            if winner is not None:
                return _replay(winner)
            raise ClosingExistsError("a closing already exists for that day and method") from exc
        return closing

    async def void_closing(self, closing_id: uuid.UUID, *, reason: str) -> CashClosing:
        """Corregir un cierre = anularlo (`ERROR_DE_CARGA`) y cargar otro."""
        await self._enter()
        cleaned = require_reason(reason)
        closing = await self._session.scalar(
            select(CashClosing)
            .where(CashClosing.tenant_id == self._tenant_id, CashClosing.id == closing_id)
            .with_for_update()
        )
        if closing is None:
            raise NotFoundError("cash_closings", closing_id)
        if closing.voided_at is None:
            closing.voided_at = utcnow()
            closing.void_reason = VoidReason.ERROR_DE_CARGA
            tag = f"[anulado: {cleaned}]"
            room = NOTES_MAX - len(tag) - 1
            kept = (closing.notes or "")[: max(room, 0)].rstrip()
            closing.notes = f"{kept} {tag}".strip()
            await self._session.flush()
        return closing
