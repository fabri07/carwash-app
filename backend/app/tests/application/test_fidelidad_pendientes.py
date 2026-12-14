"""Fidelidad: los menores y las decisiones que dejó T3 (SQLite). Datos sintéticos."""

# ruff: noqa: F811  (el fixture importado se pide por nombre)
from datetime import timedelta

from app.application.services import LoyaltyReportService
from app.domain.deposit import total_agreed
from app.domain.enums import EarnType, RewardStatus
from app.tests.application._armado import T
from app.tests.application.test_fidelidad_service import (  # noqa: F401  (fixture y ayudas)
    _anular_cobro,
    _avance,
    _cobrado,
    _cobrar,
    _fid,
    _premios,
    _promo,
    _regla,
    lav,
)


def _reporte(lav):
    return LoyaltyReportService(lav.session, lav.tenant_id, lav.owner_id)


async def test_un_umbral_minimo_por_plata_no_abre_tarjetas_sin_tope(lav):
    await _promo(lav, earn=EarnType.GASTO, threshold=1_000)  # $ 10: daría 2.000 tarjetas
    await _cobrado(lav)
    assert len(await _avance(lav)) == 20
    await _fid(lav).recalculate(lav.cliente)  # sincronizar de nuevo no agrega otras 20
    assert len(await _avance(lav)) == 20


async def test_el_premio_anulado_por_el_dueno_no_vuelve_a_salir(lav):
    await _promo(lav)
    jobs = [await _cobrado(lav) for _ in range(4)]
    (premio,) = await _premios(lav)
    await _fid(lav).void_reward(premio.id, reason="no corresponde")
    for job in jobs:
        await _anular_cobro(lav, job)
        await _cobrar(lav, job)
    assert [p.status for p in await _premios(lav)] == [RewardStatus.ANULADO]
    assert await _avance(lav) == [(4, 4, True)]


async def test_corregir_un_cobro_no_le_cambia_el_codigo_al_premio(lav):
    await _promo(lav)
    jobs = [await _cobrado(lav) for _ in range(4)]
    (premio,) = await _premios(lav)
    codigo = premio.code
    await _anular_cobro(lav, jobs[0])
    assert [p.status for p in await _premios(lav)] == [RewardStatus.ANULADO]
    await _cobrar(lav, jobs[0])
    assert [(p.code, p.status) for p in await _premios(lav)] == [(codigo, RewardStatus.DISPONIBLE)]


async def test_la_plata_del_resumen_une_los_alcances_de_dos_promos(lav):
    await _promo(lav, service_ids=frozenset({lav.lavado}))
    await _fid(lav).create_promo(
        name="Otra",
        earn_type=EarnType.VISITAS,
        rule=_regla(lav, service_ids=frozenset({lav.lavado_con_sena})),
        now=T - timedelta(days=1),
    )
    job = await _cobrado(lav, servicios=[lav.lavado, lav.lavado_con_sena])
    total = total_agreed(
        job.base_price_cents, job.surcharge_cents, job.discount_cents, job.reward_discount_cents
    )
    lista = await _reporte(lav).stamped_jobs(
        date_from=T.date(), date_to=T.date(), limit=50, offset=0
    )
    assert lista.total_cents == total


async def test_el_total_de_vuelven_tiene_su_lista(lav):
    await _promo(lav)
    await _cobrado(lav)
    hoy = T.date()
    resumen = await _reporte(lav).summary(date_from=hoy, date_to=hoy)
    lista = await _reporte(lav).customers(
        "VISITARON", date_from=hoy, date_to=hoy, limit=50, offset=0
    )
    assert resumen.visitors == lista.total == 1
    assert [x.customer_id for x in lista.lines] == [lav.cliente]
    ayer = hoy - timedelta(days=1)  # nadie vino: el total y la lista dan cero
    assert (await _reporte(lav).summary(date_from=ayer, date_to=ayer)).visitors == 0
    lista = await _reporte(lav).customers(
        "VISITARON", date_from=ayer, date_to=ayer, limit=50, offset=0
    )
    assert lista.total == 0
