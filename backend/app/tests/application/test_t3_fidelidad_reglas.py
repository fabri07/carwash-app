"""T3 adversarial de la 7C.1: reglas y plata (SQLite). Datos sintéticos.

Regresiones de los hallazgos (ya corregidos) y casos que aguantaron.
"""

# ruff: noqa: F811  (el fixture importado se pide por nombre)
from datetime import UTC, date, datetime, timedelta

from app.domain.enums import EarnType, JobStatus, RewardStatus
from app.tests.application._armado import PRECIO_FIJO, T
from app.tests.application.test_fidelidad_service import (  # noqa: F401  (fixture y ayudas)
    _anular_cobro,
    _avance,
    _canjear,
    _cobrado,
    _cobrar,
    _fid,
    _ganar,
    _k,
    _premios,
    _promo,
    _regla,
    _trabajo,
    lav,
)


async def _disponibles(lav):
    return [p for p in await _premios(lav) if p.status == RewardStatus.DISPONIBLE]


# ── Regresiones ────────────────────────────────────────────────────────────────


async def test_corregir_cobros_con_el_premio_usado_no_fabrica_otro_premio(lav):
    await _promo(lav)
    jobs = [await _cobrado(lav) for _ in range(4)]
    (premio,) = await _premios(lav)
    await _canjear(lav, await _trabajo(lav), premio)
    for job in jobs:  # corrección de rutina: anular el cobro y volver a cargarlo
        await _anular_cobro(lav, job)
        await _cobrar(lav, job)
    assert await _disponibles(lav) == []  # hoy: un segundo premio DISPONIBLE


async def test_quitar_el_canje_de_una_tarjeta_incompleta_no_revive_el_premio(lav):
    await _promo(lav)
    jobs = [await _cobrado(lav) for _ in range(4)]
    (premio,) = await _premios(lav)
    gratis = await _canjear(lav, await _trabajo(lav), premio)
    await _anular_cobro(lav, jobs[0])  # tarjeta 3/4, marcada `revisar`
    await lav.jobs.remove_reward(
        gratis.id, idempotency_key=_k(), occurred_at=T, is_owner=True, reason="error"
    )
    assert await _avance(lav) != [] and (await _avance(lav))[0][:2] == (3, 4)
    assert premio.status == RewardStatus.ANULADO  # hoy: DISPONIBLE, canjeable de nuevo


async def test_una_tarjeta_vencida_no_ata_al_cliente_al_alcance_viejo(lav):
    promo = await _promo(lav, card_days=30)
    await _cobrado(lav)  # 1/4 con alcance {lavado}; vence a los 30 días
    await _fid(lav).update_promo(
        promo.id,
        name="Lavados",
        rule=_regla(lav, card_days=30, service_ids=frozenset({lav.lavado_con_sena})),
    )
    await _cobrado(lav, cuando=T + timedelta(days=60), servicios=[lav.lavado_con_sena])
    assert [c[0] for c in await _avance(lav)] == [1, 1]  # hoy: [1], la visita no suma


async def test_recalcular_no_borra_sellos_de_un_trabajo_que_no_cambio(lav):
    promo = await _promo(lav, card_days=30, service_ids=frozenset({lav.lavado}))
    await _cobrado(lav)
    await _fid(lav).update_promo(
        promo.id,
        name="Lavados",
        rule=_regla(lav, card_days=30, service_ids=frozenset({lav.lavado_con_sena})),
    )
    # Cuenta para la regla vieja (la que hoy se usa al cobrar) y cae en una tarjeta nueva (v2).
    await _cobrado(lav, cuando=T + timedelta(days=60))
    antes = await _avance(lav)
    await _fid(lav).recalculate(lav.cliente)
    assert await _avance(lav) == antes


async def test_un_trabajo_sin_sellos_netos_no_cuenta_en_la_plata_del_resumen(lav):
    promo = await _promo(lav, threshold=2)
    j1 = await _cobrado(lav)
    await _cobrado(lav)  # C1 completa (v1)
    await _fid(lav).update_promo(promo.id, name="Lavados", rule=_regla(lav, threshold=3))
    j3 = await _cobrado(lav)  # C2 (v2)
    await _anular_cobro(lav, j1)  # C1 toma el sello de j3
    await _anular_cobro(lav, j3)  # j3 ya no está pagado: se descuenta de C1 (otra versión)
    hoy = T.date()
    from app.application.services import LoyaltyReportService  # noqa: PLC0415

    reporte = LoyaltyReportService(lav.session, lav.tenant_id, lav.owner_id)
    lista = await reporte.stamped_jobs(date_from=hoy, date_to=hoy, limit=50, offset=0)
    assert j3.id not in {x.job_id for x in lista.lines}
    assert lista.total_cents == PRECIO_FIJO  # solo el segundo trabajo


# ── Casos que aguantaron ─────────────────────────────────────────────────────


async def test_cancelar_por_demora_libera_el_premio_una_sola_vez(lav):
    await _promo(lav)
    premio = await _ganar(lav)
    turno = await lav.turno(inicio=T + timedelta(days=1))
    job = await lav.recibido(turno, llegada=T + timedelta(days=1, hours=2))
    await _canjear(lav, job, premio)
    clave = _k()
    for _ in range(2):
        job = await lav.jobs.cancel_for_delay(
            job.id, idempotency_key=clave, occurred_at=T + timedelta(days=1, hours=2)
        )
    assert job.status == JobStatus.CANCELADO_DEMORA and job.reward_discount_cents == 0
    assert premio.status == RewardStatus.DISPONIBLE and premio.job_id is None
    assert await _avance(lav) == [(4, 4, True)]


async def test_por_plata_un_excedente_da_varios_premios_y_anularlo_los_retira(lav):
    await _promo(lav, earn=EarnType.GASTO, threshold=800_000)
    job = await _cobrado(lav)  # $ 20.000 con umbral $ 8.000
    assert [c[0] for c in await _avance(lav)] == [800_000, 800_000, 400_000]
    assert len(await _disponibles(lav)) == 2
    await _anular_cobro(lav, job)
    assert await _avance(lav) == [] and await _disponibles(lav) == []


async def test_el_dia_de_la_tarjeta_es_el_de_cordoba(lav):
    await _promo(lav, card_days=1)
    casi_medianoche = datetime(2026, 9, 22, 2, 30, tzinfo=UTC)  # 21/9 23:30 en Córdoba
    await _cobrado(lav, cuando=casi_medianoche)
    (tarjeta,) = (await _fid(lav).customer_loyalty(lav.cliente)).cards
    assert (tarjeta.opened_on, tarjeta.expires_on) == (date(2026, 9, 21), date(2026, 9, 22))
    # 22/9 23:59 Córdoba: todavía vale; 23/9 00:00: ya no.
    await _cobrado(lav, cuando=datetime(2026, 9, 23, 2, 59, tzinfo=UTC))
    await _cobrado(lav, cuando=datetime(2026, 9, 23, 3, 0, tzinfo=UTC))
    assert [c[0] for c in await _avance(lav)] == [2, 1]


async def test_un_fallo_a_mitad_de_la_emision_no_deja_sellos_a_medias(lav, monkeypatch):
    await _promo(lav, threshold=1)

    async def _explota(self):
        raise RuntimeError("boom")

    with monkeypatch.context() as m:
        m.setattr("app.application.services.loyalty_sync.LoyaltyLedger._new_code", _explota)
        job = await _cobrado(lav)
    assert job.status == JobStatus.COBRADO and await lav.jobs.balance(job.id) == 0
    assert await _avance(lav) == [] and await _premios(lav) == []
    await _fid(lav).recalculate(lav.cliente)
    assert await _avance(lav) == [(1, 1, True)] and len(await _premios(lav)) == 1
