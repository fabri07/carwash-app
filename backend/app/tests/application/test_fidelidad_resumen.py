"""FASE-7C-CONTRATO §4 «Resumen: definiciones» e invariante F6 — cada número coincide con su lista.

Datos sintéticos. `T` es el lunes 21/9/2026 10:00 UTC; las promos se crean el día anterior.
"""

import uuid
from datetime import timedelta

import pytest

from app.application.services import LoyaltyReportService
from app.application.services.errors import NotFoundError
from app.domain.enums import RewardKind
from app.tests.application._armado import PRECIO_FIJO, Lavadero, T
from app.tests.application.test_fidelidad_service import (  # noqa: F401  (`lav` es el fixture)
    _canjear,
    _cobrado,
    _fid,
    _k,
    _promo,
    _trabajo,
    lav,
)

DESDE, HASTA = T.date() - timedelta(days=7), T.date() + timedelta(days=7)


def _rep(lv: Lavadero) -> LoyaltyReportService:
    return LoyaltyReportService(lv.session, lv.tenant_id, lv.owner_id)


async def _escenario(lv: Lavadero):
    """Cliente Uno: 3 de 4 (a uno). Otro: 4 de 4 y un canje (vuelve). Un vale sin usar."""
    promo = await _promo(lv)
    for _ in range(3):
        await _cobrado(lv)
    otro = (await lv.clientes.resolve_by_phone("11 5555-6666", name="Otro")).customer.id
    for _ in range(4):
        await _cobrado(lv, cliente=otro)
    premio = next(r for r in (await _fid(lv).customer_loyalty(otro)).rewards)
    await _canjear(lv, await _trabajo(lv, cliente=otro), premio)
    await _fid(lv).grant_reward(
        customer_id=lv.cliente, kind=RewardKind.TEXTO, text="Aromatizante", reason="x"
    )
    return promo, otro


async def test_el_resumen_cuenta_lo_que_dicen_las_definiciones(lav):  # noqa: F811
    await _escenario(lav)
    r = await _rep(lav).summary(date_from=DESDE, date_to=HASTA)
    assert r.customers_with_card == 1  # la de «Otro» ya está completa
    assert r.one_away == 1
    assert r.rewards_available == 1
    assert (r.rewards_redeemed, r.rewards_expired) == (1, 0)
    assert r.reward_cost_cents == PRECIO_FIJO
    assert r.stamped_revenue_cents == 7 * PRECIO_FIJO  # el gratis no sumó
    assert (r.visitors, r.returning) == (2, 2)


async def test_cada_numero_coincide_con_su_lista(lav):  # noqa: F811
    promo, otro = await _escenario(lav)
    rep = _rep(lav)
    for promo_id in (None, promo.id):
        r = await rep.summary(promo_id=promo_id, date_from=DESDE, date_to=HASTA)
        for filtro, numero in (
            ("CON_TARJETA", r.customers_with_card),
            ("A_UNO", r.one_away),
            ("VUELVEN", r.returning),
        ):
            pagina = await rep.customers(
                filtro, promo_id=promo_id, date_from=DESDE, date_to=HASTA, limit=50, offset=0
            )
            assert pagina.total == len(pagina.lines) == numero, filtro
        for estado, numero in (
            ("DISPONIBLE", r.rewards_available),
            ("CANJEADO", r.rewards_redeemed),
            ("VENCIDO", r.rewards_expired),
        ):
            desde = (DESDE, HASTA) if estado != "DISPONIBLE" else (None, None)
            lista = await rep.rewards(
                estado,
                promo_id=promo_id,
                date_from=desde[0],
                date_to=desde[1],
                limit=50,
                offset=0,
            )
            assert lista.total == numero, estado
        canjes = await rep.rewards(
            "CANJEADO", promo_id=promo_id, date_from=DESDE, date_to=HASTA, limit=50, offset=0
        )
        assert sum(x.discount_cents for x in canjes.lines) == r.reward_cost_cents
        trabajos = await rep.stamped_jobs(
            promo_id=promo_id, date_from=DESDE, date_to=HASTA, limit=50, offset=0
        )
        assert trabajos.total_cents == r.stamped_revenue_cents
        assert sum(j.amount_cents for j in trabajos.lines) == r.stamped_revenue_cents


async def test_la_lista_de_clientes_trae_avance_premios_y_ultima_visita(lav):  # noqa: F811
    await _escenario(lav)
    pagina = await _rep(lav).customers("TODOS", limit=50, offset=0)
    assert pagina.total == 2
    uno = next(x for x in pagina.lines if x.customer_id == lav.cliente)
    assert uno.name == "Cliente Uno" and uno.available_rewards == 1
    assert uno.last_visit == T.date()
    assert [(c.progress, c.threshold) for c in uno.cards] == [(3, 4)]


async def test_inactivos_y_premios_por_vencer_se_piden_por_dias(lav):  # noqa: F811
    await _escenario(lav)
    rep = _rep(lav)
    hoy = await _fid(lav).local_day()
    await _fid(lav).grant_reward(
        customer_id=lav.cliente,
        kind=RewardKind.TEXTO,
        text="Cera",
        expires_on=hoy + timedelta(days=3),
        reason="x",
    )
    por_vencer = await rep.customers("POR_VENCER", days=7, limit=50, offset=0)
    assert [x.customer_id for x in por_vencer.lines] == [lav.cliente]
    assert (await rep.customers("POR_VENCER", days=2, limit=50, offset=0)).total == 0
    # `T` es futuro respecto del reloj real o no: se compara contra la última visita.
    inactivos = await rep.customers("INACTIVOS", days=(hoy - T.date()).days + 1, limit=50, offset=0)
    assert inactivos.total == 0


async def test_una_promo_que_no_existe_es_404(lav):  # noqa: F811
    with pytest.raises(NotFoundError):
        await _rep(lav).summary(promo_id=uuid.uuid4(), date_from=DESDE, date_to=HASTA)
