"""El lavado — FASE-3-CONTRATO §2.2 y §4.

`job_events` es la fuente de verdad; `jobs.status` y los `*_at` son su caché. Cada operación:

1. toma el job (o el turno, al recibir) con `SELECT … FOR UPDATE`;
2. **después** del lock, busca la clave de idempotencia en `job_events`. Si existe y es de
   esta misma operación sobre este mismo job, devuelve el resultado anterior sin efectos; si
   es de otra, `IdempotencyKeyReusedError`;
3. valida la transición con `app.domain.job_state.apply_event` (whitelist) y las guardas;
4. muta y escribe su `job_events` con `occurred_at` del cliente, `actor_user_id` y la clave.

**Idempotencia ante la carrera.** Dos reenvíos concurrentes con la misma clave compiten por
el lock del job (o del turno): el segundo espera, y al obtenerlo su lectura de la clave ya ve
el evento del primero (READ COMMITTED: cada sentencia ve lo comiteado antes de empezar). El
alta de un walk-in no tiene fila que bloquear: ahí la red es `UNIQUE (tenant_id,
idempotency_key)`. El INSERT va en un SAVEPOINT (`_savepoint.guarded_savepoint`); si choca, se
relee el evento ganador y se devuelve su job. En ningún caso la violación llega como 500.

Los eventos encadenados derivan su clave de la del llamador: `f"{key}:settled"` (cobro
completo al finalizar, cobrar, anular o ajustar) y `f"{key}:retained"` (retención de la seña al
cancelar por demora).

Orden de locks: job → turno. `receive` toma el turno y crea el job (no hay job que bloquear).

**Carga retrospectiva** (FASE-6-CONTRATO §3.3, D6-3): `record_retrospective` compone los mismos
métodos de arriba (recibir, iniciar, finalizar, cobrar) con las horas reales que tipeó el operador;
mientras corre, el job nace `RETROSPECTIVA` y cada evento lleva `{"manual_entry": true}`. No hay
una segunda máquina de estados: las transiciones y las guardas son las de siempre.

Transacción: del llamador. Ante cualquier excepción, rollback; el servicio no deja nada a medias
a propósito, pero tampoco lo deshace.
"""

import uuid
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, NamedTuple

import sentry_sdk
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.services._base import (
    ServiceBase,
    alive_unique,
    as_aware,
    first_match,
    require_instant,
    require_key,
)
from app.application.services._items import catalog_items
from app.application.services._payments import PaymentInput, create_payment, void_payment_row
from app.application.services.errors import (
    IdempotencyKeyReusedError,
    NotFoundError,
    OwnerRequiredError,
    QuoteAlreadyUsedError,
)
from app.application.services.loyalty_sync import (
    LoyaltyLedger,
    lock_reward_customers,
    release_reward_card,
    sync_job,
)
from app.domain.booking_state import BookingAction, next_booking_status
from app.domain.delay import arrival_delay_min
from app.domain.deposit import SERVICE_PAYMENT_KINDS, balance_due, net_paid, total_agreed
from app.domain.enums import (
    Channel,
    DirtLevel,
    JobEntryMode,
    JobEventType,
    JobStatus,
    PaymentKind,
    PricingMode,
    QuoteStatus,
    RewardStatus,
)
from app.domain.exceptions import GuardFailedError, InvalidAmountError
from app.domain.job_state import (
    apply_event,
    check_delay_cancellation,
    require_reason,
    retention_is_active,
)
from app.domain.loyalty import Item, is_expired, reward_discount
from app.domain.void import VoidReason
from app.observability.logger import get_logger
from app.persistence.db._savepoint import (
    SavepointConflictError,
    guarded_savepoint,
    unique_violation_classifier,
)
from app.persistence.models.agenda import Booking
from app.persistence.models.job import (
    JOB_EVENTS_IDEMPOTENCY_UNIQUE,
    JOBS_QUOTE_UNIQUE,
    Job,
    JobEvent,
    JobInspection,
    JobItem,
)
from app.persistence.models.loyalty import Reward
from app.persistence.models.money import Payment
from app.persistence.repositories.agenda import BookingItemRepository, BookingRepository
from app.persistence.repositories.catalog import (
    PaymentMethodRepository,
    ResourceRepository,
    VehicleSizeRepository,
)
from app.persistence.repositories.customers import CustomerRepository, VehicleRepository
from app.persistence.repositories.jobs import (
    JobEventRepository,
    JobInspectionRepository,
    JobItemRepository,
    JobRepository,
)
from app.persistence.repositories.money import PaymentRepository, deposits_paid
from app.persistence.repositories.quotes import QuoteRepository
from app.persistence.repositories.user_repository import UserRepository

#: Mismo margen que `OccurredBody.FUTURE_SKEW`: un reloj apenas adelantado se acota, no se rechaza.
_FUTURE_SKEW = timedelta(minutes=5)
_EVENT_KEY = unique_violation_classifier(
    "job_event_key",
    constraint=JOB_EVENTS_IDEMPOTENCY_UNIQUE,
    columns=("job_events.tenant_id", "job_events.idempotency_key"),
)

#: Una cotización se usa en un solo job (F3): la red final ante la carrera.
_QUOTE = alive_unique("jobs", "quote_id")

_J = JobStatus
_E = JobEventType

#: Estados cerrados: una devolución no puede dejarlos con saldo > 0 (A11).
_SETTLED_STATUSES = frozenset({_J.COBRADO, _J.RETIRADO})
#: Eventos que cambian lo que un trabajo aporta a las promos (FASE-7C §1.2).
_LOYALTY_EVENTS = frozenset(
    {
        _E.JOB_SETTLED,
        _E.PAYMENT_RECORDED,
        _E.PAYMENT_VOIDED,
        _E.JOB_PICKED_UP,
        _E.CUSTOMER_ASSIGNED,
        _E.REWARD_REMOVED,
    }
)
logger = get_logger(__name__)
#: Un cliente con un job en estos estados ya tuvo un servicio: puede retirar con deuda (C2).
_PREVIOUS_SERVICE_STATUSES = frozenset({_J.COBRADO, _J.RETIRADO})
#: La propina se deja con el trabajo terminado (F7, D7-1).
_TIP_STATUSES = frozenset({_J.FINALIZADO, _J.COBRADO, _J.RETIRADO})


def settled_key(key: str) -> str:
    return f"{key}:settled"


def pickup_key(key: str) -> str:
    return f"{key}:pickup"


def retained_key(key: str) -> str:
    return f"{key}:retained"


def reward_key(key: str) -> str:
    return f"{key}:reward"


def _total_of(job: Job) -> int:
    return total_agreed(
        job.base_price_cents,
        job.surcharge_cents,
        job.discount_cents,
        job.reward_discount_cents,
    )


@dataclass(frozen=True, slots=True)
class RetroPayment:
    """El cobro de una carga retrospectiva. `amount_cents` `None` = el saldo completo."""

    payment_method_id: uuid.UUID
    amount_cents: int | None = None
    reference: str | None = None


class _Line(NamedTuple):
    """Una línea del job: snapshot del turno o del catálogo, con la modalidad del servicio."""

    service_id: uuid.UUID
    name: str
    duration_min: int
    price_cents: int
    pricing_mode: PricingMode


class JobService(ServiceBase):
    def __init__(
        self, session: AsyncSession, tenant_id: uuid.UUID, actor_user_id: uuid.UUID | None
    ) -> None:
        super().__init__(session, tenant_id, actor_user_id)
        self._jobs = JobRepository(session)
        self._events = JobEventRepository(session)
        self._bookings = BookingRepository(session)
        self._payments = PaymentRepository(session)
        #: Solo `record_retrospective` lo enciende, y solo mientras corre.
        self._manual = False

    # ── Lectura ───────────────────────────────────────────────────────────────

    async def get(self, job_id: uuid.UUID) -> Job:
        await self._enter()
        return await self._require(self._jobs, job_id)

    async def items(self, job_id: uuid.UUID) -> list[JobItem]:
        """Los servicios del job, en orden (adenda C1)."""
        await self._enter()
        await self._require(self._jobs, job_id)
        return await JobItemRepository(self._session).list_for_job(job_id, self._tenant_id)

    async def history(self, job_id: uuid.UUID) -> list[JobEvent]:
        await self._enter()
        await self._require(self._jobs, job_id)
        return await self._events.list_for_job(job_id, self._tenant_id)

    async def balance(self, job_id: uuid.UUID) -> int:
        """Saldo derivado (X9): total pactado − pagos netos vivos. Negativo = a favor."""
        await self._enter()
        return await self._balance(await self._require(self._jobs, job_id))

    async def _balance(self, job: Job) -> int:
        total = _total_of(job)
        return balance_due(total, await self._lines(job))

    async def _lines(self, job: Job) -> list[tuple[PaymentKind, int, bool]]:
        payments = await self._payments.list_for_job(job.id, self._tenant_id)
        return [(p.kind, p.amount_cents, p.voided_at is not None) for p in payments]

    # ── Piezas comunes ────────────────────────────────────────────────────────

    async def _replay(
        self, key: str, job_id: uuid.UUID, event_type: JobEventType
    ) -> JobEvent | None:
        """El evento previo con esta clave, si es de la misma operación sobre el mismo job."""
        event = await self._events.get_by_key(key, self._tenant_id)
        if event is None:
            return None
        if event.job_id != job_id or event.event_type != event_type:
            raise IdempotencyKeyReusedError(key)
        return event

    def _with_manual(self, metadata: dict[str, Any] | None) -> dict[str, Any]:
        """Marca el evento como carga manual cuando corre una carga retrospectiva (D6-3)."""
        merged = dict(metadata or {})
        if self._manual:
            merged["manual_entry"] = True
        return merged

    async def _record(
        self,
        job: Job,
        event_type: JobEventType,
        *,
        key: str,
        occurred_at: datetime,
        metadata: dict[str, Any] | None = None,
        changes: dict[str, Any] | None = None,
    ) -> JobEvent:
        """Valida con el dominio, aplica `changes` al job y escribe el evento, juntos.

        Todo dentro del SAVEPOINT: si la clave choca (otra operación ya la usó), se revierte
        también la mutación del job y el llamador recibe `IdempotencyKeyReusedError`.
        """
        target = apply_event(job.status, event_type)
        event = JobEvent(
            tenant_id=self._tenant_id,
            job_id=job.id,
            event_type=event_type,
            from_status=job.status if target is not None else None,
            to_status=target,
            occurred_at=occurred_at,
            actor_user_id=self._actor(),
            idempotency_key=key,
            event_metadata=self._with_manual(metadata),
        )
        try:
            async with guarded_savepoint(self._session, _EVENT_KEY):
                for name, value in (changes or {}).items():
                    setattr(job, name, value)
                if target is not None:
                    job.status = target
                self._session.add(event)
        except SavepointConflictError as exc:
            raise IdempotencyKeyReusedError(key) from exc
        if event_type in _LOYALTY_EVENTS:
            await self._sync_loyalty(job)
        return event

    async def _sync_loyalty(self, job: Job) -> None:
        """FASE-7C §1.2: en un SAVEPOINT propio. Si falla, el cobro se guarda igual y el dueño
        lo corrige con «Recalcular»."""
        await self._safely(
            job.id, sync_job(self._session, self._tenant_id, self._actor_user_id, job)
        )

    async def _safely(self, job_id: uuid.UUID, work: Coroutine[Any, Any, None]) -> None:
        await self._session.flush()
        try:
            async with self._session.begin_nested():
                await work
        except Exception as exc:  # el cobro no depende de los sellos
            logger.error("loyalty.sync_failed", job_id=str(job_id), error=type(exc).__name__)
            sentry_sdk.capture_exception(exc)

    async def _settle_if_paid(self, job: Job, key: str, occurred_at: datetime) -> None:
        """`JOB_SETTLED` encadenado: `FINALIZADO` con saldo derivado == 0 pasa a `COBRADO`."""
        if job.status != _J.FINALIZADO or await self._balance(job) != 0:
            return
        await self._record(
            job,
            _E.JOB_SETTLED,
            key=settled_key(key),
            occurred_at=occurred_at,
            changes={"settled_at": occurred_at},
        )

    async def _lock_job(self, job_id: uuid.UUID) -> Job:
        return await self._lock(self._jobs, job_id)

    async def _lock_booking_of(self, job: Job) -> Booking | None:
        if job.booking_id is None:
            return None
        return await self._lock(self._bookings, job.booking_id)

    # ── Recepción ─────────────────────────────────────────────────────────────

    async def receive(
        self,
        *,
        idempotency_key: str,
        arrived_at: datetime,
        booking_id: uuid.UUID | None = None,
        vehicle_id: uuid.UUID | None = None,
        vehicle_size_id: uuid.UUID | None = None,
        service_ids: Sequence[uuid.UUID] = (),
        customer_id: uuid.UUID | None = None,
        channel: Channel | None = None,
        resource_id: uuid.UUID | None = None,
        quote_id: uuid.UUID | None = None,
        responsible_user_id: uuid.UUID | None = None,
        notes: str | None = None,
    ) -> Job:
        """`JOB_RECEIVED` (∅ → `PRESENTE`, siempre: **[corregir]** R-O-001).

        Los servicios **se suman** (adenda C1): el job lleva un ítem por servicio y
        `base_price_cents` es la suma.

        **Con turno** (`booking_id`): idempotente por turno (si ya tiene job, lo devuelve);
        copia los ítems del turno y su seña. El camino de la cotización lo decide el
        **snapshot del turno** (F13), no el `pricing_mode` vivo del servicio: un turno con
        `quote_id` exige esa cotización `ACEPTADO` (y solo esa: un `quote_id` distinto se
        rechaza, F3), y su ítem toma el precio y la duración acordados.
        `arrival_delay_min` con signo; turno → `RECIBIDO`; las señas del turno pasan a apuntar
        al job. El vehículo es el del turno o el que se pasa (la web no exige patente, el job sí).

        **Walk-in**: exige vehículo, tamaño, al menos un servicio y canal; precios del catálogo.
        El ítem `A_COTIZAR` (a lo sumo uno) toma precio y duración de la cotización `ACEPTADO`
        que se pase. La cotización tiene que ser **suelta** (`booking_id IS NULL`, F3): la de un
        turno se usa recibiendo el turno.

        Una cotización se usa en **un** job vivo (`ux_jobs_tenant_id_quote_id`, F3): reusarla
        es `QuoteAlreadyUsedError`, también ante la carrera.
        """
        await self._enter()
        key = require_key(idempotency_key)
        require_instant(arrived_at)
        responsible = responsible_user_id or self._actor()
        await self._require(UserRepository(self._session), responsible)
        if resource_id is not None:
            await self._require(ResourceRepository(self._session), resource_id)
        if vehicle_id is not None:
            await self._require(VehicleRepository(self._session), vehicle_id)
        if booking_id is not None:
            return await self._receive_booking(
                key, arrived_at, booking_id, vehicle_id, resource_id, quote_id, responsible, notes
            )
        return await self._receive_walk_in(
            key,
            arrived_at,
            vehicle_id=vehicle_id,
            vehicle_size_id=vehicle_size_id,
            service_ids=service_ids,
            customer_id=customer_id,
            channel=channel,
            resource_id=resource_id,
            quote_id=quote_id,
            responsible=responsible,
            notes=notes,
        )

    async def _replayed_receive(self, key: str) -> Job | None:
        event = await self._events.get_by_key(key, self._tenant_id)
        if event is None:
            return None
        if event.event_type != _E.JOB_RECEIVED:
            raise IdempotencyKeyReusedError(key)
        return await self._require(self._jobs, event.job_id, include_voided=True)

    async def _accepted_quote(
        self,
        quote_id: uuid.UUID | None,
        service_id: uuid.UUID,
        vehicle_size_id: uuid.UUID,
        *,
        booking_id: uuid.UUID | None,
    ) -> tuple[int, int]:
        """`A_COTIZAR` no se recibe sin cotización `ACEPTADO` (D-006, C-17). Devuelve el
        precio y la duración acordados.

        `booking_id`: el turno que se recibe, o `None` en un walk-in. La cotización tiene que
        ser la de ese turno, y la de un walk-in tiene que ser suelta (F3).
        """
        if quote_id is None:
            raise GuardFailedError("a quoted service needs an accepted quote to be received")
        quote = await self._require(QuoteRepository(self._session), quote_id)
        if booking_id is None and quote.booking_id is not None:
            raise GuardFailedError(
                "the quote belongs to a booking: receive the booking, not a walk-in"
            )
        if booking_id is not None and quote.booking_id != booking_id:
            raise GuardFailedError("the quote is not the booking's quote")
        if quote.status != QuoteStatus.ACEPTADO:
            raise GuardFailedError(f"the quote is {quote.status}, not ACEPTADO")
        if quote.service_id != service_id or quote.vehicle_size_id != vehicle_size_id:
            raise GuardFailedError("the quote is for another service or vehicle size")
        # CHECK cotizado_completo
        assert quote.agreed_price_cents is not None and quote.agreed_duration_min is not None
        return quote.agreed_price_cents, quote.agreed_duration_min

    async def _receive_booking(
        self,
        key: str,
        arrived_at: datetime,
        booking_id: uuid.UUID,
        vehicle_id: uuid.UUID | None,
        resource_id: uuid.UUID | None,
        quote_id: uuid.UUID | None,
        responsible: uuid.UUID,
        notes: str | None,
    ) -> Job:
        booking = await self._lock(self._bookings, booking_id)
        replayed = await self._replayed_receive(key)
        if replayed is not None:
            if replayed.booking_id != booking.id:
                raise IdempotencyKeyReusedError(key)
            return replayed
        existing = await self._jobs.find_by_booking(booking.id, self._tenant_id)
        if existing is not None:
            return existing  # recibir es idempotente por turno (**[corregir]** R-O-010)

        booking_target = next_booking_status(booking.status, BookingAction.RECEIVE)
        if quote_id is not None and quote_id != booking.quote_id:
            raise GuardFailedError("the quote is not the booking's quote")
        # F13: el snapshot del turno decide, no el `pricing_mode` vivo del servicio (el
        # catálogo puede cambiar entre la reserva y la llegada).
        lines = [
            _Line(
                item.service_id,
                item.service_name_snapshot,
                item.duration_min,
                item.price_cents,
                item.pricing_mode,
            )
            for item in await BookingItemRepository(self._session).list_for_booking(
                booking.id, self._tenant_id
            )
        ]
        # Desde la F4 todo ítem tiene precio base: el ítem a cotizar se reconoce por su modalidad.
        quoted_ids = {
            line.service_id for line in lines if line.pricing_mode == PricingMode.A_COTIZAR
        }
        if booking.quote_id is not None:
            quote = await self._require(QuoteRepository(self._session), booking.quote_id)
            # La cotización tiene que ser del servicio a cotizar (si no, pisaría el precio de un
            # ítem de catálogo).
            if quoted_ids != {quote.service_id}:
                raise GuardFailedError("the quote is for another service")
            agreed_price, agreed_duration = await self._accepted_quote(
                booking.quote_id,
                quote.service_id,
                booking.vehicle_size_id,
                booking_id=booking.id,
            )
            lines = [
                line._replace(duration_min=agreed_duration, price_cents=agreed_price)
                if line.service_id == quote.service_id
                else line
                for line in lines
            ]
        elif quoted_ids:
            raise GuardFailedError("the booking has a service to be quoted but no quote")
        if not lines:
            raise GuardFailedError("the booking has no price to receive it with")
        vehicle = vehicle_id or booking.vehicle_id
        if vehicle is None:
            raise GuardFailedError("a job needs a vehicle: the booking has none")

        scheduled_at = as_aware(booking.start_at)
        target = apply_event(None, _E.JOB_RECEIVED)
        assert target is not None
        job = Job(
            tenant_id=self._tenant_id,
            booking_id=booking.id,
            quote_id=booking.quote_id,
            customer_id=booking.customer_id,
            vehicle_id=vehicle,
            vehicle_size_id=booking.vehicle_size_id,
            resource_id=resource_id or booking.resource_id,
            responsible_user_id=responsible,
            channel=booking.channel,
            status=target,
            base_price_cents=sum(line.price_cents for line in lines),
            deposit_required_cents=booking.deposit_required_cents,
            scheduled_at=scheduled_at,
            arrived_at=arrived_at,
            arrival_delay_min=arrival_delay_min(scheduled_at, arrived_at),
            notes=notes,
        )
        try:
            async with guarded_savepoint(self._session, first_match(_EVENT_KEY, _QUOTE)):
                self._session.add(job)
                await self._session.flush()
                self._add_items(job, lines)
                await self._record_received(job, key, arrived_at, booking=booking)
        except SavepointConflictError as exc:
            if exc.constraint == JOBS_QUOTE_UNIQUE:
                raise QuoteAlreadyUsedError("the quote is already used by another job") from exc
            # Con el turno bloqueado, un reenvío de ESTE turno ya se devolvió arriba: la
            # clave la usó otra operación.
            raise IdempotencyKeyReusedError(key) from exc
        booking.status = booking_target
        if booking.vehicle_id is None:
            booking.vehicle_id = vehicle
        # Las señas se cobran antes de que exista el job (R-O-030): ahora apuntan a él.
        for payment in await self._payments.lock_unlinked_for_booking(booking.id, self._tenant_id):
            payment.job_id = job.id
        await self._session.flush()
        return job

    def _add_items(self, job: Job, lines: Sequence[_Line]) -> None:
        """Los ítems del job (adenda C1), en el orden del turno o del pedido."""
        for position, line in enumerate(lines):
            self._session.add(
                JobItem(
                    tenant_id=self._tenant_id,
                    job_id=job.id,
                    service_id=line.service_id,
                    position=position,
                    service_name_snapshot=line.name,
                    duration_min=line.duration_min,
                    pricing_mode=line.pricing_mode,
                    price_cents=line.price_cents,
                )
            )

    async def _record_received(
        self, job: Job, key: str, arrived_at: datetime, *, booking: Booking | None
    ) -> None:
        metadata: dict[str, Any] = {"source": "BOOKING" if booking is not None else "WALK_IN"}
        if booking is not None:
            metadata["booking_id"] = str(booking.id)
        await self._events.add(
            JobEvent(
                tenant_id=self._tenant_id,
                job_id=job.id,
                event_type=_E.JOB_RECEIVED,
                from_status=None,
                to_status=job.status,
                occurred_at=arrived_at,
                actor_user_id=self._actor(),
                idempotency_key=key,
                event_metadata=self._with_manual(metadata),
            )
        )

    async def _receive_walk_in(
        self,
        key: str,
        arrived_at: datetime,
        *,
        vehicle_id: uuid.UUID | None,
        vehicle_size_id: uuid.UUID | None,
        service_ids: Sequence[uuid.UUID],
        customer_id: uuid.UUID | None,
        channel: Channel | None,
        resource_id: uuid.UUID | None,
        quote_id: uuid.UUID | None,
        responsible: uuid.UUID,
        notes: str | None,
    ) -> Job:
        replayed = await self._replayed_receive(key)
        if replayed is not None:
            return replayed
        if vehicle_id is None or vehicle_size_id is None or not service_ids or channel is None:
            raise GuardFailedError("a walk-in needs vehicle, vehicle size, service and channel")
        await self._require(VehicleSizeRepository(self._session), vehicle_size_id)
        if customer_id is not None:
            await self._require(CustomerRepository(self._session), customer_id)
        # Un walk-in no lleva seña (no hay turno): el % que guardan los ítems no se usa.
        items = await catalog_items(
            self._session,
            self._tenant_id,
            service_ids,
            vehicle_size_id,
            deposit_bps=0,
            quoted_without_base=True,
        )
        quoted = next((item for item in items if item.quoted), None)
        lines: list[_Line] = []
        for item in items:
            if item is quoted:
                price, duration = await self._accepted_quote(
                    quote_id, item.service_id, vehicle_size_id, booking_id=None
                )
                lines.append(_Line(item.service_id, item.name, duration, price, item.pricing_mode))
            else:
                lines.append(
                    _Line(
                        item.service_id,
                        item.name,
                        item.duration_min,
                        item.price_cents,
                        item.pricing_mode,
                    )
                )

        target = apply_event(None, _E.JOB_RECEIVED)
        assert target is not None
        job = Job(
            tenant_id=self._tenant_id,
            quote_id=quote_id if quoted is not None else None,
            customer_id=customer_id,
            vehicle_id=vehicle_id,
            vehicle_size_id=vehicle_size_id,
            resource_id=resource_id,
            responsible_user_id=responsible,
            channel=channel,
            status=target,
            base_price_cents=sum(line.price_cents for line in lines),
            arrived_at=arrived_at,
            notes=notes,
            entry_mode=JobEntryMode.RETROSPECTIVA if self._manual else JobEntryMode.EN_VIVO,
        )
        try:
            async with guarded_savepoint(self._session, first_match(_EVENT_KEY, _QUOTE)):
                self._session.add(job)
                await self._session.flush()
                self._add_items(job, lines)
                await self._record_received(job, key, arrived_at, booking=None)
        except SavepointConflictError as exc:
            # Carrera: otro reenvío con la misma clave comiteó primero. Gana el suyo (el
            # único de la cotización puede saltar antes que el de la clave: el job se inserta
            # primero, por eso se mira la clave antes de culpar a la cotización).
            replayed = await self._replayed_receive(key)
            if replayed is not None:
                return replayed
            if exc.constraint == JOBS_QUOTE_UNIQUE:
                raise QuoteAlreadyUsedError("the quote is already used by another job") from exc
            raise  # pragma: no cover  # clave ajena que la ganadora revirtió
        return job

    # ── Transiciones ──────────────────────────────────────────────────────────

    async def start(self, job_id: uuid.UUID, *, idempotency_key: str, occurred_at: datetime) -> Job:
        """`PRESENTE → EN_PROCESO`. No exige inspección (D-007)."""
        return await self._simple(
            job_id, _E.JOB_STARTED, idempotency_key, occurred_at, "started_at"
        )

    async def pick_up(
        self, job_id: uuid.UUID, *, idempotency_key: str, occurred_at: datetime
    ) -> Job:
        """`COBRADO, FINALIZADO → RETIRADO`. No es obligatorio: quedarse en `COBRADO` es
        "terminado sin retirar" (D-003).

        **Retirar con deuda** (adenda C2, respuesta 4 del dueño): con saldo derivado > 0
        (desde `FINALIZADO`, o desde un `COBRADO` al que le anularon un cobro, C3), solo si el
        job tiene cliente y el cliente ya tuvo otro servicio **pagado**: otro job vivo `COBRADO`
        o `RETIRADO` con saldo <= 0. Un cliente nuevo no se lleva el auto debiendo, tampoco
        anulando un cobro. El evento guarda `balance_due_cents`; la deuda se cobra después
        con `record_payment`.

        Un `FINALIZADO` sin deuda (saldo a favor) no se retira: primero se devuelve y pasa a
        `COBRADO`, así ningún job llega a `RETIRADO` salteando el cierre del cobro.
        """
        await self._enter()
        key = require_key(idempotency_key)
        require_instant(occurred_at)
        job = await self._lock_job(job_id)
        if await self._replay(key, job.id, _E.JOB_PICKED_UP) is not None:
            return job
        apply_event(job.status, _E.JOB_PICKED_UP)
        metadata: dict[str, Any] = {}
        balance = await self._balance(job)
        if job.status == _J.FINALIZADO and balance <= 0:
            raise GuardFailedError(
                "a FINALIZADO job without a balance due is refunded and settled before pick-up"
            )
        if balance > 0:
            if not await self._has_paid_previous_service(job):
                raise GuardFailedError(
                    "a first-time customer cannot pick up the vehicle with a balance due"
                )
            metadata["balance_due_cents"] = balance
        await self._record(
            job,
            _E.JOB_PICKED_UP,
            key=key,
            occurred_at=occurred_at,
            metadata=metadata,
            changes={"picked_up_at": occurred_at},
        )
        return job

    async def _has_paid_previous_service(self, job: Job) -> bool:
        """¿El cliente del job tuvo otro servicio cerrado y pagado? (adenda C2)."""
        if job.customer_id is None:
            return False
        others = await self._jobs.list_other_for_customer(
            job.customer_id, _PREVIOUS_SERVICE_STATUSES, self._tenant_id, excluding=job.id
        )
        for other in others:
            if _total_of(other) > 0 and await self._balance(other) <= 0:
                return True
        return False

    async def _simple(
        self,
        job_id: uuid.UUID,
        event_type: JobEventType,
        idempotency_key: str,
        occurred_at: datetime,
        timestamp_field: str,
    ) -> Job:
        await self._enter()
        key = require_key(idempotency_key)
        require_instant(occurred_at)
        job = await self._lock_job(job_id)
        if await self._replay(key, job.id, event_type) is not None:
            return job
        await self._record(
            job,
            event_type,
            key=key,
            occurred_at=occurred_at,
            changes={timestamp_field: occurred_at},
        )
        return job

    async def finish(
        self, job_id: uuid.UUID, *, idempotency_key: str, occurred_at: datetime
    ) -> Job:
        """`EN_PROCESO → FINALIZADO`, separado del cobro (**[corregir]** R-O-026). El turno
        pasa a `ATENDIDO`; si el saldo ya es 0, encadena `JOB_SETTLED`."""
        await self._enter()
        key = require_key(idempotency_key)
        require_instant(occurred_at)
        job = await self._lock_job(job_id)
        if await self._replay(key, job.id, _E.JOB_FINISHED) is not None:
            return job
        apply_event(job.status, _E.JOB_FINISHED)  # valida antes de tocar el turno
        booking = await self._lock_booking_of(job)
        booking_target = (
            next_booking_status(booking.status, BookingAction.JOB_FINISHED)
            if booking is not None
            else None
        )
        await self._record(
            job,
            _E.JOB_FINISHED,
            key=key,
            occurred_at=occurred_at,
            changes={"finished_at": occurred_at},
        )
        if booking is not None and booking_target is not None:
            booking.status = booking_target
        await self._settle_if_paid(job, key, occurred_at)
        await self._session.flush()
        return job

    async def cancel_for_delay(
        self,
        job_id: uuid.UUID,
        *,
        idempotency_key: str,
        occurred_at: datetime,
        reason: str | None = None,
    ) -> Job:
        """`PRESENTE → CANCELADO_DEMORA` (acción humana, D-001.2).

        Guardas: el job tiene turno (un walk-in no se cancela por demora) y la demora,
        **recalculada con el `occurred_at` del evento**, supera la tolerancia del negocio
        (`tolerance_min` de `tenant_settings`).
        Un `FINALIZADO` no se cancela (**[corregir]** R-O-016, C-7). El turno pasa a
        `CANCELADO_DEMORA` y se emite `DEPOSIT_RETAINED` con las señas cobradas (aunque sean
        0: la auditoría queda completa y la reversión tiene contra qué ir).

        F2: con cobros `SALDO` vivos (netos de devoluciones) se rechaza: primero se anulan o se
        devuelven. Si no, esa plata quedaría atrapada en un job que ya no cobra ni anula.
        """
        await self._enter()
        key = require_key(idempotency_key)
        require_instant(occurred_at)
        job = await self._lock_job(job_id)
        if await self._replay(key, job.id, _E.JOB_CANCELLED_DELAY) is not None:
            return job
        apply_event(job.status, _E.JOB_CANCELLED_DELAY)
        scheduled_at = as_aware(job.scheduled_at) if job.scheduled_at is not None else None
        tolerance_min = (await self._settings()).tolerance_min
        delay = check_delay_cancellation(scheduled_at, occurred_at, tolerance_min)
        payments = await self._payments.list_for_job(job.id, self._tenant_id)
        live = [p for p in payments if p.voided_at is None]
        balance_paid = sum(p.amount_cents for p in live if p.kind == PaymentKind.SALDO) - sum(
            p.amount_cents for p in live if p.kind == PaymentKind.DEVOLUCION
        )
        if balance_paid > 0:
            raise GuardFailedError(
                "the job has live balance payments: void or refund them before cancelling "
                "for delay"
            )
        booking = await self._lock_booking_of(job)
        assert booking is not None  # scheduled_at NN ⇒ el job vino de un turno
        booking_target = next_booking_status(booking.status, BookingAction.JOB_CANCELLED_DELAY)
        metadata: dict[str, Any] = {"delay_min": delay, "tolerance_min": tolerance_min}
        if reason is not None and reason.strip():
            metadata["reason"] = reason.strip()
        reward = await self._job_reward(job)
        if reward is not None:  # el premio vuelve antes de que el trabajo quede cancelado
            await self._release_reward(
                job, reward, key=reward_key(key), occurred_at=occurred_at, reason=None
            )
        await self._record(
            job, _E.JOB_CANCELLED_DELAY, key=key, occurred_at=occurred_at, metadata=metadata
        )
        booking.status = booking_target
        retained = deposits_paid(payments)
        await self._record(
            job,
            _E.DEPOSIT_RETAINED,
            key=retained_key(key),
            occurred_at=occurred_at,
            metadata={"amount_cents": retained},
        )
        await self._session.flush()
        return job

    async def reverse_retention(
        self, job_id: uuid.UUID, *, idempotency_key: str, occurred_at: datetime, reason: str
    ) -> Job:
        """`DEPOSIT_RETENTION_REVERSED`: motivo obligatorio (CHECK en la base) y actor. Exige
        una retención vigente; es un evento nuevo, nunca un `UPDATE` (D-001.5). Adónde va la
        plata (devolución, crédito) es la pregunta 5 del dueño: acá solo se audita."""
        await self._enter()
        key = require_key(idempotency_key)
        require_instant(occurred_at)
        job = await self._lock_job(job_id)
        if await self._replay(key, job.id, _E.DEPOSIT_RETENTION_REVERSED) is not None:
            return job
        apply_event(job.status, _E.DEPOSIT_RETENTION_REVERSED)
        cleaned = require_reason(reason)
        events = await self._events.list_for_job(job.id, self._tenant_id)
        if not retention_is_active(e.event_type for e in events):
            raise GuardFailedError("there is no active deposit retention to reverse")
        retained = next(e for e in reversed(events) if e.event_type == _E.DEPOSIT_RETAINED)
        await self._record(
            job,
            _E.DEPOSIT_RETENTION_REVERSED,
            key=key,
            occurred_at=occurred_at,
            metadata={
                "reason": cleaned,
                "amount_cents": retained.event_metadata.get("amount_cents", 0),
                "retained_event_id": str(retained.id),
            },
        )
        return job

    # ── Dinero ────────────────────────────────────────────────────────────────

    async def record_payment(
        self, job_id: uuid.UUID, payment: PaymentInput, *, kind: PaymentKind = PaymentKind.SALDO
    ) -> Payment:
        """Un cobro más (1:N, **[corregir]** R-O-026: un segundo cobro suma, no pisa).

        `SALDO` entra a caja; `DEVOLUCION` sale (resta del pagado). La seña es del turno
        (`BookingService.confirm_deposit`). Comisión con la tasa snapshot del medio. Si deja
        saldo 0 en `FINALIZADO`, encadena `JOB_SETTLED`. No en `CANCELADO_DEMORA`.

        Guardas de importe:

        - `SALDO` no supera el saldo pendiente (F8; el contrato deja "rechazar o confirmar" y
          la confirmación explícita es UI de F7). Un `RETIRADO` con deuda (C2) o un cerrado
          con un cobro anulado (C3) tiene pendiente > 0 y lo cobra sin cambiar de estado.
        - `DEVOLUCION` no supera lo pagado neto vivo del job (F1), y en `COBRADO`/`RETIRADO`
          no puede dejar saldo > 0 (A11): devolver plata no crea deuda. Devolver un saldo a
          favor (negativo) hasta 0 sí se puede.
        """
        await self._enter()
        key = require_key(payment.idempotency_key)
        require_instant(payment.occurred_at)
        if kind == PaymentKind.SENA:
            raise GuardFailedError("a deposit is recorded on the booking, not on the job")
        if kind not in SERVICE_PAYMENT_KINDS:
            raise GuardFailedError("a tip is recorded with record_tip, not as a payment (M4)")
        job = await self._lock_job(job_id)
        event = await self._replay(key, job.id, _E.PAYMENT_RECORDED)
        if event is not None:
            replayed = await self._payment_of(event)
            if replayed.kind not in SERVICE_PAYMENT_KINDS:
                raise IdempotencyKeyReusedError(key)
            return replayed
        apply_event(job.status, _E.PAYMENT_RECORDED)
        await self._check_amount(job, kind, payment.amount_cents)
        method = await self._require(
            PaymentMethodRepository(self._session), payment.payment_method_id
        )
        recorded = await create_payment(
            self._session,
            self._tenant_id,
            self._actor(),
            method,
            payment,
            kind=kind,
            job_id=job.id,
        )
        await self._record(
            job,
            _E.PAYMENT_RECORDED,
            key=key,
            occurred_at=payment.occurred_at,
            metadata={
                "payment_id": str(recorded.id),
                "amount_cents": recorded.amount_cents,
                "kind": kind.value,
            },
        )
        await self._settle_if_paid(job, key, payment.occurred_at)
        await self._session.flush()
        return recorded

    async def record_tip(self, job_id: uuid.UUID, payment: PaymentInput) -> Payment:
        """Una propina (D-013, D7-1): un cobro **aparte** del servicio, con su medio y su comisión.

        Entra a la caja pero **no** toca el total, el saldo, lo pagado ni el estado del job y
        nunca dispara `JOB_SETTLED` (M4). Vale con el trabajo terminado (`FINALIZADO`, `COBRADO`,
        `RETIRADO`): se puede dejar después de cobrar. No lleva guarda de importe: una propina no
        tiene tope.
        """
        await self._enter()
        key = require_key(payment.idempotency_key)
        require_instant(payment.occurred_at)
        job = await self._lock_job(job_id)
        event = await self._replay(key, job.id, _E.PAYMENT_RECORDED)
        if event is not None:
            replayed = await self._payment_of(event)
            if replayed.kind != PaymentKind.PROPINA:
                raise IdempotencyKeyReusedError(key)
            return replayed
        if job.status not in _TIP_STATUSES:
            raise GuardFailedError(f"a tip is recorded on a finished job, not on {job.status}")
        method = await self._require(
            PaymentMethodRepository(self._session), payment.payment_method_id
        )
        recorded = await create_payment(
            self._session,
            self._tenant_id,
            self._actor(),
            method,
            payment,
            kind=PaymentKind.PROPINA,
            job_id=job.id,
        )
        await self._record(
            job,
            _E.PAYMENT_RECORDED,
            key=key,
            occurred_at=payment.occurred_at,
            metadata={
                "payment_id": str(recorded.id),
                "amount_cents": recorded.amount_cents,
                "kind": PaymentKind.PROPINA.value,
            },
        )
        await self._session.flush()
        return recorded

    async def charge_and_deliver(
        self,
        job_id: uuid.UUID,
        *,
        idempotency_key: str,
        occurred_at: datetime,
        payment_method_id: uuid.UUID | None = None,
        amount_cents: int | None = None,
        reference: str | None = None,
        tip_amount_cents: int | None = None,
        tip_payment_method_id: uuid.UUID | None = None,
    ) -> Job:
        """ "Cobrar y entregar" (R-N6, D7-2): cobra el saldo, la propina opcional y retira, en una
        sola transacción.

        El cobro del lavado es **exactamente el saldo** (`amount_cents` ausente = el saldo; si
        viene, tiene que coincidir): un cobro parcial va por `record_payment` y no entrega.
        Con el saldo en 0 (ya pagado con la seña) no crea cobro: la propina y el retiro sí.
        Las claves derivan de la del llamador (`:saldo`, `:tip`, `:pickup`): reenviar la acción
        entera no duplica nada (M1). Desde `FINALIZADO` o `COBRADO`; un saldo a favor no se
        entrega (primero se devuelve).
        """
        await self._enter()
        key = require_key(idempotency_key)
        require_instant(occurred_at)
        if (tip_amount_cents is None) != (tip_payment_method_id is None):
            raise GuardFailedError("a tip needs both its amount and its payment method")
        job = await self._lock_job(job_id)
        if await self._replay(pickup_key(key), job.id, _E.JOB_PICKED_UP) is not None:
            return job
        apply_event(job.status, _E.JOB_PICKED_UP)  # 409 antes de tocar nada
        balance = await self._balance(job)
        if amount_cents is not None and amount_cents != balance:
            raise GuardFailedError(
                f"charge-and-deliver collects exactly the balance {max(balance, 0)}: {amount_cents}"
            )
        if balance < 0:
            raise GuardFailedError("a job with a credit balance is refunded before pick-up")
        if balance > 0:
            if payment_method_id is None:
                raise GuardFailedError("a payment method is needed to collect the balance")
            await self.record_payment(
                job.id,
                PaymentInput(
                    amount_cents=balance,
                    payment_method_id=payment_method_id,
                    idempotency_key=f"{key}:saldo",
                    occurred_at=occurred_at,
                    reference=reference,
                ),
            )
        if tip_amount_cents is not None and tip_payment_method_id is not None:
            await self.record_tip(
                job.id,
                PaymentInput(
                    amount_cents=tip_amount_cents,
                    payment_method_id=tip_payment_method_id,
                    idempotency_key=f"{key}:tip",
                    occurred_at=occurred_at,
                ),
            )
        await self.pick_up(job.id, idempotency_key=pickup_key(key), occurred_at=occurred_at)
        return job

    async def _check_amount(self, job: Job, kind: PaymentKind, amount_cents: int) -> None:
        """Guardas de importe de `record_payment` (F1 y F8). El importe `<= 0` lo rechaza
        `create_payment`."""
        if amount_cents <= 0:
            return
        lines = await self._lines(job)
        total = _total_of(job)
        paid = net_paid(lines)
        due = total - paid
        if kind == PaymentKind.SALDO:
            if amount_cents > due:
                raise InvalidAmountError(
                    f"payment {amount_cents} exceeds the balance due {max(due, 0)}"
                )
            return
        if amount_cents > paid:
            raise InvalidAmountError(
                f"refund {amount_cents} exceeds the net paid on the job {max(paid, 0)}"
            )
        if job.status in _SETTLED_STATUSES and due + amount_cents > 0:
            raise GuardFailedError(
                f"this refund would leave a {job.status} job with a balance due (A11)"
            )

    async def _payment_of(self, event: JobEvent) -> Payment:
        payment_id = uuid.UUID(str(event.event_metadata["payment_id"]))
        return await self._require(self._payments, payment_id, include_voided=True)

    async def void_payment(
        self,
        payment_id: uuid.UUID,
        *,
        idempotency_key: str,
        occurred_at: datetime,
        reason: str,
        void_reason: VoidReason = VoidReason.ERROR_DE_CARGA,
        job_id: uuid.UUID | None = None,
    ) -> Payment:
        """Anula un pago de un job: `VoidableMixin` + `PAYMENT_VOIDED` con motivo y actor.

        **Adenda C3** (respuesta 11 del dueño, reemplaza la guarda de A1): en un job
        `COBRADO`/`RETIRADO` se puede anular aunque deje saldo > 0. El job **no se reabre**
        (si no, cualquier usuario podría manipular lo cobrado): el estado queda y la diferencia
        es deuda derivada. La anulación es un registro aparte; qué roles anulan es F4.

        `job_id` (la ruta `/jobs/{id}/payments/{pid}/void`): si se pasa, el pago tiene que ser de
        ese job; si no, es `NotFoundError` (404 uniforme, nunca "es de otro job").
        """
        await self._enter()
        key = require_key(idempotency_key)
        require_instant(occurred_at)
        cleaned = require_reason(reason)
        target = await self._require(self._payments, payment_id, include_voided=True)
        if job_id is not None and target.job_id != job_id:
            raise NotFoundError("payments", payment_id)
        if target.job_id is None:
            raise GuardFailedError("only a job payment is voided here")
        job = await self._lock_job(target.job_id)
        event = await self._replay(key, job.id, _E.PAYMENT_VOIDED)
        if event is not None:
            return await self._payment_of(event)
        apply_event(job.status, _E.PAYMENT_VOIDED)
        payment = await self._payments.get_for_update(payment_id, self._tenant_id)
        if payment is None:
            raise GuardFailedError("the payment is already voided")
        is_tip = payment.kind == PaymentKind.PROPINA
        await void_payment_row(self._session, self._tenant_id, payment, void_reason)
        await self._record(
            job,
            _E.PAYMENT_VOIDED,
            key=key,
            occurred_at=occurred_at,
            metadata={
                "payment_id": str(payment.id),
                "amount_cents": payment.amount_cents,
                "reason": cleaned,
            },
        )
        if not is_tip:  # la propina nunca toca el saldo ni dispara JOB_SETTLED (M4)
            await self._settle_if_paid(job, key, occurred_at)
        await self._session.flush()
        return payment

    async def adjust_price(
        self,
        job_id: uuid.UUID,
        *,
        idempotency_key: str,
        occurred_at: datetime,
        surcharge_cents: int,
        discount_cents: int,
        reason: str,
    ) -> Job:
        """`PRICE_ADJUSTED`: fija recargo y descuento (separados, R-O-032) con motivo.

        Solo en `PRESENTE`, `EN_PROCESO`, `FINALIZADO` (A3). Si en `FINALIZADO` el ajuste
        deja el saldo en 0, encadena `JOB_SETTLED`: si no, el job quedaría sin salida.
        """
        await self._enter()
        key = require_key(idempotency_key)
        require_instant(occurred_at)
        job = await self._lock_job(job_id)
        if await self._replay(key, job.id, _E.PRICE_ADJUSTED) is not None:
            return job
        apply_event(job.status, _E.PRICE_ADJUSTED)
        cleaned = require_reason(reason)
        if surcharge_cents < 0 or discount_cents < 0:
            raise InvalidAmountError("surcharge and discount must be >= 0")
        total_agreed(
            job.base_price_cents, surcharge_cents, discount_cents, job.reward_discount_cents
        )
        await self._record(
            job,
            _E.PRICE_ADJUSTED,
            key=key,
            occurred_at=occurred_at,
            metadata={
                "reason": cleaned,
                "previous_surcharge_cents": job.surcharge_cents,
                "previous_discount_cents": job.discount_cents,
                "surcharge_cents": surcharge_cents,
                "discount_cents": discount_cents,
            },
            changes={
                "surcharge_cents": surcharge_cents,
                "discount_cents": discount_cents,
                "discount_reason": cleaned if discount_cents > 0 else None,
            },
        )
        await self._settle_if_paid(job, key, occurred_at)
        await self._session.flush()
        return job

    # ── Premios y cliente (F7C) ───────────────────────────────────────────────

    async def _lock_reward_owners(self, job: Job, *where: Any) -> None:
        """El candado del cliente va **antes** que la fila del premio, como en la
        sincronización: al revés, canjear y anular un cobro a la vez se traban."""
        owner = await self._session.scalar(
            select(Reward.customer_id).where(Reward.tenant_id == self._tenant_id, *where)
        )
        await lock_reward_customers(
            self._session, self._tenant_id, self._actor_user_id, job.customer_id, owner
        )

    async def _job_reward(self, job: Job) -> Reward | None:
        await self._lock_reward_owners(
            job, Reward.job_id == job.id, Reward.status == RewardStatus.CANJEADO
        )
        row: Reward | None = await self._session.scalar(
            select(Reward)
            .where(
                Reward.tenant_id == self._tenant_id,
                Reward.job_id == job.id,
                Reward.voided_at.is_(None),
                Reward.status == RewardStatus.CANJEADO,
            )
            .with_for_update()
        )
        return row

    async def apply_reward(
        self,
        job_id: uuid.UUID,
        *,
        idempotency_key: str,
        occurred_at: datetime,
        code: str | None = None,
        reward_id: uuid.UUID | None = None,
        is_owner: bool = False,
    ) -> Job:
        """`REWARD_APPLIED` (FASE-7C §1.4): un premio por trabajo, antes de cobrar. Con el
        trabajo ya cobrado, solo el dueño y si quedó con deuda (reponer uno quitado)."""
        await self._enter()
        key = require_key(idempotency_key)
        require_instant(occurred_at)
        if (code is None) == (reward_id is None):
            raise GuardFailedError("a reward is chosen by code or by id")
        job = await self._lock_job(job_id)
        if await self._replay(key, job.id, _E.REWARD_APPLIED) is not None:
            return job
        apply_event(job.status, _E.REWARD_APPLIED)
        if job.status in _SETTLED_STATUSES:
            if not is_owner:
                raise OwnerRequiredError("only the owner adds a reward to a paid job")
            if await self._balance(job) <= 0:
                raise GuardFailedError("the job has no debt")
        chosen = Reward.id == reward_id if code is None else Reward.code == code.strip().upper()
        await self._lock_reward_owners(job, Reward.voided_at.is_(None), chosen)
        reward = await self._session.scalar(
            select(Reward)
            .where(Reward.tenant_id == self._tenant_id, Reward.voided_at.is_(None), chosen)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if reward is None:
            raise NotFoundError("rewards", reward_id or self._tenant_id)
        if reward.status != RewardStatus.DISPONIBLE:
            raise GuardFailedError(f"the reward is {reward.status}, not DISPONIBLE")
        today = await LoyaltyLedger(self._session, self._tenant_id, self._actor_user_id).local_day()
        if is_expired(reward.expires_on, today=today):
            raise GuardFailedError("the reward has expired")
        if not reward.transferable and (
            job.customer_id is None or reward.customer_id != job.customer_id
        ):
            raise GuardFailedError("the reward belongs to another customer")
        if await self._job_reward(job) is not None:
            raise GuardFailedError("the job already has a reward")
        ceiling = _total_of(job)
        items = await JobItemRepository(self._session).list_for_job(job.id, self._tenant_id)
        discount = reward_discount(
            reward.kind,
            [Item(i.service_id, i.price_cents) for i in items],
            value=reward.reward_value,
            service_id=reward.reward_service_id,
            scope=frozenset(uuid.UUID(s) for s in reward.service_ids),
            ceiling_cents=ceiling,
        )
        if net_paid(await self._lines(job)) > ceiling - discount:
            raise GuardFailedError(
                "what is already paid exceeds the total with the reward: refund it first"
            )
        reward.status = RewardStatus.CANJEADO
        reward.job_id = job.id
        reward.redeemed_at = occurred_at
        await self._record(
            job,
            _E.REWARD_APPLIED,
            key=key,
            occurred_at=occurred_at,
            metadata={"reward_id": str(reward.id), "amount_cents": discount},
            changes={"reward_discount_cents": discount},
        )
        await self._settle_if_paid(job, key, occurred_at)
        await self._session.flush()
        return job

    async def _release_reward(
        self, job: Job, reward: Reward, *, key: str, occurred_at: datetime, reason: str | None
    ) -> None:
        reward.status = RewardStatus.DISPONIBLE
        reward.job_id = None
        reward.redeemed_at = None
        metadata: dict[str, Any] = {
            "reward_id": str(reward.id),
            "amount_cents": job.reward_discount_cents,
        }
        if reason:
            metadata["reason"] = reason
        await self._record(
            job,
            _E.REWARD_REMOVED,
            key=key,
            occurred_at=occurred_at,
            metadata=metadata,
            changes={"reward_discount_cents": 0},
        )
        await self._safely(
            job.id,
            release_reward_card(self._session, self._tenant_id, self._actor_user_id, reward),
        )

    async def remove_reward(
        self,
        job_id: uuid.UUID,
        *,
        idempotency_key: str,
        occurred_at: datetime,
        is_owner: bool,
        reason: str | None = None,
    ) -> Job:
        """`REWARD_REMOVED`: el premio vuelve a estar disponible. Con el trabajo ya cobrado, o
        pagado por completo aunque no esté cerrado, solo el dueño y con motivo; queda la deuda
        (C3)."""
        await self._enter()
        key = require_key(idempotency_key)
        require_instant(occurred_at)
        job = await self._lock_job(job_id)
        if await self._replay(key, job.id, _E.REWARD_REMOVED) is not None:
            return job
        apply_event(job.status, _E.REWARD_REMOVED)
        reward = await self._job_reward(job)
        if reward is None:
            raise GuardFailedError("the job has no reward")
        cleaned = (reason or "").strip() or None
        # Un total en 0 (el premio cubre todo) no es un pago: no hay deuda que se le invente a
        # alguien que ya pagó.
        paid_in_full = _total_of(job) > 0 and await self._balance(job) <= 0
        if job.status in _SETTLED_STATUSES or paid_in_full:
            if not is_owner:
                raise OwnerRequiredError("only the owner removes a reward from a paid job")
            cleaned = require_reason(cleaned)
        await self._release_reward(job, reward, key=key, occurred_at=occurred_at, reason=cleaned)
        await self._settle_if_paid(job, key, occurred_at)
        await self._session.flush()
        return job

    async def assign_customer(
        self,
        job_id: uuid.UUID,
        customer_id: uuid.UUID | Callable[[], Awaitable[uuid.UUID]],
        *,
        idempotency_key: str,
        occurred_at: datetime,
        is_owner: bool,
        reason: str | None = None,
    ) -> Job:
        """`CUSTOMER_ASSIGNED`: poner el cliente de un trabajo que no lo tenía. Cambiarlo es
        del dueño y con motivo."""
        await self._enter()
        key = require_key(idempotency_key)
        require_instant(occurred_at)
        job = await self._lock_job(job_id)
        if await self._replay(key, job.id, _E.CUSTOMER_ASSIGNED) is not None:
            return job
        apply_event(job.status, _E.CUSTOMER_ASSIGNED)
        if callable(customer_id):
            # Después del replay: un reenvío no crea otro cliente.
            customer_id = await customer_id()
        await self._require(CustomerRepository(self._session), customer_id)
        if job.customer_id == customer_id:
            return job
        metadata: dict[str, Any] = {"customer_id": str(customer_id)}
        if job.customer_id is not None:
            if not is_owner:
                raise OwnerRequiredError("only the owner changes the customer of a job")
            metadata["reason"] = require_reason(reason)
            metadata["previous_customer_id"] = str(job.customer_id)
            # Los dos candados juntos y en orden: dos reasignaciones cruzadas no se traban.
            await lock_reward_customers(
                self._session,
                self._tenant_id,
                self._actor_user_id,
                job.customer_id,
                customer_id,
            )
            reward = await self._job_reward(job)
            if reward is not None and not reward.transferable:
                raise GuardFailedError("remove the reward before changing the customer")
        await self._record(
            job,
            _E.CUSTOMER_ASSIGNED,
            key=key,
            occurred_at=occurred_at,
            metadata=metadata,
            changes={"customer_id": customer_id},
        )
        await self._session.flush()
        return job

    # ── Carga retrospectiva (D6-3) ────────────────────────────────────────────

    async def record_retrospective(
        self,
        *,
        idempotency_key: str,
        started_at: datetime,
        finished_at: datetime,
        now: datetime,
        vehicle_id: uuid.UUID | None,
        vehicle_size_id: uuid.UUID,
        service_ids: Sequence[uuid.UUID],
        customer_id: uuid.UUID | None = None,
        channel: Channel = Channel.CARGA_MANUAL,
        resource_id: uuid.UUID | None = None,
        responsible_user_id: uuid.UUID | None = None,
        notes: str | None = None,
        payment: RetroPayment | None = None,
    ) -> Job:
        """Un trabajo ya hecho, de una sola vez: recibir, iniciar, finalizar y (si hay) cobrar.

        Las horas son las reales (`started_at` es también la llegada): `finished_at >= started_at`
        y ninguna en el futuro (`now` lo pone el llamador, así el reloj es testeable). El job nace
        `RETROSPECTIVA` y cada evento lleva `manual_entry`. Sin `payment` queda `FINALIZADO` con
        el saldo completo ("debe"); con un cobro parcial, con el resto; con el total, `COBRADO`
        (encadenado, como siempre). El puesto se registra si se informa, pero **no** se valida
        contra la ocupación: es historia, no agenda futura.

        Idempotente por `idempotency_key`: un reenvío devuelve el job ya cargado, sin tocar nada
        (por eso `vehicle_id` puede ir `None` en un reenvío; en la primera vez, sin auto, es
        `GuardFailedError`, como en un walk-in).
        Las claves de cada paso derivan de la del llamador (`:received`, `:started`, `:finished`
        y `:paid`), así la operación entera se puede reintentar entera ante un corte.
        """
        await self._enter()
        key = require_key(idempotency_key)
        require_instant(started_at)
        require_instant(finished_at)
        require_instant(now)
        replayed = await self._replayed_receive(f"{key}:received")
        if replayed is not None:
            return replayed
        if finished_at > now + _FUTURE_SKEW or started_at > now + _FUTURE_SKEW:
            raise GuardFailedError("a retrospective job must be in the past")
        # Reloj del celular algo adelantado: se acota al servidor, no se pierde la carga.
        started_at, finished_at = min(started_at, now), min(finished_at, now)
        if finished_at < started_at:
            raise GuardFailedError("finished_at cannot be before started_at")
        self._manual = True
        try:
            job = await self.receive(
                idempotency_key=f"{key}:received",
                arrived_at=started_at,
                vehicle_id=vehicle_id,
                vehicle_size_id=vehicle_size_id,
                service_ids=service_ids,
                customer_id=customer_id,
                channel=channel,
                resource_id=resource_id,
                responsible_user_id=responsible_user_id,
                notes=notes,
            )
            await self.start(job.id, idempotency_key=f"{key}:started", occurred_at=started_at)
            await self.finish(job.id, idempotency_key=f"{key}:finished", occurred_at=finished_at)
            if payment is not None:
                amount = payment.amount_cents
                if amount is None:
                    amount = await self._balance(job)
                await self.record_payment(
                    job.id,
                    PaymentInput(
                        amount_cents=amount,
                        payment_method_id=payment.payment_method_id,
                        idempotency_key=f"{key}:paid",
                        occurred_at=finished_at,
                        reference=payment.reference,
                    ),
                )
        finally:
            self._manual = False
        return job

    # ── Inspección (opcional, D-007) ──────────────────────────────────────────

    async def record_inspection(
        self,
        job_id: uuid.UUID,
        *,
        idempotency_key: str,
        occurred_at: datetime,
        dirt_level: DirtLevel | None = None,
        pre_existing_damage: str | None = None,
        valuables: str | None = None,
        photo_consent: bool | None = None,
        checklist: dict[str, bool] | None = None,
    ) -> JobInspection:
        """`INSPECTION_RECORDED`. 0..1 por job: la segunda **actualiza** la existente.

        Decisión: la inspección es un formulario que el operador completa de a partes (llega
        el auto, después aparece un rayón); fallar obligaría a anular y recargar. Cada llamada
        trae el formulario **entero** (reemplaza todos los campos) y deja su evento, así la
        historia de cambios queda en `job_events`.
        """
        await self._enter()
        key = require_key(idempotency_key)
        require_instant(occurred_at)
        inspections = JobInspectionRepository(self._session)
        job = await self._lock_job(job_id)
        if await self._replay(key, job.id, _E.INSPECTION_RECORDED) is not None:
            existing = await inspections.find_by_job(job.id, self._tenant_id)
            assert existing is not None
            return existing
        apply_event(job.status, _E.INSPECTION_RECORDED)
        inspection = await inspections.find_by_job(job.id, self._tenant_id)
        updated = inspection is not None
        if inspection is None:
            inspection = JobInspection(tenant_id=self._tenant_id, job_id=job.id)
            self._session.add(inspection)
        inspection.dirt_level = dirt_level
        inspection.pre_existing_damage = pre_existing_damage
        inspection.valuables = valuables
        inspection.photo_consent = photo_consent
        inspection.checklist = checklist
        inspection.inspected_by_user_id = self._actor()
        inspection.inspected_at = occurred_at
        await self._session.flush()
        await self._record(
            job,
            _E.INSPECTION_RECORDED,
            key=key,
            occurred_at=occurred_at,
            metadata={"inspection_id": str(inspection.id), "updated": updated},
        )
        return inspection
