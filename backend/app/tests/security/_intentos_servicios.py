"""Intentos de cruce por los servicios — compartido por `test_aislamiento_servicios.py` (SQLite,
tercera red: el filtro por `tenant_id` del repositorio) y `test_aislamiento_servicios_pg.py`
(Postgres con RLS, el rol real). Tester-aislamiento de T3.

- `armar_a` deja una fila de A lista para cada operación: en el estado en que la operación
  **funcionaría** si el tenant no se chequeara (un job `PRESENTE` para `start`, un turno
  `PENDIENTE_SEÑA` para `confirm_deposit`, …). Así un "no encontrado" por estado no tapa una fuga.
- `INTENTOS`: cada operación pública de servicio que recibe un id, con el id de A que se le pasa
  y la tabla que tiene que nombrar el `NotFoundError`.
- `operaciones_con_id()` descubre las operaciones por introspección: una nueva sin intento hace
  fallar el test de cobertura. Ve también los `uuid.UUID` **dentro** de un dataclass de entrada
  (`PaymentInput.payment_method_id`): cada uno es una entrada propia,
  `Servicio.metodo:param.campo`, que necesita su intento.

Datos sintéticos (`1144445555`, `AB123CD`, `@ejemplo.invalid`).
"""

import dataclasses
import inspect
import typing
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import time, timedelta
from typing import Any

from app.application import services as paquete_servicios
from app.application.services._base import ServiceBase
from app.application.services.agenda_service import LocalRange
from app.application.services.booking_inbox_service import BookingInboxService
from app.application.services.consent_service import ConsentService
from app.application.services.job_service import RetroPayment
from app.application.services.loyalty_reports import LoyaltyReportService
from app.application.services.loyalty_service import LoyaltyService, PromoRule
from app.application.services.notification_admin import NotificationAdminService
from app.application.services.operation_service import ManualDeposit
from app.domain.enums import (
    BookingSource,
    Channel,
    DepositStatus,
    EarnType,
    NotificationKind,
    NotificationStatus,
    PricingMode,
    RewardKind,
    StaffPaymentModality,
)
from app.persistence.models.whatsapp import Notification
from app.tests.application._armado import AHORA, PRECIO_FIJO, SENA, Lavadero, T
from app.tests.application._bandeja import en_revision

Ids = dict[str, uuid.UUID]

#: Un día sin turnos sembrados para los bloqueos y aperturas de la agenda (F5).
DIA_AGENDA = LocalRange((T + timedelta(days=30)).date())


def bandeja(lv: Lavadero) -> BookingInboxService:
    """La bandeja del dueño (PR 5.3) del lavadero."""
    return BookingInboxService(lv.session, lv.tenant_id, lv.owner_id)


def k() -> str:
    return f"k-{uuid.uuid4()}"


# ── Armado ────────────────────────────────────────────────────────────────────


def _catalogo(lv: Lavadero) -> Ids:
    return {
        "owner": lv.owner_id,
        "auto": lv.auto,
        "lavado": lv.lavado,
        "lavado_con_sena": lv.lavado_con_sena,
        "tapizado": lv.tapizado,
        "puesto": lv.puesto,
        "efectivo": lv.efectivo,
        "cliente": lv.cliente,
        "vehiculo": lv.vehiculo,
    }


async def cancelada(lv: Lavadero, inicio: Any) -> Any:
    """Turno con seña pagada, cancelado a tiempo: caso `DEVOLUCION_PENDIENTE`."""
    turno = await lv.turno_con_sena(inicio=inicio)
    await lv.turnos.confirm_deposit(turno.id, lv.pago(SENA), now=AHORA)
    cancelacion = await lv.turnos.cancel_by_client(turno.id, now=AHORA)
    assert cancelacion.deposit_status == DepositStatus.DEVOLUCION_PENDIENTE
    return cancelacion


async def vencido_con_sena(lv: Lavadero) -> uuid.UUID:
    """Turno con seña, hold vencido, horario libre (puesto 2, T+6h): `confirm_late` funciona."""
    turno = await lv.turno_con_sena(
        inicio=T + timedelta(hours=6),
        puesto=lv.puesto_2,
    )
    await lv.turnos.expire_holds(lv.puesto_2, AHORA + timedelta(minutes=40))
    return turno.id


async def perdido(lv: Lavadero) -> uuid.UUID:
    """Turno con seña vencido cuyo horario tomó otro (puesto 2, T+14h): para
    `record_deposit_after_slot_lost`."""
    inicio = T + timedelta(hours=14)
    turno = await lv.turno_con_sena(
        inicio=inicio,
        puesto=lv.puesto_2,
    )
    await lv.turno(inicio=inicio, puesto=lv.puesto_2, ahora=AHORA + timedelta(minutes=40))
    return turno.id


async def _pago_personal(lv: Lavadero, persona: uuid.UUID, **pisar: Any) -> Any:
    """Un pago al personal `PENDIENTE` de A (monto único: no choca con la clave ni el reparto)."""
    datos: dict[str, Any] = {
        "employee_id": persona,
        "amount_cents": 50_000,
        "period_from": T.date(),
        "period_to": T.date(),
        "modality": StaffPaymentModality.POR_DIA,
        "is_tip_share": False,
        "notes": None,
        "idempotency_key": k(),
    }
    return await lv.pagos_personal.create(**{**datos, **pisar})


def fidelidad(lv: Lavadero) -> LoyaltyService:
    return LoyaltyService(lv.session, lv.tenant_id, lv.owner_id)


def _regla(servicio: uuid.UUID, *, premio: uuid.UUID | None = None) -> PromoRule:
    return PromoRule(
        threshold=4,
        service_ids=frozenset({servicio}),
        reward_kind=RewardKind.SERVICIO_GRATIS,
        reward_service_id=premio or servicio,
    )


def reportes(lv: Lavadero) -> LoyaltyReportService:
    return LoyaltyReportService(lv.session, lv.tenant_id, lv.owner_id)


def permisos(lv: Lavadero) -> ConsentService:
    return ConsentService(lv.session, lv.tenant_id, lv.owner_id)


def avisos(lv: Lavadero) -> NotificationAdminService:
    return NotificationAdminService(lv.session, lv.tenant_id, lv.owner_id)


async def _vale(lv: Lavadero) -> Any:
    return await fidelidad(lv).grant_reward(
        kind=RewardKind.PORCENTAJE, value=1_000, transferable=True, reason="Regalo"
    )


async def armar_a(lv: Lavadero) -> Ids:
    """Una fila de A lista para cada operación: si el tenant no se chequeara, funcionaría."""
    ids = _catalogo(lv)
    ids["horario"] = (await lv.catalogo.add_business_hours(1, time(9, 0), time(18, 0))).id
    ids["job_presente"] = (await lv.walk_in()).id
    en_proceso = await lv.walk_in()
    await lv.jobs.start(en_proceso.id, idempotency_key=k(), occurred_at=T)
    ids["job_en_proceso"] = en_proceso.id
    ids["job_finalizado"] = (await lv.finalizado()).id
    con_pago = await lv.finalizado()
    ids["pago"] = (await lv.jobs.record_payment(con_pago.id, lv.pago(1_000))).id
    cobrado = await lv.finalizado()
    await lv.jobs.record_payment(cobrado.id, lv.pago(PRECIO_FIJO))
    ids["job_cobrado"] = cobrado.id
    # F7: un cierre de caja vivo de A (para `void_closing`).
    ids["cierre"] = (
        await lv.caja.close(
            business_date=T.date() + timedelta(days=3),
            payment_method_id=lv.efectivo,
            opening_cents=0,
            counted_cents=0,
            notes=None,
            idempotency_key=k(),
        )
    ).id
    # F7B: un gasto, un retiro, una persona y dos pagos (uno pendiente, uno pagado) vivos de A.
    ids["gasto"] = (
        await lv.gastos.create(
            expense_date=T.date(),
            category="Insumos",
            description=None,
            amount_cents=10_000,
            payment_method_id=lv.efectivo,
            idempotency_key=k(),
        )
    ).id
    ids["retiro"] = (
        await lv.retiros.create(
            withdrawal_date=T.date(),
            concept="Retiro",
            amount_cents=10_000,
            payment_method_id=lv.efectivo,
            idempotency_key=k(),
        )
    ).id
    ids["persona"] = (await lv.personal.create(name="Persona A", user_id=None, notes=None)).id
    ids["persona_baja"] = (await lv.personal.create(name="Baja A", user_id=None, notes=None)).id
    ids["pago_personal"] = (await _pago_personal(lv, ids["persona"])).id
    ids["pago_personal_pendiente"] = (await _pago_personal(lv, ids["persona"])).id
    # Turno a las T (puesto 1), llegó 30' tarde: cancelable por demora con tolerancia 20.
    ids["job_turno_presente"] = (await lv.recibido(llegada=T + timedelta(minutes=30))).id
    otra_hora = T + timedelta(hours=8)
    demorado = await lv.recibido(
        await lv.turno(inicio=otra_hora), llegada=otra_hora + timedelta(minutes=30)
    )
    await lv.jobs.cancel_for_delay(
        demorado.id,
        idempotency_key=k(),
        occurred_at=otra_hora + timedelta(minutes=40),
    )
    ids["job_cancelado_demora"] = demorado.id
    ids["booking_conf"] = (await lv.turno(inicio=T + timedelta(hours=2))).id
    ids["booking_pend_sena"] = (await lv.turno_con_sena(inicio=T + timedelta(hours=4))).id
    ids["booking_vencido"] = await vencido_con_sena(lv)
    ids["booking_perdido"] = await perdido(lv)
    ids["cancelacion"] = (await cancelada(lv, T + timedelta(hours=10))).id
    ids["bloqueo"] = (await lv.agenda.create_block(DIA_AGENDA, resource_id=lv.puesto)).block.id
    ids["apertura"] = (await lv.agenda.create_opening(DIA_AGENDA)).id
    # Bandeja (PR 5.3): un pedido en lista de espera en un horario libre (puesto 1, T+20h) y una
    # marca de incidencia viva.
    ids["booking_revision"] = (await en_revision(lv, inicio=T + timedelta(hours=20))).id
    ids["marca"] = (await bandeja(lv).mark_incident(ids["booking_conf"], reason="Llegó tarde")).id

    async def cotizacion() -> Any:
        return await lv.cotizaciones.create(
            customer_id=lv.cliente,
            service_id=lv.tapizado,
            vehicle_size_id=lv.auto,
            vehicle_id=lv.vehiculo,
            requested_at=AHORA,
            expires_at=AHORA + timedelta(hours=1),
        )

    ids["quote_pendiente"] = (await cotizacion()).id
    cotizada = await cotizacion()
    await lv.cotizaciones.quote(
        cotizada.id, agreed_price_cents=1_000_000, agreed_duration_min=120, quoted_at=AHORA
    )
    ids["quote_cotizado"] = cotizada.id
    aceptada = await cotizacion()
    await lv.cotizaciones.quote(
        aceptada.id, agreed_price_cents=1_000_000, agreed_duration_min=120, quoted_at=AHORA
    )
    await lv.cotizaciones.accept(aceptada.id, decided_at=AHORA, now=AHORA)
    ids["quote_aceptado"] = aceptada.id
    # F7C: una promo con sellos, un vale disponible y un premio ya canjeado de A.
    ids["promo"] = (
        await fidelidad(lv).create_promo(
            name="Lavados", earn_type=EarnType.VISITAS, rule=_regla(lv.lavado), now=AHORA
        )
    ).id
    await fidelidad(lv).adjust(lv.cliente, ids["promo"], delta=1, reason="Papel")
    ids["premio"] = (await _vale(lv)).id
    con_premio = await lv.finalizado()
    await lv.jobs.apply_reward(
        con_premio.id, reward_id=(await _vale(lv)).id, idempotency_key=k(), occurred_at=T
    )
    ids["job_con_premio"] = con_premio.id
    # 7C.4: un aviso fallido de A, para «Reenviar».
    aviso = Notification(
        tenant_id=lv.tenant_id,
        customer_id=lv.cliente,
        kind=NotificationKind.PREMIO,
        reward_id=ids["premio"],
        status=NotificationStatus.FALLIDO,
    )
    lv.session.add(aviso)
    await lv.session.flush()
    ids["aviso"] = aviso.id
    return ids


async def armar_b(lv: Lavadero) -> Ids:
    """Lo propio de B que algunas operaciones combinan con un id de A."""
    ids = _catalogo(lv)
    ids["job_finalizado"] = (await lv.finalizado()).id
    ids["booking_conf"] = (await lv.turno(inicio=T + timedelta(hours=2))).id
    ids["booking_pend_sena"] = (await lv.turno_con_sena(inicio=T + timedelta(hours=4))).id
    ids["cancelacion"] = (await cancelada(lv, T + timedelta(hours=10))).id
    ids["booking_vencido"] = await vencido_con_sena(lv)
    ids["booking_perdido"] = await perdido(lv)
    ids["premio"] = (await _vale(lv)).id
    ids["job_presente"] = (await lv.walk_in()).id
    return ids


# ── 1. Ids ajenos: operación por operación ───────────────────────────────────

Llamada = Callable[[Lavadero, Ids, uuid.UUID], Awaitable[Any]]


@dataclass(frozen=True)
class Intento:
    #: Qué fila de A se pasa (clave de `_armar_a`).
    de_a: str
    #: Tabla que tiene que nombrar el `NotFoundError`.
    tabla: str
    llamar: Llamada
    #: `Servicio.metodo` que cubre (para el chequeo de cobertura).
    cubre: str


def _walk_in(lv: Lavadero, ib: Ids, **pisar: Any) -> Awaitable[Any]:
    datos: dict[str, Any] = {
        "idempotency_key": k(),
        "arrived_at": T,
        "vehicle_id": ib["vehiculo"],
        "vehicle_size_id": ib["auto"],
        "service_ids": [ib["lavado"]],
        "channel": Channel.CALLE,
    }
    return lv.jobs.receive(**{**datos, **pisar})


async def _promo_propia(
    lv: Lavadero, llamar: Callable[[uuid.UUID], Awaitable[Any]], ib: Ids
) -> Any:
    """Una promo de quien ataca, para las operaciones que combinan lo propio con lo ajeno."""
    promo = await fidelidad(lv).create_promo(
        name="Propia", earn_type=EarnType.VISITAS, rule=_regla(ib["lavado"]), now=AHORA
    )
    return await llamar(promo.id)


async def _con_vale(lv: Lavadero, job_id: uuid.UUID) -> Any:
    vale = await _vale(lv)
    return await lv.jobs.apply_reward(job_id, reward_id=vale.id, idempotency_key=k(), occurred_at=T)


async def _en_job_propio(lv: Lavadero, premio_id: uuid.UUID) -> Any:
    job = await lv.finalizado()
    return await lv.jobs.apply_reward(
        job.id, reward_id=premio_id, idempotency_key=k(), occurred_at=T
    )


def _turno_b(lv: Lavadero, ib: Ids, **pisar: Any) -> Awaitable[Any]:
    datos: dict[str, Any] = {
        "code": f"TUR-{uuid.uuid4().hex[:8]}",
        "source": BookingSource.PANEL,
        "channel": Channel.WHATSAPP,
        "resource_id": ib["puesto"],
        "start_at": T + timedelta(days=3),
        "customer_id": ib["cliente"],
        "service_ids": [ib["lavado"]],
        "vehicle_size_id": ib["auto"],
        "vehicle_id": ib["vehiculo"],
        "now": AHORA,
    }
    return lv.turnos.create(**{**datos, **pisar})


def _retro_job(lv: Lavadero, ib: Ids, **pisar: Any) -> Awaitable[Any]:
    """`JobService.record_retrospective` con lo propio de B (F6)."""
    datos: dict[str, Any] = {
        "idempotency_key": k(),
        "started_at": T - timedelta(hours=3),
        "finished_at": T - timedelta(hours=2),
        "now": T,
        "vehicle_id": ib["vehiculo"],
        "vehicle_size_id": ib["auto"],
        "service_ids": [ib["lavado"]],
    }
    return lv.jobs.record_retrospective(**{**datos, **pisar})


def _retro_op(lv: Lavadero, ib: Ids, **pisar: Any) -> Awaitable[Any]:
    """`OperationService.record_retrospective_job` con lo propio de B (F6)."""
    datos: dict[str, Any] = {
        "idempotency_key": k(),
        "started_at": T - timedelta(hours=3),
        "finished_at": T - timedelta(hours=2),
        "now": T,
        "vehicle_size_id": ib["auto"],
        "service_ids": [ib["lavado"]],
    }
    return lv.operacion.record_retrospective_job(**{**datos, **pisar})


def _recibir(lv: Lavadero, ib: Ids, **pisar: Any) -> Awaitable[Any]:
    """`OperationService.receive_job` de un ingreso sin turno con lo propio de B (F6)."""
    datos: dict[str, Any] = {
        "idempotency_key": k(),
        "arrived_at": T,
        "vehicle_id": ib["vehiculo"],
        "vehicle_size_id": ib["auto"],
        "service_ids": [ib["lavado"]],
        "channel": Channel.CALLE,
    }
    return lv.operacion.receive_job(**{**datos, **pisar})


def _turno_a_mano(lv: Lavadero, ib: Ids, **pisar: Any) -> Awaitable[Any]:
    """`OperationService.create_manual_booking` con lo propio de B (F6)."""
    datos: dict[str, Any] = {
        "idempotency_key": k(),
        "now": AHORA,
        "start_at": T + timedelta(days=5),
        "resource_id": ib["puesto"],
        "vehicle_size_id": ib["auto"],
        "service_ids": [ib["lavado"]],
    }
    return lv.operacion.create_manual_booking(**{**datos, **pisar})


async def _turno_a_mano_con_sena(lv: Lavadero, ib: Ids, medio: uuid.UUID) -> Any:
    """Con la seña activa, el turno nace `PENDIENTE_SEÑA` y el medio de pago se busca."""
    await lv.activar_sena()
    return await _turno_a_mano(
        lv,
        ib,
        service_ids=[ib["lavado_con_sena"]],
        deposit=ManualDeposit(payment_method_id=medio),
    )


def _cotizacion_b(lv: Lavadero, ib: Ids, **pisar: Any) -> Awaitable[Any]:
    datos: dict[str, Any] = {
        "customer_id": ib["cliente"],
        "service_id": ib["tapizado"],
        "vehicle_size_id": ib["auto"],
        "vehicle_id": ib["vehiculo"],
        "requested_at": AHORA,
    }
    return lv.cotizaciones.create(**{**datos, **pisar})


INTENTOS: dict[str, Intento] = {
    # ── JobService ──
    "job.get": Intento("job_presente", "jobs", lambda lv, ib, x: lv.jobs.get(x), "JobService.get"),
    "job.history": Intento(
        "job_presente", "jobs", lambda lv, ib, x: lv.jobs.history(x), "JobService.history"
    ),
    "job.items": Intento(
        "job_presente", "jobs", lambda lv, ib, x: lv.jobs.items(x), "JobService.items"
    ),
    "job.balance": Intento(
        "job_finalizado", "jobs", lambda lv, ib, x: lv.jobs.balance(x), "JobService.balance"
    ),
    "job.start": Intento(
        "job_presente",
        "jobs",
        lambda lv, ib, x: lv.jobs.start(x, idempotency_key=k(), occurred_at=T),
        "JobService.start",
    ),
    "job.finish": Intento(
        "job_en_proceso",
        "jobs",
        lambda lv, ib, x: lv.jobs.finish(x, idempotency_key=k(), occurred_at=T),
        "JobService.finish",
    ),
    "job.pick_up": Intento(
        "job_cobrado",
        "jobs",
        lambda lv, ib, x: lv.jobs.pick_up(x, idempotency_key=k(), occurred_at=T),
        "JobService.pick_up",
    ),
    "job.record_payment": Intento(
        "job_finalizado",
        "jobs",
        # con el medio de pago de B: si el job se leyera, el cobro entraría
        lambda lv, ib, x: lv.jobs.record_payment(x, lv.pago(1_000)),
        "JobService.record_payment",
    ),
    "job.record_payment.medio": Intento(
        "efectivo",
        "payment_methods",
        lambda lv, ib, x: lv.jobs.record_payment(ib["job_finalizado"], lv.pago(1_000, medio=x)),
        "JobService.record_payment:payment.payment_method_id",
    ),
    # ── CrmService (F7) ──
    "crm.get": Intento("cliente", "customers", lambda lv, ib, x: lv.crm.get(x), "CrmService.get"),
    "crm.history": Intento(
        "cliente",
        "customers",
        lambda lv, ib, x: lv.crm.history(x, limit=10, offset=0),
        "CrmService.history",
    ),
    "crm.update": Intento(
        "cliente",
        "customers",
        lambda lv, ib, x: lv.crm.update(x, {"name": "Nombre Corregido"}),
        "CrmService.update",
    ),
    "crm.update_vehicle": Intento(
        "vehiculo",
        "vehicles",
        lambda lv, ib, x: lv.crm.update_vehicle(x, {"color": "Rojo"}),
        "CrmService.update_vehicle",
    ),
    "crm.link_vehicle": Intento(
        "cliente",
        "customers",
        lambda lv, ib, x: lv.crm.link_vehicle(x, ib["vehiculo"]),
        "CrmService.link_vehicle",
    ),
    "crm.link_vehicle.vehiculo": Intento(
        "vehiculo",
        "vehicles",
        lambda lv, ib, x: lv.crm.link_vehicle(ib["cliente"], x),
        "CrmService.link_vehicle",
    ),
    "crm.add_vehicle": Intento(
        "cliente",
        "customers",
        lambda lv, ib, x: lv.crm.add_vehicle(x, plate="ZZ 999 ZZ"),
        "CrmService.add_vehicle",
    ),
    "crm.unlink_vehicle": Intento(
        "cliente",
        "customer_vehicles",
        lambda lv, ib, x: lv.crm.unlink_vehicle(x, ib["vehiculo"]),
        "CrmService.unlink_vehicle",
    ),
    "job.record_tip": Intento(
        "job_finalizado",
        "jobs",
        lambda lv, ib, x: lv.jobs.record_tip(x, lv.pago(1_000)),
        "JobService.record_tip",
    ),
    "job.record_tip.medio": Intento(
        "efectivo",
        "payment_methods",
        lambda lv, ib, x: lv.jobs.record_tip(ib["job_finalizado"], lv.pago(1_000, medio=x)),
        "JobService.record_tip:payment.payment_method_id",
    ),
    "job.charge_and_deliver": Intento(
        "job_finalizado",
        "jobs",
        lambda lv, ib, x: lv.jobs.charge_and_deliver(
            x, idempotency_key=k(), occurred_at=T, payment_method_id=ib["efectivo"]
        ),
        "JobService.charge_and_deliver",
    ),
    "cash.close": Intento(
        "efectivo",
        "payment_methods",
        lambda lv, ib, x: lv.caja.close(
            business_date=T.date() + timedelta(days=4),
            payment_method_id=x,
            opening_cents=0,
            counted_cents=0,
            notes=None,
            idempotency_key=k(),
        ),
        "CashService.close",
    ),
    # ── F7B · costos mínimos: cada id de A, pedido por B, es un 404 uniforme ──
    "gasto.void": Intento(
        "gasto",
        "expenses",
        lambda lv, ib, x: lv.gastos.void(x, reason="Cargado dos veces"),
        "ExpenseService.void",
    ),
    "gasto.row": Intento(
        "gasto",
        "expenses",
        lambda lv, ib, x: lv.gastos.row(x),
        "ExpenseService.row",
    ),
    "retiro.row": Intento(
        "retiro",
        "withdrawals",
        lambda lv, ib, x: lv.retiros.row(x),
        "WithdrawalService.row",
    ),
    "pago_personal.row": Intento(
        "pago_personal",
        "staff_payments",
        lambda lv, ib, x: lv.pagos_personal.row(x),
        "StaffPaymentService.row",
    ),
    "gasto.create_medio_ajeno": Intento(
        "efectivo",
        "payment_methods",
        lambda lv, ib, x: lv.gastos.create(
            expense_date=T.date(),
            category="Insumos",
            description=None,
            amount_cents=1_000,
            payment_method_id=x,
            idempotency_key=k(),
        ),
        "ExpenseService.create",
    ),
    "retiro.void": Intento(
        "retiro",
        "withdrawals",
        lambda lv, ib, x: lv.retiros.void(x, reason="Cargado dos veces"),
        "WithdrawalService.void",
    ),
    "retiro.create_medio_ajeno": Intento(
        "efectivo",
        "payment_methods",
        lambda lv, ib, x: lv.retiros.create(
            withdrawal_date=T.date(),
            concept="Retiro",
            amount_cents=1_000,
            payment_method_id=x,
            idempotency_key=k(),
        ),
        "WithdrawalService.create",
    ),
    "personal.update": Intento(
        "persona",
        "employees",
        lambda lv, ib, x: lv.personal.update(x, {"name": "Pisado"}),
        "EmployeeService.update",
    ),
    "personal.deactivate": Intento(
        "persona_baja",
        "employees",
        lambda lv, ib, x: lv.personal.deactivate(x),
        "EmployeeService.deactivate",
    ),
    "personal.create_cuenta_ajena": Intento(
        "owner",
        "users",
        lambda lv, ib, x: lv.personal.create(name="Con cuenta ajena", user_id=x, notes=None),
        "EmployeeService.create",
    ),
    "pago_personal.create_persona_ajena": Intento(
        "persona",
        "employees",
        lambda lv, ib, x: _pago_personal(lv, x, amount_cents=77_000),
        "StaffPaymentService.create",
    ),
    "pago_personal.pay": Intento(
        "pago_personal_pendiente",
        "staff_payments",
        lambda lv, ib, x: lv.pagos_personal.pay(
            x, payment_method_id=ib["efectivo"], paid_on=T.date(), idempotency_key=k()
        ),
        "StaffPaymentService.pay",
    ),
    "pago_personal.void": Intento(
        "pago_personal",
        "staff_payments",
        lambda lv, ib, x: lv.pagos_personal.void(x, reason="Cargado dos veces"),
        "StaffPaymentService.void",
    ),
    "cash.void_closing": Intento(
        "cierre",
        "cash_closings",
        lambda lv, ib, x: lv.caja.void_closing(x, reason="Cargado dos veces"),
        "CashService.void_closing",
    ),
    "job.void_payment": Intento(
        "pago",
        "payments",
        lambda lv, ib, x: lv.jobs.void_payment(
            x, idempotency_key=k(), occurred_at=T, reason="Cargado dos veces"
        ),
        "JobService.void_payment",
    ),
    "job.cancel_for_delay": Intento(
        "job_turno_presente",
        "jobs",
        lambda lv, ib, x: lv.jobs.cancel_for_delay(
            x, idempotency_key=k(), occurred_at=T + timedelta(minutes=40)
        ),
        "JobService.cancel_for_delay",
    ),
    "job.reverse_retention": Intento(
        "job_cancelado_demora",
        "jobs",
        lambda lv, ib, x: lv.jobs.reverse_retention(
            x, idempotency_key=k(), occurred_at=T, reason="Avisó por WhatsApp"
        ),
        "JobService.reverse_retention",
    ),
    "job.record_inspection": Intento(
        "job_presente",
        "jobs",
        lambda lv, ib, x: lv.jobs.record_inspection(
            x, idempotency_key=k(), occurred_at=T, pre_existing_damage="rayón"
        ),
        "JobService.record_inspection",
    ),
    "job.adjust_price": Intento(
        "job_presente",
        "jobs",
        lambda lv, ib, x: lv.jobs.adjust_price(
            x,
            idempotency_key=k(),
            occurred_at=T,
            surcharge_cents=0,
            discount_cents=100_000,
            reason="Cliente frecuente",
        ),
        "JobService.adjust_price",
    ),
    "job.receive.booking": Intento(
        "booking_conf",
        "bookings",
        lambda lv, ib, x: lv.jobs.receive(idempotency_key=k(), arrived_at=T, booking_id=x),
        "JobService.receive",
    ),
    "job.receive.vehicle": Intento(
        "vehiculo",
        "vehicles",
        lambda lv, ib, x: _walk_in(lv, ib, vehicle_id=x),
        "JobService.receive",
    ),
    "job.receive.vehicle_size": Intento(
        "auto",
        "vehicle_sizes",
        lambda lv, ib, x: _walk_in(lv, ib, vehicle_size_id=x),
        "JobService.receive",
    ),
    "job.receive.service": Intento(
        "lavado",
        "services",
        lambda lv, ib, x: _walk_in(lv, ib, service_ids=[x]),
        "JobService.receive",
    ),
    "job.receive.customer": Intento(
        "cliente",
        "customers",
        lambda lv, ib, x: _walk_in(lv, ib, customer_id=x),
        "JobService.receive",
    ),
    "job.receive.resource": Intento(
        "puesto",
        "resources",
        lambda lv, ib, x: _walk_in(lv, ib, resource_id=x),
        "JobService.receive",
    ),
    "job.receive.quote": Intento(
        "quote_aceptado",
        "quotes",
        # servicio A_COTIZAR de B con la cotización ACEPTADO de A
        lambda lv, ib, x: _walk_in(lv, ib, service_ids=[ib["tapizado"]], quote_id=x),
        "JobService.receive",
    ),
    "job.receive.responsible": Intento(
        "owner",
        "users",
        lambda lv, ib, x: _walk_in(lv, ib, responsible_user_id=x),
        "JobService.receive",
    ),
    # ── JobService: carga retrospectiva (F6) ──
    "job.record_retrospective.vehicle": Intento(
        "vehiculo",
        "vehicles",
        lambda lv, ib, x: _retro_job(lv, ib, vehicle_id=x),
        "JobService.record_retrospective",
    ),
    "job.record_retrospective.vehicle_size": Intento(
        "auto",
        "vehicle_sizes",
        lambda lv, ib, x: _retro_job(lv, ib, vehicle_size_id=x),
        "JobService.record_retrospective",
    ),
    "job.record_retrospective.service": Intento(
        "lavado",
        "services",
        lambda lv, ib, x: _retro_job(lv, ib, service_ids=[x]),
        "JobService.record_retrospective",
    ),
    "job.record_retrospective.customer": Intento(
        "cliente",
        "customers",
        lambda lv, ib, x: _retro_job(lv, ib, customer_id=x),
        "JobService.record_retrospective",
    ),
    "job.record_retrospective.resource": Intento(
        "puesto",
        "resources",
        lambda lv, ib, x: _retro_job(lv, ib, resource_id=x),
        "JobService.record_retrospective",
    ),
    "job.record_retrospective.responsible": Intento(
        "owner",
        "users",
        lambda lv, ib, x: _retro_job(lv, ib, responsible_user_id=x),
        "JobService.record_retrospective",
    ),
    "job.record_retrospective.medio": Intento(
        "efectivo",
        "payment_methods",
        lambda lv, ib, x: _retro_job(lv, ib, payment=RetroPayment(payment_method_id=x)),
        "JobService.record_retrospective:payment.payment_method_id",
    ),
    # ── OperationService (F6) ──
    "op.job_detail": Intento(
        "job_presente",
        "jobs",
        lambda lv, ib, x: lv.operacion.job_detail(x),
        "OperationService.job_detail",
    ),
    "op.receive_job.booking": Intento(
        "booking_conf",
        "bookings",
        lambda lv, ib, x: lv.operacion.receive_job(idempotency_key=k(), arrived_at=T, booking_id=x),
        "OperationService.receive_job",
    ),
    "op.receive_job.vehicle": Intento(
        "vehiculo",
        "vehicles",
        lambda lv, ib, x: _recibir(lv, ib, vehicle_id=x),
        "OperationService.receive_job",
    ),
    "op.receive_job.vehicle_size": Intento(
        "auto",
        "vehicle_sizes",
        lambda lv, ib, x: _recibir(lv, ib, vehicle_size_id=x),
        "OperationService.receive_job",
    ),
    "op.receive_job.service": Intento(
        "lavado",
        "services",
        lambda lv, ib, x: _recibir(lv, ib, service_ids=[x]),
        "OperationService.receive_job",
    ),
    "op.receive_job.customer": Intento(
        "cliente",
        "customers",
        lambda lv, ib, x: _recibir(lv, ib, customer_id=x),
        "OperationService.receive_job",
    ),
    "op.receive_job.resource": Intento(
        "puesto",
        "resources",
        lambda lv, ib, x: _recibir(lv, ib, resource_id=x),
        "OperationService.receive_job",
    ),
    "op.receive_job.quote": Intento(
        "quote_aceptado",
        "quotes",
        lambda lv, ib, x: _recibir(lv, ib, service_ids=[ib["tapizado"]], quote_id=x),
        "OperationService.receive_job",
    ),
    "op.record_retrospective_job.vehicle_size": Intento(
        "auto",
        "vehicle_sizes",
        lambda lv, ib, x: _retro_op(lv, ib, vehicle_size_id=x),
        "OperationService.record_retrospective_job",
    ),
    "op.record_retrospective_job.service": Intento(
        "lavado",
        "services",
        lambda lv, ib, x: _retro_op(lv, ib, service_ids=[x]),
        "OperationService.record_retrospective_job",
    ),
    "op.record_retrospective_job.resource": Intento(
        "puesto",
        "resources",
        lambda lv, ib, x: _retro_op(lv, ib, resource_id=x),
        "OperationService.record_retrospective_job",
    ),
    "op.record_retrospective_job.medio": Intento(
        "efectivo",
        "payment_methods",
        lambda lv, ib, x: _retro_op(lv, ib, payment=RetroPayment(payment_method_id=x)),
        "OperationService.record_retrospective_job:payment.payment_method_id",
    ),
    "op.create_manual_booking.resource": Intento(
        "puesto",
        "resources",
        lambda lv, ib, x: _turno_a_mano(lv, ib, resource_id=x),
        "OperationService.create_manual_booking",
    ),
    "op.create_manual_booking.vehicle_size": Intento(
        "auto",
        "vehicle_sizes",
        lambda lv, ib, x: _turno_a_mano(lv, ib, vehicle_size_id=x),
        "OperationService.create_manual_booking",
    ),
    "op.create_manual_booking.service": Intento(
        "lavado",
        "services",
        lambda lv, ib, x: _turno_a_mano(lv, ib, service_ids=[x]),
        "OperationService.create_manual_booking",
    ),
    "op.create_manual_booking.medio": Intento(
        "efectivo",
        "payment_methods",
        lambda lv, ib, x: _turno_a_mano_con_sena(lv, ib, x),
        "OperationService.create_manual_booking:deposit.payment_method_id",
    ),
    # ── BookingService ──
    "booking.get": Intento(
        "booking_conf", "bookings", lambda lv, ib, x: lv.turnos.get(x), "BookingService.get"
    ),
    "booking.confirm_deposit": Intento(
        "booking_pend_sena",
        "bookings",
        lambda lv, ib, x: lv.turnos.confirm_deposit(x, lv.pago(SENA), now=AHORA),
        "BookingService.confirm_deposit",
    ),
    "booking.confirm_deposit.medio": Intento(
        "efectivo",
        "payment_methods",
        lambda lv, ib, x: lv.turnos.confirm_deposit(
            ib["booking_pend_sena"], lv.pago(SENA, medio=x), now=AHORA
        ),
        "BookingService.confirm_deposit:payment.payment_method_id",
    ),
    "booking.confirm_late": Intento(
        "booking_vencido",
        "bookings",
        # con seña (F4): si el turno se leyera, se confirmaría con el pago
        lambda lv, ib, x: lv.turnos.confirm_late(
            x, now=AHORA + timedelta(minutes=30), payment=lv.pago(SENA)
        ),
        "BookingService.confirm_late",
    ),
    "booking.confirm_late.medio": Intento(
        "efectivo",
        "payment_methods",
        lambda lv, ib, x: lv.turnos.confirm_late(
            ib["booking_vencido"], now=AHORA + timedelta(minutes=30), payment=lv.pago(SENA, medio=x)
        ),
        "BookingService.confirm_late:payment.payment_method_id",
    ),
    "booking.record_deposit_after_slot_lost": Intento(
        "booking_perdido",
        "bookings",
        lambda lv, ib, x: lv.turnos.record_deposit_after_slot_lost(
            x, lv.pago(SENA), now=AHORA + timedelta(minutes=30)
        ),
        "BookingService.record_deposit_after_slot_lost",
    ),
    "booking.record_deposit_after_slot_lost.medio": Intento(
        "efectivo",
        "payment_methods",
        lambda lv, ib, x: lv.turnos.record_deposit_after_slot_lost(
            ib["booking_perdido"], lv.pago(SENA, medio=x), now=AHORA + timedelta(minutes=30)
        ),
        "BookingService.record_deposit_after_slot_lost:payment.payment_method_id",
    ),
    "booking.cancel_by_client": Intento(
        "booking_conf",
        "bookings",
        lambda lv, ib, x: lv.turnos.cancel_by_client(x, now=AHORA),
        "BookingService.cancel_by_client",
    ),
    "booking.cancel_operational": Intento(
        "booking_conf",
        "bookings",
        lambda lv, ib, x: lv.turnos.cancel_operational(x, requested_at=AHORA, reason="Lluvia"),
        "BookingService.cancel_operational",
    ),
    "booking.mark_no_show": Intento(
        "booking_conf",
        "bookings",
        lambda lv, ib, x: lv.turnos.mark_no_show(x, now=T + timedelta(days=1)),
        "BookingService.mark_no_show",
    ),
    "booking.create.resource": Intento(
        "puesto",
        "resources",
        lambda lv, ib, x: _turno_b(lv, ib, resource_id=x),
        "BookingService.create",
    ),
    "booking.create.customer": Intento(
        "cliente",
        "customers",
        lambda lv, ib, x: _turno_b(lv, ib, customer_id=x),
        "BookingService.create",
    ),
    "booking.create.service": Intento(
        "lavado",
        "services",
        lambda lv, ib, x: _turno_b(lv, ib, service_ids=[x]),
        "BookingService.create",
    ),
    "booking.create.vehicle_size": Intento(
        "auto",
        "vehicle_sizes",
        lambda lv, ib, x: _turno_b(lv, ib, vehicle_size_id=x),
        "BookingService.create",
    ),
    "booking.create.vehicle": Intento(
        "vehiculo",
        "vehicles",
        lambda lv, ib, x: _turno_b(lv, ib, vehicle_id=x),
        "BookingService.create",
    ),
    "booking.add_block": Intento(
        "puesto",
        "resources",
        lambda lv, ib, x: lv.turnos.add_block(
            starts_at=T, ends_at=T + timedelta(hours=1), resource_id=x
        ),
        "BookingService.add_block",
    ),
    # ── Bandeja del dueño (PR 5.3) ──
    "booking.confirm_deposit_or_late": Intento(
        "booking_pend_sena",
        "bookings",
        lambda lv, ib, x: lv.turnos.confirm_deposit_or_late(x, lv.pago(SENA), now=AHORA),
        "BookingService.confirm_deposit_or_late",
    ),
    "booking.confirm_deposit_or_late.medio": Intento(
        "efectivo",
        "payment_methods",
        lambda lv, ib, x: lv.turnos.confirm_deposit_or_late(
            ib["booking_pend_sena"], lv.pago(SENA, medio=x), now=AHORA
        ),
        "BookingService.confirm_deposit_or_late:payment.payment_method_id",
    ),
    "booking.approve_review": Intento(
        "booking_revision",
        "bookings",
        lambda lv, ib, x: lv.turnos.approve_review(x, now=AHORA),
        "BookingService.approve_review",
    ),
    "booking.reject_review": Intento(
        "booking_revision",
        "bookings",
        lambda lv, ib, x: lv.turnos.reject_review(x, reason="Sin lugar", now=AHORA),
        "BookingService.reject_review",
    ),
    "booking.reschedule": Intento(
        "booking_conf",
        "bookings",
        lambda lv, ib, x: lv.turnos.reschedule(x, now=AHORA, resource_id=ib["puesto"]),
        "BookingService.reschedule",
    ),
    "booking.reschedule.resource": Intento(
        "puesto",
        "resources",
        lambda lv, ib, x: lv.turnos.reschedule(ib["booking_conf"], now=AHORA, resource_id=x),
        "BookingService.reschedule",
    ),
    "inbox.detail": Intento(
        "booking_conf",
        "bookings",
        lambda lv, ib, x: bandeja(lv).detail(x, now=AHORA),
        "BookingInboxService.detail",
    ),
    "inbox.mark_incident": Intento(
        "booking_conf",
        "bookings",
        lambda lv, ib, x: bandeja(lv).mark_incident(x, reason="No avisó"),
        "BookingInboxService.mark_incident",
    ),
    "inbox.void_incident_mark": Intento(
        "marca",
        "customer_incident_marks",
        lambda lv, ib, x: bandeja(lv).void_incident_mark(x),
        "BookingInboxService.void_incident_mark",
    ),
    # ── AgendaService (F5) ──
    "agenda.create_block": Intento(
        "puesto",
        "resources",
        lambda lv, ib, x: lv.agenda.create_block(DIA_AGENDA, resource_id=x),
        "AgendaService.create_block",
    ),
    "agenda.void_block": Intento(
        "bloqueo",
        "schedule_blocks",
        lambda lv, ib, x: lv.agenda.void_block(x),
        "AgendaService.void_block",
    ),
    "agenda.create_opening": Intento(
        "puesto",
        "resources",
        lambda lv, ib, x: lv.agenda.create_opening(DIA_AGENDA, resource_id=x),
        "AgendaService.create_opening",
    ),
    "agenda.void_opening": Intento(
        "apertura",
        "schedule_openings",
        lambda lv, ib, x: lv.agenda.void_opening(x),
        "AgendaService.void_opening",
    ),
    "agenda.availability.vehicle_size": Intento(
        "auto",
        "vehicle_sizes",
        lambda lv, ib, x: lv.agenda.availability(
            day=T.date(), vehicle_size_id=x, service_ids=[ib["lavado"]], now=AHORA
        ),
        "AgendaService.availability",
    ),
    "agenda.availability.service": Intento(
        "lavado",
        "services",
        lambda lv, ib, x: lv.agenda.availability(
            day=T.date(), vehicle_size_id=ib["auto"], service_ids=[x], now=AHORA
        ),
        "AgendaService.availability",
    ),
    "agenda.count_incidents": Intento(
        "cliente",
        "customers",
        lambda lv, ib, x: lv.agenda.count_incidents(x, now=AHORA),
        "AgendaService.count_incidents",
    ),
    # ── QuoteService ──
    "quote.quote": Intento(
        "quote_pendiente",
        "quotes",
        lambda lv, ib, x: lv.cotizaciones.quote(
            x, agreed_price_cents=1, agreed_duration_min=60, quoted_at=AHORA
        ),
        "QuoteService.quote",
    ),
    "quote.accept": Intento(
        "quote_cotizado",
        "quotes",
        lambda lv, ib, x: lv.cotizaciones.accept(x, decided_at=AHORA, now=AHORA),
        "QuoteService.accept",
    ),
    "quote.reject": Intento(
        "quote_cotizado",
        "quotes",
        lambda lv, ib, x: lv.cotizaciones.reject(x, decided_at=AHORA),
        "QuoteService.reject",
    ),
    "quote.cancel": Intento(
        "quote_pendiente",
        "quotes",
        lambda lv, ib, x: lv.cotizaciones.cancel(x, decided_at=AHORA),
        "QuoteService.cancel",
    ),
    "quote.expire": Intento(
        "quote_pendiente",
        "quotes",
        lambda lv, ib, x: lv.cotizaciones.expire(x, now=AHORA + timedelta(hours=2)),
        "QuoteService.expire",
    ),
    "quote.create.customer": Intento(
        "cliente",
        "customers",
        lambda lv, ib, x: _cotizacion_b(lv, ib, customer_id=x),
        "QuoteService.create",
    ),
    "quote.create.service": Intento(
        "tapizado",
        "services",
        lambda lv, ib, x: _cotizacion_b(lv, ib, service_id=x),
        "QuoteService.create",
    ),
    "quote.create.vehicle_size": Intento(
        "auto",
        "vehicle_sizes",
        lambda lv, ib, x: _cotizacion_b(lv, ib, vehicle_size_id=x),
        "QuoteService.create",
    ),
    "quote.create.vehicle": Intento(
        "vehiculo",
        "vehicles",
        lambda lv, ib, x: _cotizacion_b(lv, ib, vehicle_id=x),
        "QuoteService.create",
    ),
    # ── DepositResolutionService ──
    "deposit.resolve": Intento(
        "cancelacion",
        "cancellations",
        lambda lv, ib, x: lv.senas.resolve(
            x, status=DepositStatus.REPROGRAMADA, reason="Pasa al sábado", resolved_at=T
        ),
        "DepositResolutionService.resolve",
    ),
    "deposit.resolve.medio": Intento(
        "efectivo",
        "payment_methods",
        lambda lv, ib, x: lv.senas.resolve(
            ib["cancelacion"],
            status=DepositStatus.DEVUELTA,
            reason="Transferido",
            resolved_at=T,
            refund=lv.pago(SENA, medio=x),
        ),
        "DepositResolutionService.resolve:refund.payment_method_id",
    ),
    # ── Clientes, vehículos y catálogo ──
    "vehicle.link_customer.customer": Intento(
        "cliente",
        "customers",
        lambda lv, ib, x: lv.vehiculos.link_customer(x, ib["vehiculo"]),
        "VehicleService.link_customer",
    ),
    "vehicle.link_customer.vehicle": Intento(
        "vehiculo",
        "vehicles",
        lambda lv, ib, x: lv.vehiculos.link_customer(ib["cliente"], x),
        "VehicleService.link_customer",
    ),
    "vehicle.resolve_by_plate.size": Intento(
        "auto",
        "vehicle_sizes",
        lambda lv, ib, x: lv.vehiculos.resolve_by_plate("AC 999 ZZ", vehicle_size_id=x),
        "VehicleService.resolve_by_plate",
    ),
    "catalog.set_price.service": Intento(
        "lavado",
        "services",
        lambda lv, ib, x: lv.catalogo.set_price(x, ib["auto"], price_cents=1, duration_min=60),
        "CatalogService.set_price",
    ),
    "catalog.set_price.size": Intento(
        "auto",
        "vehicle_sizes",
        lambda lv, ib, x: lv.catalogo.set_price(ib["lavado"], x, price_cents=1, duration_min=60),
        "CatalogService.set_price",
    ),
    "catalog.change_pricing_mode": Intento(
        "lavado",
        "services",
        lambda lv, ib, x: lv.catalogo.change_pricing_mode(x, PricingMode.A_COTIZAR),
        "CatalogService.change_pricing_mode",
    ),
    "catalog.check_service": Intento(
        "lavado",
        "services",
        lambda lv, ib, x: lv.catalogo.check_service(x),
        "CatalogService.check_service",
    ),
    "catalog.get_vehicle_size": Intento(
        "auto",
        "vehicle_sizes",
        lambda lv, ib, x: lv.catalogo.get_vehicle_size(x),
        "CatalogService.get_vehicle_size",
    ),
    "catalog.update_vehicle_size": Intento(
        "auto",
        "vehicle_sizes",
        lambda lv, ib, x: lv.catalogo.update_vehicle_size(x, label="Pisado"),
        "CatalogService.update_vehicle_size",
    ),
    "catalog.void_vehicle_size": Intento(
        "auto",
        "vehicle_sizes",
        lambda lv, ib, x: lv.catalogo.void_vehicle_size(x),
        "CatalogService.void_vehicle_size",
    ),
    "catalog.get_resource": Intento(
        "puesto",
        "resources",
        lambda lv, ib, x: lv.catalogo.get_resource(x),
        "CatalogService.get_resource",
    ),
    "catalog.update_resource": Intento(
        "puesto",
        "resources",
        lambda lv, ib, x: lv.catalogo.update_resource(x, name="Pisado"),
        "CatalogService.update_resource",
    ),
    "catalog.void_resource": Intento(
        "puesto",
        "resources",
        lambda lv, ib, x: lv.catalogo.void_resource(x),
        "CatalogService.void_resource",
    ),
    "catalog.get_business_hours": Intento(
        "horario",
        "business_hours",
        lambda lv, ib, x: lv.catalogo.get_business_hours(x),
        "CatalogService.get_business_hours",
    ),
    "catalog.update_business_hours": Intento(
        "horario",
        "business_hours",
        lambda lv, ib, x: lv.catalogo.update_business_hours(x, closes_at=time(20, 0)),
        "CatalogService.update_business_hours",
    ),
    "catalog.void_business_hours": Intento(
        "horario",
        "business_hours",
        lambda lv, ib, x: lv.catalogo.void_business_hours(x),
        "CatalogService.void_business_hours",
    ),
    "catalog.get_payment_method": Intento(
        "efectivo",
        "payment_methods",
        lambda lv, ib, x: lv.catalogo.get_payment_method(x),
        "CatalogService.get_payment_method",
    ),
    "catalog.update_payment_method": Intento(
        "efectivo",
        "payment_methods",
        lambda lv, ib, x: lv.catalogo.update_payment_method(x, label="Pisado"),
        "CatalogService.update_payment_method",
    ),
    "catalog.void_payment_method": Intento(
        "efectivo",
        "payment_methods",
        lambda lv, ib, x: lv.catalogo.void_payment_method(x),
        "CatalogService.void_payment_method",
    ),
    "job.apply_reward": Intento(
        "job_finalizado",
        "jobs",
        lambda lv, ib, x: _con_vale(lv, x),
        "JobService.apply_reward",
    ),
    "job.apply_reward.premio": Intento(
        "premio",
        "rewards",
        lambda lv, ib, x: _en_job_propio(lv, x),
        "JobService.apply_reward",
    ),
    "job.remove_reward": Intento(
        "job_con_premio",
        "jobs",
        lambda lv, ib, x: lv.jobs.remove_reward(
            x, idempotency_key=k(), occurred_at=T, is_owner=True, reason="x"
        ),
        "JobService.remove_reward",
    ),
    "job.assign_customer": Intento(
        "job_presente",
        "jobs",
        lambda lv, ib, x: lv.jobs.assign_customer(
            x, lv.cliente, idempotency_key=k(), occurred_at=T, is_owner=True
        ),
        "JobService.assign_customer",
    ),
    "job.assign_customer.cliente": Intento(
        "cliente",
        "customers",
        lambda lv, ib, x: lv.jobs.assign_customer(
            ib["job_presente"], x, idempotency_key=k(), occurred_at=T, is_owner=True
        ),
        "JobService.assign_customer",
    ),
    "loyalty.create_promo.servicios": Intento(
        "lavado",
        "services",
        lambda lv, ib, x: fidelidad(lv).create_promo(
            name="P", earn_type=EarnType.VISITAS, rule=_regla(x, premio=ib["lavado"])
        ),
        "LoyaltyService.create_promo:rule.service_ids",
    ),
    "loyalty.create_promo.premio": Intento(
        "lavado",
        "services",
        lambda lv, ib, x: fidelidad(lv).create_promo(
            name="P", earn_type=EarnType.VISITAS, rule=_regla(ib["lavado"], premio=x)
        ),
        "LoyaltyService.create_promo:rule.reward_service_id",
    ),
    "loyalty.update_promo": Intento(
        "promo",
        "loyalty_promos",
        lambda lv, ib, x: fidelidad(lv).update_promo(x, name="Pisada", rule=_regla(ib["lavado"])),
        "LoyaltyService.update_promo",
    ),
    "loyalty.update_promo.servicios": Intento(
        "lavado",
        "services",
        lambda lv, ib, x: _promo_propia(
            lv,
            lambda p: fidelidad(lv).update_promo(p, name="P", rule=_regla(x, premio=ib["lavado"])),
            ib,
        ),
        "LoyaltyService.update_promo:rule.service_ids",
    ),
    "loyalty.update_promo.premio": Intento(
        "lavado",
        "services",
        lambda lv, ib, x: _promo_propia(
            lv,
            lambda p: fidelidad(lv).update_promo(p, name="P", rule=_regla(ib["lavado"], premio=x)),
            ib,
        ),
        "LoyaltyService.update_promo:rule.reward_service_id",
    ),
    "loyalty.activate": Intento(
        "promo",
        "loyalty_promos",
        lambda lv, ib, x: fidelidad(lv).activate(x),
        "LoyaltyService.activate",
    ),
    "loyalty.deactivate": Intento(
        "promo",
        "loyalty_promos",
        lambda lv, ib, x: fidelidad(lv).deactivate(x),
        "LoyaltyService.deactivate",
    ),
    "loyalty.delete_promo": Intento(
        "promo",
        "loyalty_promos",
        lambda lv, ib, x: fidelidad(lv).delete_promo(x),
        "LoyaltyService.delete_promo",
    ),
    "loyalty.open_cards": Intento(
        "promo",
        "loyalty_promos",
        lambda lv, ib, x: fidelidad(lv).open_cards(x),
        "LoyaltyService.open_cards",
    ),
    "loyalty.customer_loyalty": Intento(
        "cliente",
        "customers",
        lambda lv, ib, x: fidelidad(lv).customer_loyalty(x),
        "LoyaltyService.customer_loyalty",
    ),
    "loyalty.recalculate": Intento(
        "cliente",
        "customers",
        lambda lv, ib, x: fidelidad(lv).recalculate(x),
        "LoyaltyService.recalculate",
    ),
    "loyalty.adjust.cliente": Intento(
        "cliente",
        "customers",
        lambda lv, ib, x: _promo_propia(
            lv, lambda p: fidelidad(lv).adjust(x, p, delta=1, reason="x"), ib
        ),
        "LoyaltyService.adjust",
    ),
    "loyalty.adjust.promo": Intento(
        "promo",
        "loyalty_promos",
        lambda lv, ib, x: fidelidad(lv).adjust(lv.cliente, x, delta=1, reason="x"),
        "LoyaltyService.adjust",
    ),
    "loyalty.grant_reward.cliente": Intento(
        "cliente",
        "customers",
        lambda lv, ib, x: fidelidad(lv).grant_reward(
            customer_id=x, kind=RewardKind.MONTO, value=1, reason="x"
        ),
        "LoyaltyService.grant_reward",
    ),
    "loyalty.grant_reward.servicio": Intento(
        "lavado",
        "services",
        lambda lv, ib, x: fidelidad(lv).grant_reward(
            customer_id=ib["cliente"], kind=RewardKind.SERVICIO_GRATIS, service_id=x, reason="x"
        ),
        "LoyaltyService.grant_reward",
    ),
    "loyalty.void_reward": Intento(
        "premio",
        "rewards",
        lambda lv, ib, x: fidelidad(lv).void_reward(x, reason="x"),
        "LoyaltyService.void_reward",
    ),
    "loyalty_report.summary": Intento(
        "promo",
        "loyalty_promos",
        lambda lv, ib, x: reportes(lv).summary(promo_id=x, date_from=T.date(), date_to=T.date()),
        "LoyaltyReportService.summary",
    ),
    "loyalty_report.customers": Intento(
        "promo",
        "loyalty_promos",
        lambda lv, ib, x: reportes(lv).customers("TODOS", promo_id=x, limit=10, offset=0),
        "LoyaltyReportService.customers",
    ),
    "loyalty_report.rewards": Intento(
        "promo",
        "loyalty_promos",
        lambda lv, ib, x: reportes(lv).rewards(promo_id=x, limit=10, offset=0),
        "LoyaltyReportService.rewards",
    ),
    "loyalty_report.stamped_jobs": Intento(
        "promo",
        "loyalty_promos",
        lambda lv, ib, x: reportes(lv).stamped_jobs(
            promo_id=x, date_from=T.date(), date_to=T.date(), limit=10, offset=0
        ),
        "LoyaltyReportService.stamped_jobs",
    ),
    "consent.require_customer": Intento(
        "cliente",
        "customers",
        lambda lv, ib, x: permisos(lv).require_customer(x),
        "ConsentService.require_customer",
    ),
    "consent.record_from_counter": Intento(
        "cliente",
        "customers",
        lambda lv, ib, x: permisos(lv).record_from_counter(x),
        "ConsentService.record_from_counter",
    ),
    "notification.retry": Intento(
        "aviso",
        "notifications",
        lambda lv, ib, x: avisos(lv).retry(x),
        "NotificationAdminService.retry",
    ),
}

#: Operaciones públicas que reciben un `uuid.UUID` y **no** terminan en `NotFoundError`,
#: con dónde se cubren.
CUBIERTAS_APARTE: dict[str, str] = {
    "BookingService.expire_holds": "test_expire_holds_con_el_puesto_de_a_no_vence_nada",
    "StaffPaymentService.page": "filtra por employee_id: lo cubre test_aislamiento_repositorios",
    "CashService.movements": "test_movimientos_filtrando_por_el_medio_de_a_no_trae_nada",
    "CashService.movements_for_csv": "test_movimientos_filtrando_por_el_medio_de_a_no_trae_nada",
}


def _es_uuid(anotacion: Any) -> bool:
    return anotacion is uuid.UUID or uuid.UUID in getattr(anotacion, "__args__", ())


def _dataclass_de(anotacion: Any) -> type | None:
    """El dataclass de entrada de una anotación (`PaymentInput` o `PaymentInput | None`)."""
    for candidato in (anotacion, *getattr(anotacion, "__args__", ())):
        if inspect.isclass(candidato) and dataclasses.is_dataclass(candidato):
            return candidato
    return None


def operaciones_con_id() -> set[str]:
    """Cada entrada con un `uuid.UUID` de cada operación pública de los servicios exportados.

    `Servicio.metodo` si recibe un `uuid.UUID` directo; `Servicio.metodo:param.campo` por cada
    `uuid.UUID` dentro de un dataclass de entrada (el medio de pago de un `PaymentInput`).
    """
    encontradas = set()
    for nombre in paquete_servicios.__all__:
        cls = getattr(paquete_servicios, nombre)
        if not (inspect.isclass(cls) and issubclass(cls, ServiceBase)):
            continue
        for metodo, fn in inspect.getmembers(cls, inspect.iscoroutinefunction):
            if metodo.startswith("_"):
                continue
            operacion = f"{cls.__name__}.{metodo}"
            anotaciones = inspect.get_annotations(fn, eval_str=True)
            for param, anotacion in anotaciones.items():
                if param == "return":
                    continue
                if _es_uuid(anotacion):
                    encontradas.add(operacion)
                entrada = _dataclass_de(anotacion)
                if entrada is None:
                    continue
                for campo, tipo in typing.get_type_hints(entrada).items():
                    if _es_uuid(tipo):
                        encontradas.add(f"{operacion}:{param}.{campo}")
    return encontradas


def sin_id(mensaje: str, id_: uuid.UUID) -> str:
    return mensaje.replace(str(id_), "<id>")


#: Intentos cuyo control con el tenant A no aplica: combinan una fila de B con un id de A (el
#: "propio" de A sería una fila de B) o pasan un id de catálogo en una alta.
CONTROL_NO_APLICA: frozenset[str] = frozenset(
    nombre
    for nombre, intento in INTENTOS.items()
    if nombre.endswith(".medio")
    or intento.de_a
    in {"vehiculo", "auto", "lavado", "cliente", "puesto", "owner", "tapizado", "quote_aceptado"}
)
