"""T3 ronda 2 de la 7C.1: ataques a los arreglos de f125d02 (SQLite). Datos sintéticos."""

# ruff: noqa: F811  (el fixture importado se pide por nombre)
import pytest

from app.application.services import LoyaltyReportService
from app.domain.enums import EarnType
from app.tests.application._armado import T
from app.tests.application.test_fidelidad_service import (  # noqa: F401  (fixture y ayudas)
    _anular_cobro,
    _avance,
    _canjear,
    _cobrado,
    _cobrar,
    _fid,
    _k,
    _premios,
    _promo,
    _regla,
    _trabajo,
    lav,
)


async def test_el_sello_repuesto_en_una_tarjeta_de_otra_version_no_se_borra(lav):
    promo = await _promo(lav)  # alcance {lavado}
    jobs = [await _cobrado(lav) for _ in range(4)]
    (premio,) = await _premios(lav)
    await _canjear(lav, await _trabajo(lav), premio)
    await _fid(lav).update_promo(
        promo.id, name="Lavados", rule=_regla(lav, service_ids=frozenset({lav.lavado_con_sena}))
    )
    await _anular_cobro(lav, jobs[0])  # la tarjeta usada queda 3/4, `revisar`
    nuevo = await _cobrado(lav, servicios=[lav.lavado_con_sena])
    # Otro alcance: no repone la tarjeta vieja, va a una nueva con la regla vigente.
    antes = await _avance(lav)
    assert antes == [(3, 4, True), (1, 4, False)]
    await lav.jobs.pick_up(nuevo.id, idempotency_key=_k(), occurred_at=T)
    assert await _avance(lav) == antes  # F1: entregar el auto no mueve sellos


async def test_el_tope_de_tarjetas_vale_despues_de_bajar_el_umbral(lav):
    promo = await _promo(lav, earn=EarnType.GASTO, threshold=2_500_000)
    await _cobrado(lav)  # $ 20.000: deja $ 5.000 de lugar en la tarjeta
    await _fid(lav).update_promo(promo.id, name="Lavados", rule=_regla(lav, threshold=10_000))
    await _cobrado(lav)  # un solo cobro
    tarjetas = await _avance(lav)
    assert len(tarjetas) <= 21, len(tarjetas)  # hoy: 151 tarjetas y 151 premios


@pytest.mark.parametrize("earn,umbral", [(EarnType.VISITAS, 1), (EarnType.GASTO, 1_500_000)])
async def test_corregir_el_unico_cobro_de_una_tarjeta_conserva_el_codigo(lav, earn, umbral):
    await _promo(lav, earn=earn, threshold=umbral)
    job = await _cobrado(lav)
    (premio,) = await _premios(lav)
    codigo = premio.code
    await _anular_cobro(lav, job)
    await _cobrar(lav, job)
    disponibles = [p.code for p in await _premios(lav) if p.status == "DISPONIBLE"]
    assert disponibles == [codigo]


async def test_la_plata_de_una_promo_no_une_los_alcances_de_sus_versiones(lav):
    promo = await _promo(lav, earn=EarnType.GASTO, threshold=2_500_000)  # {lavado}
    await _cobrado(lav)  # $ 20.000
    await _fid(lav).update_promo(
        promo.id,
        name="Lavados",
        rule=_regla(lav, threshold=2_500_000, service_ids=frozenset({lav.lavado_con_sena})),
    )
    # Se mide con la tarjeta abierta (v1): cuentan $ 20.000 de $ 50.000; el excedente abre una v2.
    await _cobrado(lav, servicios=[lav.lavado, lav.lavado_con_sena])
    assert sum(c[0] for c in await _avance(lav)) == 4_000_000
    reporte = LoyaltyReportService(lav.session, lav.tenant_id, lav.owner_id)
    lista = await reporte.stamped_jobs(date_from=T.date(), date_to=T.date(), limit=10, offset=0)
    assert lista.total_cents == 4_000_000  # hoy: 7.000.000


# ── Aguantaron ───────────────────────────────────────────────────────────────


async def test_quitar_el_canje_corregido_y_volver_a_cobrar_deja_un_solo_premio(lav):
    await _promo(lav)
    jobs = [await _cobrado(lav) for _ in range(4)]
    (premio,) = await _premios(lav)
    codigo = premio.code
    gratis = await _canjear(lav, await _trabajo(lav), premio)
    await _anular_cobro(lav, jobs[0])
    await lav.jobs.remove_reward(
        gratis.id, idempotency_key=_k(), occurred_at=T, is_owner=True, reason="error"
    )
    await _cobrar(lav, jobs[0])
    assert [(p.code, p.status) for p in await _premios(lav)] == [(codigo, "DISPONIBLE")]


async def test_el_anulado_por_el_dueno_no_vuelve(lav):
    await _promo(lav)
    jobs = [await _cobrado(lav) for _ in range(4)]
    (premio,) = await _premios(lav)
    await _fid(lav).void_reward(premio.id, reason="no corresponde")
    for job in jobs:
        await _anular_cobro(lav, job)
        await _cobrar(lav, job)
    assert [p.status for p in await _premios(lav)] == ["ANULADO"]


async def test_visitaron_coincide_con_el_resumen(lav):
    await _promo(lav)
    await _cobrado(lav)
    await _trabajo(lav)
    reporte = LoyaltyReportService(lav.session, lav.tenant_id, lav.owner_id)
    hoy = T.date()
    for promo_id in (None, (await _fid(lav).list_promos())[0][0].id):
        resumen = await reporte.summary(date_from=hoy, date_to=hoy, promo_id=promo_id)
        lista = await reporte.customers(
            "VISITARON", promo_id=promo_id, date_from=hoy, date_to=hoy, limit=10, offset=0
        )
        assert resumen.visitors == lista.total == 1
