"""Caja de la F7 — FASE-7-CONTRATO §3, §4 (M1 a M11) y §5.1. Datos sintéticos.

Las cuentas están hechas a mano (no con el código bajo prueba): el lavado vale `PRECIO_FIJO`
($ 20.000) y el crédito cobra 5 % de comisión; las propinas, también.
"""

import random
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import func, select

from app.application.services.cash_service import ClosingExistsError, mask_plate
from app.application.services.errors import IdempotencyKeyReusedError, NotFoundError
from app.domain.enums import (
    CashDirection,
    CashMovementKind,
    JobEventType,
    JobStatus,
    PaymentKind,
)
from app.domain.exceptions import GuardFailedError, InvalidTransition
from app.domain.money import apply_bps
from app.persistence.models import CashMovement, Payment
from app.tests.application._armado import (
    COMISION_CREDITO_BPS,
    PRECIO_FIJO,
    Lavadero,
    T,
    armar,
)

DIA = date(2026, 9, 21)  # T = 10:00 UTC = 07:00 en Córdoba: el mismo día local
PRECIO = PRECIO_FIJO


@pytest_asyncio.fixture
async def lav(db_session) -> Lavadero:
    return await armar(db_session)


def _k() -> str:
    return f"k-{uuid.uuid4()}"


async def _cobrado(lav: Lavadero, *, medio: uuid.UUID | None = None, cuando: datetime = T):
    job = await lav.finalizado()
    await lav.jobs.record_payment(job.id, lav.pago(PRECIO, medio=medio, cuando=cuando))
    return job


async def _eventos(lav: Lavadero, job_id: uuid.UUID) -> list[JobEventType]:
    return [e.event_type for e in await lav.jobs.history(job_id)]


# ── La propina no es parte del servicio (M4, M5, A1) ─────────────────────────


async def test_la_propina_no_cambia_total_saldo_ni_estado_y_paga_la_comision_de_su_medio(lav):
    job = await _cobrado(lav)  # servicio en efectivo
    antes = await _eventos(lav, job.id)
    tip = await lav.jobs.record_tip(job.id, lav.pago(100_000, medio=lav.credito))
    assert (tip.kind, tip.amount_cents, tip.payment_method_id) == (
        PaymentKind.PROPINA,
        100_000,
        lav.credito,
    )
    assert tip.commission_bps == COMISION_CREDITO_BPS  # M5: la tasa del medio de la propina
    assert tip.commission_cents == apply_bps(100_000, COMISION_CREDITO_BPS) == 5_000
    assert await lav.jobs.balance(job.id) == 0  # M4
    detalle = await lav.operacion.job_detail(job.id)
    assert (detalle.total_cents, detalle.paid_cents, detalle.balance_due_cents) == (
        PRECIO,
        PRECIO,
        0,
    )
    assert [p.kind for p in detalle.payments] == [PaymentKind.SALDO]  # la propina no está acá
    assert [p.id for p in detalle.tips] == [tip.id]
    assert detalle.job.status == JobStatus.COBRADO
    nuevos = (await _eventos(lav, job.id))[len(antes) :]
    assert nuevos == [JobEventType.PAYMENT_RECORDED]  # sin JOB_SETTLED ni cambio de estado


async def test_una_propina_en_un_job_finalizado_no_lo_cobra_aunque_iguale_el_total(lav):
    job = await lav.finalizado()
    await lav.jobs.record_tip(job.id, lav.pago(PRECIO))  # una propina del tamaño del servicio
    assert await lav.jobs.balance(job.id) == PRECIO
    assert (await lav.jobs.get(job.id)).status == JobStatus.FINALIZADO
    assert JobEventType.JOB_SETTLED not in await _eventos(lav, job.id)


async def test_la_propina_solo_se_deja_con_el_trabajo_terminado(lav):
    presente = await lav.walk_in()
    with pytest.raises(GuardFailedError):
        await lav.jobs.record_tip(presente.id, lav.pago(10_000))
    cancelado_demora = await lav.recibido(llegada=T + timedelta(minutes=30))
    await lav.jobs.cancel_for_delay(
        cancelado_demora.id, idempotency_key=_k(), occurred_at=T + timedelta(minutes=45)
    )
    with pytest.raises(GuardFailedError):
        await lav.jobs.record_tip(cancelado_demora.id, lav.pago(10_000))


async def test_record_payment_no_acepta_una_propina(lav):
    job = await lav.finalizado()
    with pytest.raises(GuardFailedError):
        await lav.jobs.record_payment(job.id, lav.pago(1_000), kind=PaymentKind.PROPINA)


async def test_la_propina_es_idempotente_y_su_clave_no_sirve_para_otro_cobro(lav):
    job = await _cobrado(lav)
    clave = _k()
    uno = await lav.jobs.record_tip(job.id, lav.pago(50_000, clave))
    dos = await lav.jobs.record_tip(job.id, lav.pago(50_000, clave))  # M1: reenvío
    assert uno.id == dos.id
    cuantas = await lav.session.scalar(
        select(func.count()).select_from(Payment).where(Payment.kind == PaymentKind.PROPINA)
    )
    assert cuantas == 1
    with pytest.raises(IdempotencyKeyReusedError):  # la clave de una propina no cobra un saldo
        await lav.jobs.record_payment(job.id, lav.pago(1_000, clave))
    saldo = await lav.finalizado()
    clave_saldo = _k()
    await lav.jobs.record_payment(saldo.id, lav.pago(1_000, clave_saldo))
    with pytest.raises(IdempotencyKeyReusedError):  # ni la de un saldo registra una propina
        await lav.jobs.record_tip(saldo.id, lav.pago(1_000, clave_saldo))


async def test_la_agenda_del_dia_con_propinas_calcula_bien_lo_pagado(lav):
    job = await _cobrado(lav)
    await lav.jobs.record_tip(job.id, lav.pago(30_000))
    vista = await lav.operacion.day(DIA)
    (entrada,) = [e for e in vista.entries if e.job is not None and e.job.id == job.id]
    assert (entrada.paid_cents, entrada.balance_due_cents) == (PRECIO, 0)


async def test_anular_una_propina_la_saca_de_caja_y_no_toca_el_job(lav):
    job = await _cobrado(lav)
    tip = await lav.jobs.record_tip(job.id, lav.pago(40_000))
    antes = await _eventos(lav, job.id)
    await lav.jobs.void_payment(
        tip.id, idempotency_key=_k(), occurred_at=T, reason="Error de carga"
    )
    assert (await lav.jobs.get(job.id)).status == JobStatus.COBRADO
    assert await lav.jobs.balance(job.id) == 0
    assert (await _eventos(lav, job.id))[len(antes) :] == [JobEventType.PAYMENT_VOIDED]
    dia = await lav.caja.day(DIA)
    assert dia.tips_cents == 0 and dia.cash_cents == PRECIO  # M6: solo queda el servicio
    assert (await lav.caja.tips(DIA, DIA)).gross_cents == 0


# ── "Cobrar y entregar" (D7-2, A2) ───────────────────────────────────────────


async def test_cobrar_y_entregar_cobra_el_saldo_la_propina_y_retira_en_un_paso(lav):
    job = await lav.finalizado()
    clave = _k()
    resultado = await lav.jobs.charge_and_deliver(
        job.id,
        idempotency_key=clave,
        occurred_at=T,
        payment_method_id=lav.efectivo,
        tip_amount_cents=100_000,
        tip_payment_method_id=lav.credito,
    )
    assert resultado.status == JobStatus.RETIRADO and resultado.picked_up_at is not None
    detalle = await lav.operacion.job_detail(job.id)
    assert (detalle.paid_cents, detalle.balance_due_cents) == (PRECIO, 0)
    assert [(p.kind, p.amount_cents) for p in detalle.tips] == [(PaymentKind.PROPINA, 100_000)]
    assert (await lav.caja.day(DIA)).cash_cents == PRECIO + 100_000
    # M1: reenviar la acción entera no duplica nada y devuelve lo mismo.
    otra_vez = await lav.jobs.charge_and_deliver(
        job.id,
        idempotency_key=clave,
        occurred_at=T,
        payment_method_id=lav.efectivo,
        tip_amount_cents=100_000,
        tip_payment_method_id=lav.credito,
    )
    assert otra_vez.id == job.id
    movimientos = await lav.session.scalar(select(func.count()).select_from(CashMovement))
    assert movimientos == 2  # el saldo y la propina, una sola vez


async def test_cobrar_y_entregar_cobra_exactamente_el_saldo(lav):
    job = await lav.finalizado()
    await lav.jobs.record_payment(job.id, lav.pago(500_000))  # parcial: el saldo es 1_500_000
    with pytest.raises(GuardFailedError):
        await lav.jobs.charge_and_deliver(
            job.id,
            idempotency_key=_k(),
            occurred_at=T,
            payment_method_id=lav.efectivo,
            amount_cents=1_000_000,
        )
    assert (await lav.jobs.get(job.id)).status == JobStatus.FINALIZADO  # nada cambió
    ok = await lav.jobs.charge_and_deliver(
        job.id,
        idempotency_key=_k(),
        occurred_at=T,
        payment_method_id=lav.efectivo,
        amount_cents=PRECIO - 500_000,
    )
    assert ok.status == JobStatus.RETIRADO


async def test_cobrar_y_entregar_un_job_ya_pagado_no_crea_un_cobro_pero_si_la_propina(lav):
    job = await _cobrado(lav)  # COBRADO, saldo 0
    resultado = await lav.jobs.charge_and_deliver(
        job.id,
        idempotency_key=_k(),
        occurred_at=T,
        payment_method_id=lav.efectivo,
        tip_amount_cents=20_000,
        tip_payment_method_id=lav.efectivo,
    )
    assert resultado.status == JobStatus.RETIRADO
    saldos = await lav.session.scalar(
        select(func.count()).select_from(Payment).where(Payment.kind == PaymentKind.SALDO)
    )
    assert saldos == 1  # el de `_cobrado`: no se cobró dos veces


async def test_cobrar_y_entregar_desde_un_estado_que_no_corresponde_es_409_y_no_cambia_nada(lav):
    presente = await lav.walk_in()
    with pytest.raises(InvalidTransition):
        await lav.jobs.charge_and_deliver(
            presente.id, idempotency_key=_k(), occurred_at=T, payment_method_id=lav.efectivo
        )
    assert await lav.jobs.balance(presente.id) == PRECIO
    retirado = await lav.finalizado()
    await lav.jobs.charge_and_deliver(
        retirado.id, idempotency_key=_k(), occurred_at=T, payment_method_id=lav.efectivo
    )
    with pytest.raises(InvalidTransition):  # otra clave sobre un estado ya superado
        await lav.jobs.charge_and_deliver(
            retirado.id, idempotency_key=_k(), occurred_at=T, payment_method_id=lav.efectivo
        )


async def test_la_propina_de_cobrar_y_entregar_necesita_importe_y_medio(lav):
    job = await lav.finalizado()
    with pytest.raises(GuardFailedError):
        await lav.jobs.charge_and_deliver(
            job.id,
            idempotency_key=_k(),
            occurred_at=T,
            payment_method_id=lav.efectivo,
            tip_amount_cents=1_000,
        )


# ── El resumen del día cuadra al centavo (M3, M7, A4) ────────────────────────


async def _dia_armado(lav: Lavadero):
    """Cinco jobs terminados el mismo día; las cuentas están en el test."""
    a = await _cobrado(lav)  # efectivo, 2_000_000
    b = await _cobrado(lav, medio=lav.credito)  # crédito: comisión 100_000
    await lav.jobs.record_tip(a.id, lav.pago(100_000, medio=lav.credito))  # propina: 5_000
    d = await lav.finalizado()  # debe 2_000_000
    e = await lav.finalizado()
    await lav.jobs.record_payment(e.id, lav.pago(500_000))  # efectivo, parcial
    await lav.jobs.record_payment(
        e.id, lav.pago(100_000, medio=lav.credito), kind=PaymentKind.DEVOLUCION
    )  # sale por crédito: comisión informativa 5_000
    return a, b, d, e


async def test_el_resumen_del_dia_coincide_con_las_cuentas_hechas_a_mano(lav):
    await _dia_armado(lav)
    dia = await lav.caja.day(DIA)
    assert dia.invoiced_cents == 5 * PRECIO - PRECIO  # 4 jobs: el quinto no existe
    # cobrado = 2_000_000 + 2_000_000 + 500_000 − 100_000; sin la propina
    assert dia.collected_cents == 4_400_000
    assert dia.tips_cents == 100_000
    assert dia.cash_cents == 4_500_000  # entradas 4_600_000 − salidas 100_000, con propinas
    assert dia.commissions_cents == 105_000  # 100_000 del servicio + 5_000 de la propina
    assert dia.refund_commission_cents == 5_000  # informativa (D7-4): no entra al neto
    assert dia.net_cents == 4_395_000
    assert dia.pending_cents == 2_000_000 + 1_600_000 and dia.debtors == 2
    assert dia.pending_generated_cents == dia.pending_cents  # todos terminaron ese día
    por_medio = {m.label: m for m in dia.methods}
    efectivo, credito = por_medio["Efectivo"], por_medio["Crédito"]
    assert (efectivo.entries_cents, efectivo.exits_cents, efectivo.commission_cents) == (
        2_500_000,
        0,
        0,
    )
    assert (credito.entries_cents, credito.exits_cents, credito.commission_cents) == (
        2_100_000,
        100_000,
        105_000,
    )
    assert credito.net_after_commission_cents == 2_000_000 - 105_000
    assert (efectivo.refunds_cents, credito.refunds_cents) == (0, 100_000)


async def test_el_resumen_y_el_libro_salen_de_la_misma_base(lav):
    await _dia_armado(lav)
    dia = await lav.caja.day(DIA)
    libro = await lav.caja.movements(DIA, DIA, limit=200, offset=0)
    entradas = sum(
        r.movement.amount_cents for r in libro.rows if r.movement.direction == CashDirection.ENTRADA
    )
    salidas = sum(
        r.movement.amount_cents for r in libro.rows if r.movement.direction == CashDirection.SALIDA
    )
    assert entradas - salidas == dia.cash_cents  # M3
    # a, b, e (saldos) + la propina + la devolución de e; el job sin cobrar no mueve caja
    assert libro.total == len(libro.rows) == 5
    # El mismo orden que el CSV: del más nuevo al más viejo, sin paginar.
    csv = await lav.caja.movements_for_csv(DIA, DIA)
    assert [r.movement.id for r in csv.rows] == [r.movement.id for r in libro.rows]
    solo_propinas = await lav.caja.movements(
        DIA, DIA, kind=CashMovementKind.PROPINA, limit=50, offset=0
    )
    assert [r.movement.amount_cents for r in solo_propinas.rows] == [100_000]


async def test_un_dia_sin_movimientos_es_todo_cero(lav):
    dia = await lav.caja.day(DIA)
    assert (dia.invoiced_cents, dia.collected_cents, dia.tips_cents, dia.cash_cents) == (0, 0, 0, 0)
    assert (dia.commissions_cents, dia.net_cents, dia.pending_cents, dia.debtors) == (0, 0, 0, 0)
    assert dia.methods == [] and not dia.uses_closings


async def test_el_dia_se_corta_en_la_zona_del_negocio_no_en_utc(lav):
    """M8: Córdoba es UTC−3. 02:59 UTC del 22 es 23:59 del 21; 03:01 UTC del 22 es 00:01 del 22."""
    tarde_del_21 = datetime(2026, 9, 22, 2, 59, tzinfo=UTC)
    temprano_del_22 = datetime(2026, 9, 22, 3, 1, tzinfo=UTC)
    uno, dos = await lav.finalizado(), await lav.finalizado()
    await lav.jobs.record_payment(uno.id, lav.pago(PRECIO, cuando=tarde_del_21))
    await lav.jobs.record_payment(dos.id, lav.pago(PRECIO, cuando=temprano_del_22))
    assert (await lav.caja.day(date(2026, 9, 21))).collected_cents == PRECIO
    assert (await lav.caja.day(date(2026, 9, 22))).collected_cents == PRECIO


async def test_un_cobro_anulado_sale_de_todos_los_reportes(lav):
    job = await lav.finalizado()
    pago = await lav.jobs.record_payment(job.id, lav.pago(PRECIO, medio=lav.credito))
    await lav.jobs.void_payment(
        pago.id, idempotency_key=_k(), occurred_at=T, reason="Error de carga"
    )
    dia = await lav.caja.day(DIA)
    assert (dia.collected_cents, dia.cash_cents, dia.commissions_cents) == (0, 0, 0)
    assert dia.pending_cents == PRECIO and dia.debtors == 1  # el job no se reabre: es deuda
    assert (await lav.jobs.get(job.id)).status == JobStatus.COBRADO


async def test_un_dia_generado_cuadra_al_centavo_con_la_suma_manual(lav):
    """M3, M5, M7: 40 jobs al azar (semilla fija); la suma manual sale de lo que se cargó."""
    azar = random.Random(20261130)
    medios = {lav.efectivo: 0, lav.credito: COMISION_CREDITO_BPS}
    cobrado = propinas = comisiones = 0
    caja = {lav.efectivo: 0, lav.credito: 0}
    for _ in range(40):
        job = await lav.finalizado()
        medio = azar.choice(list(medios))
        monto = azar.choice([PRECIO, PRECIO, 500_000, 1_234_567])
        monto = min(monto, PRECIO)
        await lav.jobs.record_payment(job.id, lav.pago(monto, medio=medio))
        cobrado += monto
        caja[medio] += monto
        comisiones += apply_bps(monto, medios[medio])
        if azar.random() < 0.4:
            medio_p = azar.choice(list(medios))
            propina = azar.choice([10_001, 50_000, 123_457])
            await lav.jobs.record_tip(job.id, lav.pago(propina, medio=medio_p))
            propinas += propina
            caja[medio_p] += propina
            comisiones += apply_bps(propina, medios[medio_p])
    dia = await lav.caja.day(DIA)
    assert dia.collected_cents == cobrado
    assert dia.tips_cents == propinas
    assert dia.cash_cents == cobrado + propinas == sum(caja.values())
    assert dia.commissions_cents == comisiones  # M7: la suma de comisiones por pago, no recalculada
    assert {m.payment_method_id: m.entries_cents for m in dia.methods} == caja
    bolsa = await lav.caja.tips(DIA, DIA)
    assert bolsa.gross_cents == propinas
    assert bolsa.net_cents == propinas - sum(
        apply_bps(x.payment.amount_cents, medios[x.payment.payment_method_id]) for x in bolsa.lines
    )


# ── Bolsa de propinas, deuda (A7) ────────────────────────────────────────────


async def test_la_bolsa_de_propinas_va_por_medio_con_su_neto_y_la_patente_enmascarada(lav):
    a, b = await _cobrado(lav), await _cobrado(lav)
    await lav.jobs.record_tip(a.id, lav.pago(100_000, medio=lav.credito))
    await lav.jobs.record_tip(b.id, lav.pago(60_000))
    bolsa = await lav.caja.tips(DIA, DIA)
    assert (bolsa.gross_cents, bolsa.commission_cents, bolsa.net_cents) == (160_000, 5_000, 155_000)
    assert {m.label: (m.gross_cents, m.net_cents) for m in bolsa.by_method} == {
        "Efectivo": (60_000, 60_000),
        "Crédito": (100_000, 95_000),
    }
    assert [x.plate_masked for x in bolsa.lines] == ["•••3CD", "•••3CD"]  # nunca la patente entera
    assert not bolsa.truncated


def test_mask_plate_deja_los_ultimos_tres():
    assert mask_plate("AB 123 CD") == "•••3CD"
    assert mask_plate(None) is None and mask_plate("") is None


async def test_la_deuda_lista_los_jobs_terminados_con_saldo_y_suma_lo_que_deben(lav):
    sin_pagar = await lav.finalizado()
    parcial = await lav.finalizado()
    await lav.jobs.record_payment(parcial.id, lav.pago(300_000))
    await _cobrado(lav)  # saldado: no figura
    await lav.walk_in()  # sin terminar: no figura
    deudas = await lav.caja.debts(limit=50, offset=0)
    assert deudas.count == 2 and deudas.total_cents == PRECIO + (PRECIO - 300_000)
    assert {(x.row.job.id, x.row.balance_cents) for x in deudas.lines} == {
        (sin_pagar.id, PRECIO),
        (parcial.id, PRECIO - 300_000),
    }
    pagina = await lav.caja.debts(limit=1, offset=1)
    assert pagina.count == 2 and len(pagina.lines) == 1


async def test_los_rangos_de_fechas_se_validan(lav):
    with pytest.raises(GuardFailedError):
        await lav.caja.tips(DIA + timedelta(days=1), DIA)  # al revés
    with pytest.raises(GuardFailedError):
        await lav.caja.movements(DIA, DIA + timedelta(days=93), limit=10, offset=0)  # 94 días
    await lav.caja.movements(DIA, DIA + timedelta(days=92), limit=10, offset=0)  # 93: entra


# ── Apertura y cierre (D7-3, A8, M11) ────────────────────────────────────────


async def test_un_cierre_guarda_lo_esperado_al_cerrar_y_un_cobro_posterior_no_lo_reescribe(lav):
    await _cobrado(lav)  # efectivo: entra 2_000_000
    cierre = await lav.caja.close(
        business_date=DIA,
        payment_method_id=lav.efectivo,
        opening_cents=500_000,
        counted_cents=2_450_000,
        notes=None,
        idempotency_key=_k(),
    )
    assert cierre.expected_cents == 2_500_000  # apertura + entradas − salidas
    assert cierre.difference_cents == -50_000  # faltante: se muestra, no se corrige
    await _cobrado(lav)  # entra otro cobro después de cerrar
    dia = await lav.caja.day(DIA)
    (efectivo,) = [m for m in dia.methods if m.payment_method_id == lav.efectivo]
    assert efectivo.closing is not None and efectivo.closing.expected_cents == 2_500_000
    assert efectivo.entries_cents == 4_000_000  # el libro sigue vivo
    assert dia.uses_closings


async def test_el_cierre_incluye_las_propinas_y_las_salidas_del_medio(lav):
    job = await _cobrado(lav)
    await lav.jobs.record_tip(job.id, lav.pago(100_000))  # propina en efectivo
    e = await lav.finalizado()
    await lav.jobs.record_payment(e.id, lav.pago(300_000))
    await lav.jobs.record_payment(e.id, lav.pago(50_000), kind=PaymentKind.DEVOLUCION)
    cierre = await lav.caja.close(
        business_date=DIA,
        payment_method_id=lav.efectivo,
        opening_cents=0,
        counted_cents=2_350_000,
        notes="  turno mañana  ",
        idempotency_key=_k(),
    )
    assert cierre.expected_cents == 2_000_000 + 100_000 + 300_000 - 50_000
    assert cierre.difference_cents == 0 and cierre.notes == "turno mañana"


async def test_un_segundo_cierre_vivo_del_mismo_dia_y_medio_es_un_conflicto(lav):
    def cerrar(clave: str, medio: uuid.UUID):
        return lav.caja.close(
            business_date=DIA,
            payment_method_id=medio,
            opening_cents=0,
            counted_cents=0,
            notes=None,
            idempotency_key=clave,
        )

    primero = await cerrar(_k(), lav.efectivo)
    with pytest.raises(ClosingExistsError):
        await cerrar(_k(), lav.efectivo)
    await cerrar(_k(), lav.credito)  # otro medio, otro cierre
    await lav.caja.void_closing(primero.id, reason="Cargué mal la apertura")
    reemplazo = await cerrar(_k(), lav.efectivo)  # corregir = anular y cargar otro
    assert reemplazo.id != primero.id


async def test_un_cierre_es_idempotente_y_su_clave_no_sirve_para_otro_cierre(lav):
    clave = _k()

    def cerrar(medio: uuid.UUID):
        return lav.caja.close(
            business_date=DIA,
            payment_method_id=medio,
            opening_cents=0,
            counted_cents=0,
            notes=None,
            idempotency_key=clave,
        )

    uno = await cerrar(lav.efectivo)
    assert (await cerrar(lav.efectivo)).id == uno.id
    with pytest.raises(IdempotencyKeyReusedError):
        await cerrar(lav.credito)


async def test_un_cierre_rechaza_importes_negativos_y_medios_ajenos(lav):
    for apertura, contado in ((-1, 0), (0, -1)):
        with pytest.raises(GuardFailedError):
            await lav.caja.close(
                business_date=DIA,
                payment_method_id=lav.efectivo,
                opening_cents=apertura,
                counted_cents=contado,
                notes=None,
                idempotency_key=_k(),
            )
    with pytest.raises(NotFoundError):
        await lav.caja.close(
            business_date=DIA,
            payment_method_id=uuid.uuid4(),
            opening_cents=0,
            counted_cents=0,
            notes=None,
            idempotency_key=_k(),
        )
    with pytest.raises(NotFoundError):
        await lav.caja.void_closing(uuid.uuid4(), reason="No existe")


async def test_anular_un_cierre_dos_veces_no_cambia_nada(lav):
    cierre = await lav.caja.close(
        business_date=DIA,
        payment_method_id=lav.efectivo,
        opening_cents=0,
        counted_cents=0,
        notes=None,
        idempotency_key=_k(),
    )
    uno = await lav.caja.void_closing(cierre.id, reason="Primero")
    dos = await lav.caja.void_closing(cierre.id, reason="Segundo")
    assert uno.voided_at == dos.voided_at and "Segundo" not in (dos.notes or "")
    dia = await lav.caja.day(DIA)
    assert all(m.closing is None for m in dia.methods)


# ── Revisión de código del PR 7.1 (hallazgos de /code-review) ────────────────


def _cerrar(lav: Lavadero, clave: str, **cambios):
    datos = {
        "business_date": DIA,
        "payment_method_id": lav.efectivo,
        "opening_cents": 0,
        "counted_cents": 0,
        "notes": None,
        "idempotency_key": clave,
        **cambios,
    }
    return lav.caja.close(**datos)


async def test_un_reenvio_en_carrera_recibe_el_cierre_guardado_no_un_409_ni_un_500(
    lav, monkeypatch
):
    """Dos pedidos con la misma clave en vuelo: el segundo no ve al primero en su chequeo previo,
    choca con la base y tiene que recibir el cierre ganador (es un reenvío), no `CLOSING_EXISTS`."""
    from app.persistence.repositories.cash import CashRepository

    clave = _k()
    ganador = await _cerrar(lav, clave)
    real = CashRepository.closing_by_key
    llamadas = {"n": 0}

    async def ciega_la_primera_vez(self, tenant_id, key):
        llamadas["n"] += 1
        return None if llamadas["n"] == 1 else await real(self, tenant_id, key)

    monkeypatch.setattr(CashRepository, "closing_by_key", ciega_la_primera_vez)
    recibido = await _cerrar(lav, clave)
    assert recibido.id == ganador.id and llamadas["n"] == 2
    # Si lo que choca no es el mismo cierre, sigue siendo un conflicto.
    llamadas["n"] = 0
    with pytest.raises(ClosingExistsError):
        await _cerrar(lav, _k())


async def test_el_reenvio_con_otros_importes_o_ya_anulado_no_devuelve_el_cierre_viejo(lav):
    clave = _k()
    cierre = await _cerrar(lav, clave, counted_cents=100_000)
    with pytest.raises(IdempotencyKeyReusedError):  # otro contado
        await _cerrar(lav, clave, counted_cents=90_000)
    with pytest.raises(IdempotencyKeyReusedError):  # otra apertura
        await _cerrar(lav, clave, counted_cents=100_000, opening_cents=1)
    assert (await _cerrar(lav, clave, counted_cents=100_000)).id == cierre.id  # el mismo: ok
    await lav.caja.void_closing(cierre.id, reason="Cargué mal")
    with pytest.raises(IdempotencyKeyReusedError):  # anulado: la clave no revive ese cierre
        await _cerrar(lav, clave, counted_cents=100_000)


async def test_no_se_cierra_la_caja_de_un_medio_dado_de_baja(lav):
    await lav.catalogo.void_payment_method(lav.credito)
    with pytest.raises(NotFoundError):
        await _cerrar(lav, _k(), payment_method_id=lav.credito)
    await _cerrar(lav, _k())  # el medio vivo sigue andando


async def test_el_motivo_de_la_anulacion_no_pasa_el_largo_de_las_notas(lav):
    cierre = await _cerrar(lav, _k(), notes="n" * 500)
    anulado = await lav.caja.void_closing(cierre.id, reason="m" * 300)
    assert anulado.notes is not None and len(anulado.notes) <= 500
    assert anulado.notes.endswith("[anulado: " + "m" * 300 + "]")  # el motivo no se recorta
    corto = await _cerrar(lav, _k(), business_date=DIA + timedelta(days=1), notes="nota breve")
    anulado_corto = await lav.caja.void_closing(corto.id, reason="Error")
    assert anulado_corto.notes == "nota breve [anulado: Error]"


async def test_el_debe_se_separa_en_mostrador_y_mora(lav):
    """Hallazgo de la revisión: un `FINALIZADO` con saldo es un cliente que todavía no pasó por el
    mostrador; la mora es lo que ya salió debiendo (retirado, o cobrado con un cobro anulado)."""
    en_el_mostrador = await lav.finalizado()  # FINALIZADO, debe 2_000_000: todavía no es mora
    # Un cliente con un servicio ya pagado puede retirar con deuda (adenda C2 de la F3).
    previo = await lav.finalizado(await lav.walk_in(cliente=lav.cliente))
    await lav.jobs.record_payment(previo.id, lav.pago(PRECIO))
    retirado_debiendo = await lav.finalizado(await lav.walk_in(cliente=lav.cliente))
    await lav.jobs.pick_up(retirado_debiendo.id, idempotency_key=_k(), occurred_at=T)
    cobrado_y_anulado = await lav.finalizado()
    pago = await lav.jobs.record_payment(cobrado_y_anulado.id, lav.pago(PRECIO))
    await lav.jobs.void_payment(
        pago.id, idempotency_key=_k(), occurred_at=T, reason="Error de carga"
    )
    dia = await lav.caja.day(DIA)
    assert dia.pending_cents == 3 * PRECIO and dia.debtors == 3  # todo el "debe" (contrato F6)
    assert dia.arrears_cents == 2 * PRECIO and dia.arrears_debtors == 2  # la mora
    deudas = await lav.caja.debts(limit=50, offset=0)
    estados = {x.row.job.id: x.row.job.status for x in deudas.lines}
    assert estados == {
        en_el_mostrador.id: JobStatus.FINALIZADO,
        retirado_debiendo.id: JobStatus.RETIRADO,
        cobrado_y_anulado.id: JobStatus.COBRADO,
    }
