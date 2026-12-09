"""Costos mínimos de la F7B — FASE-7B-CONTRATO §2, §3 y R1 a R8. Datos sintéticos.

Las cuentas están hechas a mano: el lavado vale $ 20.000 en efectivo y trae una propina de $ 1.000
pagada con crédito (5 % de comisión → $ 50), así que la bolsa neta es $ 950.
"""

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.application.services._egress import PaymentMethodNotForExpenseError
from app.application.services.errors import IdempotencyKeyReusedError, NotFoundError
from app.application.services.staff_service import (
    EmployeeNameTakenError,
    StaffPaymentAlreadyPaidError,
    TipPoolExceededError,
)
from app.domain.enums import (
    CashDirection,
    CashMovementKind,
    StaffPaymentModality,
    StaffPaymentStatus,
)
from app.domain.exceptions import GuardFailedError
from app.domain.void import VoidReason
from app.persistence.models import CashMovement
from app.tests.application._armado import PRECIO_FIJO, Lavadero, T, armar

DIA = date(2026, 9, 21)  # T = 10:00 UTC = 07:00 en Córdoba: el mismo día local
PROPINA = 100_000
COMISION_PROPINA = 5_000
NETO_PROPINAS = PROPINA - COMISION_PROPINA


@pytest_asyncio.fixture
async def lav(db_session) -> Lavadero:
    return await armar(db_session)


def _k() -> str:
    return f"k-{uuid.uuid4()}"


async def _venta_con_propina(lav: Lavadero) -> None:
    job = await lav.finalizado()
    await lav.jobs.record_payment(job.id, lav.pago(PRECIO_FIJO))
    await lav.jobs.record_tip(job.id, lav.pago(PROPINA, medio=lav.credito))


async def _gasto(lav: Lavadero, cents: int = 300_000, *, key: str | None = None, **kw):
    datos = {
        "expense_date": DIA,
        "category": "Insumos",
        "description": "Shampoo",
        "amount_cents": cents,
        "payment_method_id": lav.efectivo,
        "idempotency_key": key or _k(),
    }
    return await lav.gastos.create(**{**datos, **kw})


async def _retiro(lav: Lavadero, cents: int = 500_000, *, key: str | None = None):
    return await lav.retiros.create(
        withdrawal_date=DIA,
        concept="Retiro del dueño",
        amount_cents=cents,
        payment_method_id=lav.efectivo,
        idempotency_key=key or _k(),
    )


async def _persona(lav: Lavadero, name: str = "Ana"):
    return await lav.personal.create(name=name, user_id=None, notes=None)


async def _pago(lav: Lavadero, persona, cents: int = 400_000, *, reparto: bool = False, **kw):
    datos = {
        "employee_id": persona.id,
        "amount_cents": cents,
        "period_from": DIA,
        "period_to": DIA,
        "modality": StaffPaymentModality.POR_DIA,
        "is_tip_share": reparto,
        "notes": None,
        "idempotency_key": _k(),
    }
    return await lav.pagos_personal.create(**{**datos, **kw})


async def _pagar(lav: Lavadero, pago, *, medio: uuid.UUID | None = None, key: str | None = None):
    return await lav.pagos_personal.pay(
        pago.id, payment_method_id=medio or lav.efectivo, paid_on=DIA, idempotency_key=key or _k()
    )


async def _movimientos(lav: Lavadero, kind: CashMovementKind) -> list[CashMovement]:
    filas = await lav.session.scalars(
        select(CashMovement).where(
            CashMovement.tenant_id == lav.tenant_id, CashMovement.kind == kind
        )
    )
    return list(filas)


# ── Gastos y retiros: una SALIDA en el libro (D7B-1) ─────────────────────────


async def test_un_gasto_saca_plata_del_medio_y_queda_en_el_libro(lav):
    gasto = await _gasto(lav, 300_000)
    (mov,) = await _movimientos(lav, CashMovementKind.GASTO)
    assert (mov.direction, mov.amount_cents, mov.expense_id) == (
        CashDirection.SALIDA,
        300_000,
        gasto.id,
    )
    dia = await lav.caja.day(DIA)
    assert dia.cash_cents == -300_000


async def test_reenviar_la_misma_clave_devuelve_el_mismo_gasto_sin_duplicar(lav):
    key = _k()
    uno = await _gasto(lav, key=key)
    otra_vez = await _gasto(lav, key=key)
    assert otra_vez.id == uno.id
    assert len(await _movimientos(lav, CashMovementKind.GASTO)) == 1


async def test_la_misma_clave_con_otro_importe_es_conflicto(lav):
    key = _k()
    await _gasto(lav, 300_000, key=key)
    with pytest.raises(IdempotencyKeyReusedError):
        await _gasto(lav, 400_000, key=key)


async def test_un_medio_que_no_admite_egresos_se_rechaza(lav):
    with pytest.raises(PaymentMethodNotForExpenseError):
        await _gasto(lav, payment_method_id=lav.credito)


@pytest.mark.parametrize("cents", [0, -5])
async def test_un_importe_cero_o_negativo_se_rechaza(lav, cents):
    with pytest.raises(GuardFailedError):
        await _gasto(lav, cents)


async def test_una_fecha_mas_de_un_dia_en_el_futuro_se_rechaza(lav):
    manana_lejano = datetime.now(UTC).date() + timedelta(days=3)
    with pytest.raises(GuardFailedError):
        await _gasto(lav, expense_date=manana_lejano)


async def test_anular_un_gasto_anula_su_movimiento_y_deja_el_motivo(lav):
    gasto = await _gasto(lav, 300_000)
    anulado = await lav.gastos.void(gasto.id, reason="Cargado dos veces")
    assert anulado.voided_at is not None
    assert anulado.void_reason == VoidReason.ERROR_DE_CARGA
    assert "[anulado: Cargado dos veces]" in (anulado.notes or "")
    (mov,) = await _movimientos(lav, CashMovementKind.GASTO)
    assert mov.voided_at is not None
    assert (await lav.caja.day(DIA)).cash_cents == 0
    # Anular dos veces no rompe ni duplica el motivo.
    otra = await lav.gastos.void(gasto.id, reason="Otra vez")
    assert (otra.notes or "").count("[anulado:") == 1


async def test_anular_sin_motivo_se_rechaza(lav):
    gasto = await _gasto(lav)
    with pytest.raises(GuardFailedError):
        await lav.gastos.void(gasto.id, reason="   ")


async def test_las_categorias_se_ordenan_por_uso(lav):
    await _gasto(lav, category="Insumos")
    await _gasto(lav, category="Insumos")
    await _gasto(lav, category="Luz")
    filas, total = await lav.gastos.categories(limit=10, offset=0)
    assert total == 2
    assert filas[0] == ("Insumos", 2)


# ── Resultado operativo (§3, R1, R3, R4) ─────────────────────────────────────


async def test_el_resultado_cuadra_con_la_cuenta_a_mano(lav):
    await _venta_con_propina(lav)
    await _gasto(lav, 300_000)
    await _retiro(lav, 500_000)
    persona = await _persona(lav)
    await _pagar(lav, await _pago(lav, persona, 400_000))
    r = await lav.resultado.result(DIA, DIA)
    assert r.collected_cents == PRECIO_FIJO  # 20.000
    assert r.tips_cents == PROPINA
    assert r.income_cents == PRECIO_FIJO + PROPINA  # 21.000
    assert r.commissions_cents == COMISION_PROPINA
    assert r.expenses_cents == 300_000
    assert r.staff_paid_cents == 400_000
    # 21.000 − 50 − 3.000 − 4.000 = 13.950
    assert r.operating_result_cents == 1_395_000
    assert r.withdrawals_cents == 500_000
    assert r.available_cents == 895_000


async def test_un_retiro_no_cambia_el_resultado_solo_el_disponible(lav):
    """R1."""
    await _venta_con_propina(lav)
    antes = await lav.resultado.result(DIA, DIA)
    await _retiro(lav, 700_000)
    despues = await lav.resultado.result(DIA, DIA)
    assert despues.operating_result_cents == antes.operating_result_cents
    assert despues.available_cents == antes.available_cents - 700_000


async def test_un_retiro_mayor_al_resultado_deja_el_disponible_negativo(lav):
    await _retiro(lav, 900_000)
    r = await lav.resultado.result(DIA, DIA)
    assert r.operating_result_cents == 0
    assert r.available_cents == -900_000


async def test_un_pago_pendiente_no_mueve_caja_ni_resultado(lav):
    persona = await _persona(lav)
    pago = await _pago(lav, persona, 400_000)
    assert pago.status == StaffPaymentStatus.PENDIENTE
    r = await lav.resultado.result(DIA, DIA)
    assert r.staff_paid_cents == 0
    assert r.staff_pending_cents == 400_000  # informativo
    assert (await lav.caja.day(DIA)).cash_cents == 0


async def test_las_anulaciones_salen_del_resultado(lav):
    gasto = await _gasto(lav, 300_000)
    await lav.gastos.void(gasto.id, reason="Error")
    assert (await lav.resultado.result(DIA, DIA)).expenses_cents == 0


async def test_el_resultado_tiene_su_propio_tope_de_366_dias(lav):
    await lav.resultado.result(DIA, DIA + timedelta(days=365))  # 366 días: entra
    with pytest.raises(GuardFailedError):
        await lav.resultado.result(DIA, DIA + timedelta(days=366))
    with pytest.raises(GuardFailedError):
        await lav.resultado.result(DIA, DIA - timedelta(days=1))


async def test_la_caja_por_medio_ya_resta_los_egresos(lav):
    await _venta_con_propina(lav)
    await _gasto(lav, 300_000)
    dia = await lav.caja.day(DIA)
    efectivo = next(m for m in dia.methods if m.payment_method_id == lav.efectivo)
    assert efectivo.exits_cents == 300_000


# ── Personal y pagos (D7B-5/6/7) ─────────────────────────────────────────────


async def test_el_nombre_no_se_repite_entre_personas_vivas_sin_importar_mayusculas(lav):
    await _persona(lav, "Ana")
    with pytest.raises(EmployeeNameTakenError):
        await _persona(lav, "  ANA ")


async def test_dar_de_baja_libera_el_nombre_y_no_toca_los_pagos(lav):
    ana = await _persona(lav, "Ana")
    pago = await _pago(lav, ana)
    baja = await lav.personal.deactivate(ana.id)
    assert baja.voided_at is not None
    assert baja.void_reason == VoidReason.DESACTIVADO
    assert (await _persona(lav, "Ana")).id != ana.id  # el nombre quedó libre
    page = await lav.pagos_personal.page(employee_id=ana.id, status=None, limit=10, offset=0)
    assert [r.payment.id for r in page.rows] == [pago.id]


async def test_a_una_persona_dada_de_baja_no_se_le_cargan_pagos_nuevos(lav):
    ana = await _persona(lav)
    await lav.personal.deactivate(ana.id)
    with pytest.raises(NotFoundError):
        await _pago(lav, ana)


async def test_el_personal_inactivo_solo_se_ve_si_se_pide(lav):
    ana = await _persona(lav, "Ana")
    await _persona(lav, "Beto")
    await lav.personal.deactivate(ana.id)
    vivos, total = await lav.personal.page(include_inactive=False, limit=10, offset=0)
    assert [e.name for e in vivos] == ["Beto"] and total == 1
    todos, total = await lav.personal.page(include_inactive=True, limit=10, offset=0)
    assert total == 2


async def test_pagar_un_pendiente_saca_plata_una_sola_vez(lav):
    persona = await _persona(lav)
    pago = await _pago(lav, persona, 400_000)
    pagado = await _pagar(lav, pago)
    assert pagado.status == StaffPaymentStatus.PAGADO
    assert pagado.paid_at is not None and pagado.payment_method_id == lav.efectivo
    (mov,) = await _movimientos(lav, CashMovementKind.PAGO_EMPLEADO)
    assert (mov.direction, mov.amount_cents, mov.staff_payment_id) == (
        CashDirection.SALIDA,
        400_000,
        pago.id,
    )
    with pytest.raises(StaffPaymentAlreadyPaidError):  # otra clave: ya salió
        await _pagar(lav, pago)
    assert len(await _movimientos(lav, CashMovementKind.PAGO_EMPLEADO)) == 1


async def test_reenviar_el_pagar_con_la_misma_clave_no_duplica(lav):
    persona = await _persona(lav)
    pago = await _pago(lav, persona)
    key = _k()
    await _pagar(lav, pago, key=key)
    await _pagar(lav, pago, key=key)
    assert len(await _movimientos(lav, CashMovementKind.PAGO_EMPLEADO)) == 1


async def test_pagar_con_un_medio_que_no_admite_egresos_se_rechaza_y_sigue_pendiente(lav):
    persona = await _persona(lav)
    pago = await _pago(lav, persona)
    with pytest.raises(PaymentMethodNotForExpenseError):
        await _pagar(lav, pago, medio=lav.credito)
    page = await lav.pagos_personal.page(
        employee_id=persona.id, status=StaffPaymentStatus.PENDIENTE, limit=10, offset=0
    )
    assert [r.payment.id for r in page.rows] == [pago.id]


async def test_anular_un_pago_pagado_anula_su_movimiento(lav):
    persona = await _persona(lav)
    pago = await _pago(lav, persona)
    await _pagar(lav, pago)
    anulado = await lav.pagos_personal.void(pago.id, reason="Era otra persona")
    assert anulado.voided_at is not None
    (mov,) = await _movimientos(lav, CashMovementKind.PAGO_EMPLEADO)
    assert mov.voided_at is not None
    assert (await lav.resultado.result(DIA, DIA)).staff_paid_cents == 0


async def test_un_pago_con_periodo_invertido_se_rechaza(lav):
    persona = await _persona(lav)
    with pytest.raises(GuardFailedError):
        await _pago(lav, persona, period_from=DIA, period_to=DIA - timedelta(days=1))


# ── Reparto de propinas (R8) ──────────────────────────────────────────────────


async def test_el_reparto_no_puede_pasar_de_la_bolsa_neta(lav):
    await _venta_con_propina(lav)
    persona = await _persona(lav)
    await _pago(lav, persona, NETO_PROPINAS, reparto=True)  # justo el neto: entra
    with pytest.raises(GuardFailedError):
        await _pago(lav, persona, 1, reparto=True)  # ya no queda nada para repartir


async def test_el_rechazo_del_reparto_dice_cuanto_queda(lav):
    await _venta_con_propina(lav)
    persona = await _persona(lav)
    await _pago(lav, persona, 60_000, reparto=True)
    with pytest.raises(TipPoolExceededError) as exc:
        await _pago(lav, persona, NETO_PROPINAS, reparto=True)
    assert exc.value.available_cents == NETO_PROPINAS - 60_000


async def test_los_egresos_no_cuentan_como_devoluciones(lav):
    await _gasto(lav, 300_000)
    await _retiro(lav, 500_000)
    (efectivo,) = (await lav.caja.day(DIA)).methods
    assert (efectivo.exits_cents, efectivo.refunds_cents) == (800_000, 0)


async def test_un_reparto_sin_propinas_en_el_periodo_se_rechaza(lav):
    persona = await _persona(lav)
    with pytest.raises(GuardFailedError):
        await _pago(lav, persona, 1_000, reparto=True)


async def test_la_bolsa_informa_lo_repartido_y_lo_que_queda(lav):
    await _venta_con_propina(lav)
    persona = await _persona(lav)
    pago = await _pago(lav, persona, 60_000, reparto=True)
    # Pendiente ya está comprometido: misma definición que el tope de reparto (R8).
    assert (await lav.caja.tips(DIA, DIA)).distributed_cents == 60_000
    await _pagar(lav, pago)
    bolsa = await lav.caja.tips(DIA, DIA)
    assert bolsa.distributed_cents == 60_000
    assert bolsa.undistributed_cents == NETO_PROPINAS - 60_000


async def test_la_bolsa_ve_un_reparto_pagado_despues_del_periodo(lav):
    await _venta_con_propina(lav)
    persona = await _persona(lav)
    pago = await _pago(lav, persona, 60_000, reparto=True)
    await lav.pagos_personal.pay(
        pago.id,
        payment_method_id=lav.efectivo,
        paid_on=DIA + timedelta(days=1),
        idempotency_key=_k(),
    )
    bolsa = await lav.caja.tips(DIA, DIA)
    assert bolsa.distributed_cents == 60_000
    assert bolsa.undistributed_cents == NETO_PROPINAS - 60_000


async def test_el_reparto_pagado_cuenta_como_pago_al_personal_en_el_resultado(lav):
    await _venta_con_propina(lav)
    persona = await _persona(lav)
    await _pagar(lav, await _pago(lav, persona, 60_000, reparto=True))
    r = await lav.resultado.result(DIA, DIA)
    assert r.staff_paid_cents == 60_000
    assert r.operating_result_cents == (PRECIO_FIJO + PROPINA) - COMISION_PROPINA - 60_000


# ── Medianoche en la zona del negocio (R3) ───────────────────────────────────


async def test_un_gasto_del_dia_cae_en_ese_dia_local_en_caja_y_en_resultado(lav):
    """El movimiento de una fecha pasada va a las 12:00 locales: caja (por instante) y resultado
    (por fecha) lo cuentan el mismo día, también en el borde del rango."""
    await _gasto(lav, 300_000, expense_date=DIA)
    antes, despues = DIA - timedelta(days=1), DIA + timedelta(days=1)
    assert (await lav.caja.day(DIA)).cash_cents == -300_000
    assert (await lav.caja.day(antes)).cash_cents == 0
    assert (await lav.caja.day(despues)).cash_cents == 0
    assert (await lav.resultado.result(DIA, DIA)).expenses_cents == 300_000
    assert (await lav.resultado.result(antes, antes)).expenses_cents == 0
    assert (await lav.resultado.result(despues, despues)).expenses_cents == 0
    assert T.date() == DIA


async def test_renombrar_con_nombre_nulo_se_rechaza(lav):
    persona = await _persona(lav)
    with pytest.raises(GuardFailedError):
        await lav.personal.update(persona.id, {"name": None})
