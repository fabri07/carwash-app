"""FASE-7C-CONTRATO §1.5 (A6) — sorteos, en la suite rápida (SQLite). Datos sintéticos.

`T` es el lunes 21/9/2026 10:00 UTC; los sorteos de estos tests van del 1 al 30 de ese mes.
"""

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import event, select

from app.application.services import LoyaltyService
from app.application.services.errors import NotFoundError
from app.application.services.raffle_service import RaffleService
from app.application.services.service_catalog_service import ServiceCatalogService
from app.domain.enums import RewardKind, RewardOrigin, RewardStatus
from app.domain.exceptions import GuardFailedError
from app.persistence.models import Payment, RaffleEntry, Reward
from app.tests.application._armado import Lavadero, T, armar

DESDE, HASTA = date(2026, 9, 1), date(2026, 9, 30)
DESPUES = datetime(2026, 10, 1, 15, tzinfo=UTC)


@pytest_asyncio.fixture
async def lav(db_session) -> Lavadero:
    return await armar(db_session)


def _k() -> str:
    return f"k-{uuid.uuid4()}"


def _srv(lav: Lavadero) -> RaffleService:
    return RaffleService(lav.session, lav.tenant_id, lav.owner_id)


async def _sorteo(lav: Lavadero, **pisar):
    datos = {
        "name": "Sorteo de septiembre",
        "date_from": DESDE,
        "date_to": HASTA,
        "min_visits": 1,
        "kind": RewardKind.TEXTO,
        "text": "Una aspiradora",
        **pisar,
    }
    return await _srv(lav).create(**datos)


async def _trabajo(lav: Lavadero, *, cuando=T, cliente=..., cobrar=True):
    job = await lav.walk_in(llegada=cuando, cliente=lav.cliente if cliente is ... else cliente)
    job = await lav.finalizado(job)
    if cobrar:
        await lav.jobs.record_payment(job.id, lav.pago(await lav.jobs.balance(job.id)))
    return job


async def _quienes(lav: Lavadero, sorteo_id) -> list[tuple[uuid.UUID, int]]:
    return [(p.customer_id, p.visits) for p in await _srv(lav).participants(sorteo_id)]


async def test_participa_quien_junta_las_visitas_pagas_del_periodo(lav):
    sorteo = await _sorteo(lav, min_visits=2)
    await _trabajo(lav)
    assert await _quienes(lav, sorteo.id) == []
    await _trabajo(lav, cuando=T + timedelta(days=1))
    assert await _quienes(lav, sorteo.id) == [(lav.cliente, 2)]


@pytest.mark.parametrize(
    "extra",
    [
        {"cobrar": False},
        {"cliente": None},
        {"cuando": datetime(2026, 8, 31, 12, tzinfo=UTC)},
        # 23:30 UTC del 30/9 es todavía el 30 en Argentina; 03:30 UTC del 1/10 ya no.
        {"cuando": datetime(2026, 10, 1, 3, 30, tzinfo=UTC)},
    ],
    ids=["sin cobrar", "sin cliente", "antes", "después"],
)
async def test_no_es_visita(lav, extra):
    sorteo = await _sorteo(lav)
    await _trabajo(lav, **extra)
    assert await _quienes(lav, sorteo.id) == []


async def test_el_ultimo_dia_cuenta_en_hora_del_negocio(lav):
    sorteo = await _sorteo(lav)
    await _trabajo(lav, cuando=datetime(2026, 10, 1, 2, 30, tzinfo=UTC))
    assert await _quienes(lav, sorteo.id) == [(lav.cliente, 1)]


async def test_un_lavado_gratis_no_es_una_visita_paga(lav):
    fid = LoyaltyService(lav.session, lav.tenant_id, lav.owner_id)
    vale = await fid.grant_reward(
        customer_id=lav.cliente, kind=RewardKind.PORCENTAJE, value=10_000, reason="x"
    )
    sorteo = await _sorteo(lav)
    job = await _trabajo(lav, cobrar=False)
    await lav.jobs.apply_reward(job.id, reward_id=vale.id, idempotency_key=_k(), occurred_at=T)
    assert await _quienes(lav, sorteo.id) == []


async def test_sortear_emite_el_premio_al_ganador_y_no_se_repite(lav):
    sorteo = await _sorteo(lav, reward_days=30)
    await _trabajo(lav)
    sorteado = await _srv(lav).draw(sorteo.id, now=DESPUES)
    premio = await lav.session.get(Reward, sorteado.reward_id)
    assert sorteado.winner_customer_id == lav.cliente and sorteado.drawn_at is not None
    assert premio is not None and premio.origin == RewardOrigin.SORTEO
    assert premio.status == RewardStatus.DISPONIBLE and not premio.transferable
    assert premio.reward_text == "Una aspiradora"
    assert premio.expires_on == date(2026, 10, 31)
    with pytest.raises(GuardFailedError, match="already drawn"):
        await _srv(lav).draw(sorteo.id, now=DESPUES)
    filas = (await lav.session.scalars(select(RaffleEntry))).all()
    assert [(f.customer_id, f.visits) for f in filas] == [(lav.cliente, 1)]


async def test_despues_de_sortear_la_lista_queda_congelada(lav):
    sorteo = await _sorteo(lav)
    job = await _trabajo(lav)
    await _srv(lav).draw(sorteo.id, now=DESPUES)
    pago = (await lav.session.scalars(select(Payment).where(Payment.job_id == job.id))).one()
    await lav.jobs.void_payment(pago.id, reason="error", idempotency_key=_k(), occurred_at=T)
    assert await _quienes(lav, sorteo.id) == [(lav.cliente, 1)]


async def test_no_se_sortea_hasta_que_termina_el_ultimo_dia(lav):
    sorteo = await _sorteo(lav)
    await _trabajo(lav)
    with pytest.raises(GuardFailedError, match="not finished"):
        await _srv(lav).draw(sorteo.id, now=datetime(2026, 10, 1, 2, tzinfo=UTC))


async def test_sin_participantes_no_se_sortea(lav):
    sorteo = await _sorteo(lav)
    with pytest.raises(GuardFailedError, match="no participants"):
        await _srv(lav).draw(sorteo.id, now=DESPUES)
    assert sorteo.drawn_at is None


async def test_eliminar_solo_antes_de_sortear(lav):
    otro = await _sorteo(lav)
    await _srv(lav).delete(otro.id)
    assert [s.raffle.id for s in await _srv(lav).list_raffles()] == []
    with pytest.raises(NotFoundError):
        await _srv(lav).draw(otro.id, now=DESPUES)
    sorteo = await _sorteo(lav)
    await _trabajo(lav)
    await _srv(lav).draw(sorteo.id, now=DESPUES)
    with pytest.raises(GuardFailedError, match="already drawn"):
        await _srv(lav).delete(sorteo.id)


@pytest.mark.parametrize(
    "pisar",
    [
        {"name": "  "},
        {"name": "x" * 61},
        {"min_visits": 0},
        {"reward_days": 0},
        {"date_to": DESDE - timedelta(days=1)},
        {"date_to": DESDE + timedelta(days=366)},
        {"date_from": date(1026, 9, 1), "date_to": date(1026, 9, 30)},
        {"date_from": date(2201, 1, 1), "date_to": date(2201, 1, 31)},
        {"text": " "},
    ],
)
async def test_un_sorteo_mal_armado_no_se_crea(lav, pisar):
    with pytest.raises(GuardFailedError):
        await _sorteo(lav, **pisar)


async def test_con_el_servicio_de_regalo_anulado_no_se_sortea(lav):
    sorteo = await _sorteo(
        lav, kind=RewardKind.SERVICIO_GRATIS, service_id=lav.lavado_con_sena, text=None
    )
    await _trabajo(lav)
    await ServiceCatalogService(lav.session, lav.tenant_id, lav.owner_id).void_service(
        lav.lavado_con_sena
    )
    with pytest.raises(GuardFailedError, match="service of the prize"):
        await _srv(lav).draw(sorteo.id, now=DESPUES)


async def test_eliminar_dos_veces_no_es_un_error(lav):
    """Con la respuesta perdida, el reintento no dice «No se encontró»."""
    sorteo = await _sorteo(lav)
    await _srv(lav).delete(sorteo.id)
    await _srv(lav).delete(sorteo.id)
    with pytest.raises(NotFoundError):
        await _srv(lav).delete(uuid.uuid4())


async def test_los_participantes_no_se_leen_trabajo_por_trabajo(lav):
    sorteo = await _sorteo(lav)
    await _trabajo(lav)

    async def consultas() -> int:
        hechas: list[str] = []
        motor = lav.session.get_bind()

        def anotar(_conn, _cursor, sql, *_):
            hechas.append(sql)

        event.listen(motor, "before_cursor_execute", anotar)
        try:
            await _srv(lav).participants(sorteo.id)
        finally:
            event.remove(motor, "before_cursor_execute", anotar)
        return len(hechas)

    con_uno = await consultas()
    for dia in range(1, 5):
        await _trabajo(lav, cuando=T + timedelta(days=dia))
    assert await _quienes(lav, sorteo.id) == [(lav.cliente, 5)]
    assert await consultas() == con_uno


async def _retirado_sin_pagar(lav: Lavadero, *, cuando):
    job = await _trabajo(lav, cuando=cuando, cobrar=False)
    await lav.jobs.pick_up(job.id, idempotency_key=_k(), occurred_at=T)
    return job


@pytest.mark.parametrize("cuando", [T, T - timedelta(days=90)], ids=["en_periodo", "vieja"])
async def test_quien_retiro_sin_pagar_no_participa_hasta_saldar(lav, cuando):
    sorteo = await _sorteo(lav)
    await _trabajo(lav)
    impago = await _retirado_sin_pagar(lav, cuando=cuando)

    assert await _quienes(lav, sorteo.id) == []
    with pytest.raises(GuardFailedError, match="no participants"):
        await _srv(lav).draw(sorteo.id, now=DESPUES)

    await lav.jobs.record_payment(impago.id, lav.pago(await lav.jobs.balance(impago.id)))
    assert [c for c, _ in await _quienes(lav, sorteo.id)] == [lav.cliente]


async def test_con_un_cobro_anulado_no_participa(lav):
    sorteo = await _sorteo(lav)
    await _trabajo(lav)
    job = await _trabajo(lav, cuando=T - timedelta(days=90))
    pago = (await lav.session.scalars(select(Payment).where(Payment.job_id == job.id))).one()
    await lav.jobs.void_payment(pago.id, reason="error", idempotency_key=_k(), occurred_at=T)

    assert await _quienes(lav, sorteo.id) == []


async def test_un_auto_terminado_que_todavia_no_pago_no_excluye(lav):
    sorteo = await _sorteo(lav)
    await _trabajo(lav)
    await _trabajo(lav, cobrar=False)

    assert await _quienes(lav, sorteo.id) == [(lav.cliente, 1)]


async def test_la_deuda_de_un_trabajo_sin_cliente_no_excluye_a_nadie(lav):
    sorteo = await _sorteo(lav)
    await _trabajo(lav)
    await _trabajo(lav, cliente=None, cobrar=False)

    assert await _quienes(lav, sorteo.id) == [(lav.cliente, 1)]
