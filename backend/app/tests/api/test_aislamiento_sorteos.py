"""Aislamiento de los sorteos (7C.3): dos negocios sobre la misma base y permisos en el backend.

En SQLite no hay RLS: lo que se prueba acá es el filtro por tenant de la aplicación. Datos
sintéticos.
"""

import uuid
from datetime import date

import pytest_asyncio
from sqlalchemy import func, select

from app.domain.permissions import Permission
from app.domain.roles import Role
from app.persistence.models import Raffle, RaffleEntry, Reward
from app.tests.application._armado import Lavadero, armar_catalogo
from app.tests.conftest import make_profile, make_user, session_cookies

URL = "/v1/loyalty/raffles"


def _k(clave: str | None = None) -> dict[str, str]:
    return {"Idempotency-Key": clave or f"k-{uuid.uuid4()}"}


def _cuerpo(**pisar) -> dict:
    # Las visitas de `_armado` son del 21/9/2026: período ya terminado.
    return {
        "name": "Sorteo demo",
        "date_from": date(2026, 9, 1).isoformat(),
        "date_to": date(2026, 9, 30).isoformat(),
        "min_visits": 1,
        "reward_kind": "TEXTO",
        "reward_text": "Premio demo",
    } | pisar


async def _visita(lav: Lavadero) -> None:
    job = await lav.finalizado(await lav.walk_in(cliente=lav.cliente))
    await lav.jobs.record_payment(job.id, lav.pago(await lav.jobs.balance(job.id)))


@pytest_asyncio.fixture
async def dos(db_session, tenant_a, owner, tenant_b, owner_b) -> tuple[Lavadero, Lavadero]:
    a = await armar_catalogo(db_session, tenant_a.id, owner.id)
    b = await armar_catalogo(db_session, tenant_b.id, owner_b.id)
    await _visita(a)
    await _visita(b)
    return a, b


async def _crear(client, cookies, **pisar) -> str:
    r = await client.post(URL, json=_cuerpo(**pisar), cookies=cookies, headers=_k())
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _pedidos(client, cookies, raffle_id: str) -> list:
    return [
        await client.get(f"{URL}/{raffle_id}/entries", cookies=cookies),
        await client.post(f"{URL}/{raffle_id}/draw", cookies=cookies, headers=_k()),
        await client.post(f"{URL}/{raffle_id}/delete", cookies=cookies),
    ]


def _sin_traza(r) -> tuple[int, dict]:
    cuerpo = r.json()
    cuerpo.pop("trace_id", None)
    cuerpo.get("error", {}).pop("trace_id", None)
    return r.status_code, cuerpo


async def test_el_sorteo_ajeno_es_el_mismo_404_que_el_inexistente(client, owner, owner_b, dos):
    cookies_a, cookies_b = session_cookies(owner), session_cookies(owner_b)
    de_a = await _crear(client, cookies_a)

    lista = (await client.get(URL, cookies=cookies_b)).json()
    assert lista["items"] == [] and lista["total"] == 0
    ajeno = await _pedidos(client, cookies_b, de_a)
    nada = await _pedidos(client, cookies_b, str(uuid.uuid4()))
    assert [r.status_code for r in ajeno] == [404, 404, 404]
    assert [_sin_traza(r) for r in ajeno] == [_sin_traza(r) for r in nada]

    mio = (await client.get(URL, cookies=cookies_a)).json()["items"]
    assert [(s["id"], s["drawn_at"]) for s in mio] == [(de_a, None)]


async def test_un_sorteo_ya_hecho_tampoco_se_ve_desde_otro_negocio(
    client, db_session, owner, owner_b, dos
):
    a, b = dos
    cookies_a, cookies_b = session_cookies(owner), session_cookies(owner_b)
    de_a = await _crear(client, cookies_a)
    de_b = await _crear(client, cookies_b)

    for cookies, lav, raffle in ((cookies_a, a, de_a), (cookies_b, b, de_b)):
        antes = (await client.get(f"{URL}/{raffle}/entries", cookies=cookies)).json()
        assert [p["customer_id"] for p in antes["items"]] == [str(lav.cliente)]

    r = await client.post(f"{URL}/{de_a}/draw", cookies=cookies_a, headers=_k())
    assert r.status_code == 200, r.text
    codigo = r.json()["reward_code"]

    assert [x.status_code for x in await _pedidos(client, cookies_b, de_a)] == [404, 404, 404]
    r = await client.get("/v1/loyalty/rewards/lookup", params={"code": codigo}, cookies=cookies_b)
    assert r.status_code == 404
    r = await client.get("/v1/loyalty/rewards", cookies=cookies_b)
    assert r.status_code == 200 and r.json()["total"] == 0
    r = await client.get(f"/v1/customers/{a.cliente}/loyalty", cookies=cookies_b)
    assert r.status_code == 404

    entradas = (await db_session.scalars(select(RaffleEntry))).all()
    assert [(e.tenant_id, e.customer_id) for e in entradas] == [(a.tenant_id, a.cliente)]
    premio = (await db_session.scalars(select(Reward))).one()
    assert (premio.tenant_id, premio.customer_id) == (a.tenant_id, a.cliente)


async def test_no_se_crea_un_sorteo_con_el_servicio_de_otro(client, db_session, owner_b, dos):
    a, _ = dos
    cookies = session_cookies(owner_b)
    cuerpo = _cuerpo(
        reward_kind="SERVICIO_GRATIS", reward_service_id=str(a.lavado), reward_text=None
    )
    ajeno = await client.post(URL, json=cuerpo, cookies=cookies, headers=_k())
    nada = await client.post(
        URL,
        json=cuerpo | {"reward_service_id": str(uuid.uuid4())},
        cookies=cookies,
        headers=_k(),
    )
    assert ajeno.status_code == 404, ajeno.text
    assert _sin_traza(ajeno) == _sin_traza(nada)
    assert await db_session.scalar(select(func.count()).select_from(Raffle)) == 0


async def test_un_servicio_ajeno_en_un_premio_de_texto_se_descarta(
    client, db_session, owner_b, dos
):
    a, _ = dos
    await _crear(client, session_cookies(owner_b), reward_service_id=str(a.lavado))
    assert (await db_session.scalars(select(Raffle))).one().reward_service_id is None


async def test_la_misma_idempotency_key_en_dos_negocios_no_se_pisa(client, owner, owner_b, dos):
    clave = _k("misma-clave")
    for user in (owner, owner_b):
        r = await client.post(URL, json=_cuerpo(), cookies=session_cookies(user), headers=clave)
        assert r.status_code == 201, r.text


async def test_otro_usuario_del_negocio_que_repite_la_clave_no_recibe_nada(
    client, db_session, tenant_a, owner, dos
):
    clave = _k("clave-compartida")
    r = await client.post(URL, json=_cuerpo(), cookies=session_cookies(owner), headers=clave)
    assert r.status_code == 201
    creado = r.json()["id"]
    cajero = await make_user(db_session, tenant_a, Role.STAFF, "cajero-demo@example.com")
    r = await client.post(URL, json=_cuerpo(), cookies=session_cookies(cajero), headers=clave)
    assert r.status_code == 403
    assert creado not in r.text


async def test_un_empleado_con_todos_los_permisos_no_entra_a_ninguna_ruta(
    client, db_session, tenant_a, owner, dos
):
    de_a = await _crear(client, session_cookies(owner))
    perfil = await make_profile(db_session, tenant_a, "Todo", set(Permission))
    user = await make_user(
        db_session, tenant_a, Role.STAFF, "todo-demo@example.com", profile=perfil
    )
    cookies = session_cookies(user)
    respuestas = [
        await client.get(URL, cookies=cookies),
        await client.post(URL, json=_cuerpo(), cookies=cookies, headers=_k()),
        *await _pedidos(client, cookies, de_a),
        *await _pedidos(client, cookies, str(uuid.uuid4())),
    ]
    assert [r.status_code for r in respuestas] == [403] * len(respuestas)
    sorteo = (await db_session.scalars(select(Raffle))).one()
    assert sorteo.drawn_at is None and sorteo.voided_at is None


async def test_sin_sesion_no_hay_sorteos(client, dos):
    respuestas = [
        await client.get(URL),
        await client.post(URL, json=_cuerpo(), headers=_k()),
        *await _pedidos(client, None, str(uuid.uuid4())),
    ]
    assert [r.status_code for r in respuestas] == [401] * len(respuestas)
