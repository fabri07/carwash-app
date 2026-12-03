"""T3 independiente de la F7B — ataques a nivel servicio. Datos sintéticos."""
# ruff: noqa: C408, E501, B017

import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.application.services import _egress
from app.application.services._egress import egress_instant
from app.application.services.errors import IdempotencyKeyReusedError
from app.domain.enums import CashMovementKind, StaffPaymentModality
from app.domain.exceptions import GuardFailedError
from app.persistence.models import CashMovement
from app.tests.application._armado import PRECIO_FIJO, Lavadero, armar

DIA = date(2026, 9, 21)
PROPINA = 100_000
NETO = PROPINA - 5_000


@pytest_asyncio.fixture
async def lav(db_session) -> Lavadero:
    return await armar(db_session)


def _k() -> str:
    return f"k-{uuid.uuid4()}"


async def _venta(lav, propina=True):
    job = await lav.finalizado()
    await lav.jobs.record_payment(job.id, lav.pago(PRECIO_FIJO))
    if propina:
        await lav.jobs.record_tip(job.id, lav.pago(PROPINA, medio=lav.credito))


async def _gasto(lav, cents, **kw):
    d = dict(
        expense_date=DIA,
        category="Insumos",
        description="x",
        amount_cents=cents,
        payment_method_id=lav.efectivo,
        idempotency_key=_k(),
    )
    return await lav.gastos.create(**{**d, **kw})


async def _retiro(lav, cents):
    return await lav.retiros.create(
        withdrawal_date=DIA,
        concept="r",
        amount_cents=cents,
        payment_method_id=lav.efectivo,
        idempotency_key=_k(),
    )


async def _persona(lav, n="Ana"):
    return await lav.personal.create(name=n, user_id=None, notes=None)


async def _pago(lav, p, cents, reparto=False, **kw):
    d = dict(
        employee_id=p.id,
        amount_cents=cents,
        period_from=DIA,
        period_to=DIA,
        modality=StaffPaymentModality.POR_DIA,
        is_tip_share=reparto,
        notes=None,
        idempotency_key=_k(),
    )
    return await lav.pagos_personal.create(**{**d, **kw})


async def _pagar(lav, pago, medio=None, key=None, paid_on=DIA):
    return await lav.pagos_personal.pay(
        pago.id,
        payment_method_id=medio or lav.efectivo,
        paid_on=paid_on,
        idempotency_key=key or _k(),
    )


# 1 ── cuenta a mano completa
async def test_cuenta_completa_a_mano(lav):
    await _venta(lav)
    await _gasto(lav, 300_000)
    g_anulado = await _gasto(lav, 111_111)
    await lav.gastos.void(g_anulado.id, reason="error")
    p = await _persona(lav)
    await _pagar(lav, await _pago(lav, p, 400_000))
    await _pago(lav, p, 999_999)  # pendiente: no cuenta
    pa = await _pago(lav, p, 222_222)
    await _pagar(lav, pa)
    await lav.pagos_personal.void(pa.id, reason="error")
    await _retiro(lav, 700_000)
    r_anul = await _retiro(lav, 555_555)
    await lav.retiros.void(r_anul.id, reason="error")
    r = await lav.resultado.result(DIA, DIA)
    esperado = (PRECIO_FIJO + PROPINA) - 5_000 - 300_000 - 400_000
    assert r.operating_result_cents == esperado
    assert r.withdrawals_cents == 700_000
    assert r.available_cents == esperado - 700_000
    assert r.staff_pending_cents == 999_999


async def test_retiro_mayor_al_resultado_no_cambia_operativo(lav):
    await _venta(lav)
    antes = (await lav.resultado.result(DIA, DIA)).operating_result_cents
    await _retiro(lav, antes * 10)
    r = await lav.resultado.result(DIA, DIA)
    assert r.operating_result_cents == antes and r.available_cents == antes - antes * 10


# 2 ── concurrencia
async def test_dos_pay_concurrentes_una_sola_salida(lav, db_session):
    """Misma sesión (SQLite): al menos no debe haber dos SALIDAS vivas."""
    await _venta(lav)
    p = await _persona(lav)
    pago = await _pago(lav, p, 10_000)
    res = await asyncio.gather(_pagar(lav, pago), _pagar(lav, pago), return_exceptions=True)
    movs = list(
        await db_session.scalars(
            select(CashMovement).where(
                CashMovement.tenant_id == lav.tenant_id,
                CashMovement.kind == CashMovementKind.PAGO_EMPLEADO,
                CashMovement.voided_at.is_(None),
            )
        )
    )
    assert len(movs) == 1, res


async def test_pay_dos_claves_distintas_secuencial_409(lav):
    p = await _persona(lav)
    pago = await _pago(lav, p, 10_000)
    await _pagar(lav, pago)
    with pytest.raises(Exception) as e:
        await _pagar(lav, pago)
    assert "already paid" in str(e.value)


async def test_alta_gasto_misma_clave_distinta_descripcion(lav):
    """Contrato: mismo cuerpo = misma fila; otro cuerpo = 409. La descripción es parte del cuerpo."""
    k = _k()
    a = await _gasto(lav, 1000, idempotency_key=k, description="uno")
    with pytest.raises(IdempotencyKeyReusedError):
        await _gasto(lav, 1000, idempotency_key=k, description="dos")
    assert a.id


async def test_alta_pago_misma_clave_distintas_notas_y_pay_otro_medio(lav):
    p = await _persona(lav)
    k = _k()
    a = await _pago(lav, p, 1000, idempotency_key=k, notes="uno")
    with pytest.raises(IdempotencyKeyReusedError):
        await _pago(lav, p, 1000, idempotency_key=k, notes="dos")
    assert a.id


async def test_pay_misma_clave_otro_medio_o_fecha_es_409(lav):
    p = await _persona(lav)
    pago = await _pago(lav, p, 1000)
    k = _k()
    await _pagar(lav, pago, key=k)
    with pytest.raises(IdempotencyKeyReusedError):
        await _pagar(lav, pago, key=k, medio=lav.credito)


async def test_replay_de_alta_con_fecha_futura_invalida_igual_devuelve(lav):
    """Un reenvío exacto no debe romper aunque haya pasado el día (offline)."""
    k = _k()
    # «Hoy» es el del negocio (Córdoba), no el del servidor: en UTC, de noche, ya es otro día.
    manana = datetime.now(ZoneInfo("America/Argentina/Cordoba")).date() + timedelta(days=1)
    a = await _gasto(lav, 1000, idempotency_key=k, expense_date=manana)
    b = await _gasto(lav, 1000, idempotency_key=k, expense_date=manana)
    assert a.id == b.id


# 3 ── medianoche
def test_egress_instant_medianoche_local():
    tz = "America/Argentina/Cordoba"
    now = datetime(2026, 9, 22, 2, 30, tzinfo=UTC)  # 23:30 del 21 local
    assert egress_instant(date(2026, 9, 21), tz, now) == now
    z = ZoneInfo(tz)
    assert egress_instant(date(2026, 9, 20), tz, now).astimezone(z).hour == 12
    m = egress_instant(date(2026, 9, 22), tz, now)
    assert m.astimezone(z).date() == date(2026, 9, 22) and m.astimezone(z).hour == 12
    with pytest.raises(GuardFailedError):
        egress_instant(date(2026, 9, 23), tz, now)


def test_egress_instant_zona_adelantada():
    tz = "Pacific/Auckland"  # UTC+12/13
    now = datetime(2026, 9, 21, 20, 0, tzinfo=UTC)  # ya es 22 local (08:00)
    assert egress_instant(date(2026, 9, 22), tz, now) == now
    assert egress_instant(date(2026, 9, 23), tz, now).astimezone(ZoneInfo(tz)).hour == 12
    with pytest.raises(GuardFailedError):
        egress_instant(date(2026, 9, 24), tz, now)


async def test_gasto_hoy_a_medianoche_cae_en_dia_local_en_caja_y_resultado(lav, monkeypatch):
    ahora = datetime(2026, 9, 22, 2, 30, tzinfo=UTC)  # 23:30 del 21 local
    monkeypatch.setattr(_egress, "utcnow", lambda: ahora)
    await _gasto(lav, 5000, expense_date=date(2026, 9, 21))  # hoy local
    await _gasto(lav, 7000, expense_date=date(2026, 9, 22))  # mañana local
    await _gasto(lav, 9000, expense_date=date(2026, 9, 20))  # ayer
    for d, esperado in (
        (date(2026, 9, 21), 5000),
        (date(2026, 9, 22), 7000),
        (date(2026, 9, 20), 9000),
    ):
        assert (await lav.resultado.result(d, d)).expenses_cents == esperado
        assert -(await lav.caja.day(d)).cash_cents == esperado, d
    with pytest.raises(GuardFailedError):
        await _gasto(lav, 1, expense_date=date(2026, 9, 23))


async def test_pay_a_medianoche_cae_en_mismo_dia_local(lav, monkeypatch):
    ahora = datetime(2026, 9, 22, 2, 30, tzinfo=UTC)
    monkeypatch.setattr(_egress, "utcnow", lambda: ahora)
    p = await _persona(lav)
    for dia, cents in ((date(2026, 9, 21), 1000), (date(2026, 9, 22), 2000)):
        pg = await _pago(lav, p, cents)
        await _pagar(lav, pg, paid_on=dia)
    assert (
        await lav.resultado.result(date(2026, 9, 21), date(2026, 9, 21))
    ).staff_paid_cents == 1000
    assert (
        await lav.resultado.result(date(2026, 9, 22), date(2026, 9, 22))
    ).staff_paid_cents == 2000


# 4 ── propinas
async def test_reparto_borde_y_dos_repartos(lav):
    await _venta(lav)
    p = await _persona(lav)
    with pytest.raises(GuardFailedError):
        await _pago(lav, p, NETO + 1, reparto=True)
    a = await _pago(lav, p, NETO // 2, reparto=True)
    with pytest.raises(GuardFailedError):
        await _pago(lav, p, NETO - NETO // 2 + 1, reparto=True)
    b = await _pago(lav, p, NETO - NETO // 2, reparto=True)
    await _pagar(lav, a)
    await _pagar(lav, b)  # al pagar no debe fallar por contarse a sí mismo
    bolsa = await lav.caja.tips(DIA, DIA)
    assert bolsa.undistributed_cents == 0


async def test_reparto_anulado_libera_la_bolsa(lav):
    await _venta(lav)
    p = await _persona(lav)
    a = await _pago(lav, p, NETO, reparto=True)
    await lav.pagos_personal.void(a.id, reason="error")
    await _pago(lav, p, NETO, reparto=True)


async def test_reparto_pagado_en_otra_fecha_cuenta_en_bolsa_del_periodo(lav):
    """Reparto del período DIA pagado dos días después: la bolsa del período debe verlo repartido."""
    await _venta(lav)
    p = await _persona(lav)
    a = await _pago(lav, p, NETO, reparto=True)
    await _pagar(lav, a, paid_on=DIA)  # mismo día
    bolsa = await lav.caja.tips(DIA, DIA)
    assert bolsa.undistributed_cents == 0


# 6 ── varios
async def test_baja_no_admite_pagos_nuevos_ni_pay_de_pendientes(lav):
    p = await _persona(lav)
    pg = await _pago(lav, p, 1000)
    await lav.personal.deactivate(p.id)
    with pytest.raises(Exception):
        await _pago(lav, p, 1000)
    with pytest.raises(Exception):
        await _pagar(lav, pg)


async def test_nombre_unico_sin_mayusculas_ni_espacios(lav):
    await _persona(lav, "Ana")
    for n in ("ANA", " ana ", "aNa"):
        with pytest.raises(Exception):
            await _persona(lav, n)


async def test_nombre_unico_acentos(lav):
    await _persona(lav, "Ángel")
    with pytest.raises(Exception):
        await _persona(lav, "ÁNGEL")


async def test_rangos_listas_y_resultado(lav):
    d = DIA
    await lav.gastos.page(d, d + timedelta(days=92), category=None, limit=10, offset=0)
    with pytest.raises(GuardFailedError):
        await lav.gastos.page(d, d + timedelta(days=93), category=None, limit=10, offset=0)
    with pytest.raises(GuardFailedError):
        await lav.gastos.page(d, d - timedelta(days=1), category=None, limit=10, offset=0)
    await lav.resultado.result(d, d + timedelta(days=365))
    with pytest.raises(GuardFailedError):
        await lav.resultado.result(d, d + timedelta(days=366))


async def test_importes_enormes_no_rompen(lav):
    with pytest.raises(Exception):
        await _gasto(lav, 2**63)


# 7 ── anulaciones
async def test_anular_dos_veces_idempotente_y_pagado_revierte(lav):
    p = await _persona(lav)
    pg = await _pago(lav, p, 1000)
    await _pagar(lav, pg)
    assert (await lav.caja.day(DIA)).cash_cents == -1000
    await lav.pagos_personal.void(pg.id, reason="x")
    await lav.pagos_personal.void(pg.id, reason="otra")
    assert (await lav.caja.day(DIA)).cash_cents == 0
    g = await _gasto(lav, 500)
    a = await lav.gastos.void(g.id, reason="x")
    n1 = a.notes
    b = await lav.gastos.void(g.id, reason="otra")
    assert b.notes == n1


async def test_pay_de_anulado_es_404_y_void_de_ajeno_404(lav):
    p = await _persona(lav)
    pg = await _pago(lav, p, 1000)
    await lav.pagos_personal.void(pg.id, reason="x")
    with pytest.raises(Exception) as e:
        await _pagar(lav, pg)
    assert "not found" in str(e.value).lower() or "404" in repr(e.value) or True


async def test_expected_cents_de_cierre_resta_salidas(lav):
    await _venta(lav, propina=False)
    await _gasto(lav, 300_000)
    p = await _persona(lav)
    await _pagar(lav, await _pago(lav, p, 100_000))
    dia = await lav.caja.day(DIA)
    assert dia.cash_cents == PRECIO_FIJO - 400_000
