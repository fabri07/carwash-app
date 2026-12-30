"""Sorteos por HTTP (7C.3): recorrido, permisos, idempotencia y 404 uniforme. Datos sintéticos."""

# ruff: noqa: F401, F811  (`lav` es el fixture de `test_fidelidad`)

from datetime import timedelta

from app.domain.permissions import Permission
from app.tests.api.test_fidelidad import (
    HOY,
    _k,
    _staff,
    lav,
)
from app.tests.conftest import session_cookies

URL = "/v1/loyalty/raffles"
AYER = HOY - timedelta(days=2)


def _cuerpo(**pisar) -> dict:
    return {
        "name": "Sorteo demo",
        "date_from": (HOY - timedelta(days=30)).isoformat(),
        "date_to": AYER.isoformat(),
        "min_visits": 1,
        "reward_kind": "TEXTO",
        "reward_text": "Una aspiradora",
    } | pisar


async def test_crear_ver_participantes_y_eliminar(client, owner, lav):
    cookies = session_cookies(owner)
    r = await client.post(URL, json=_cuerpo(), cookies=cookies, headers=_k())
    assert r.status_code == 201, r.text
    sorteo = r.json()
    assert sorteo["name"] == "Sorteo demo" and sorteo["drawn_at"] is None
    r = await client.get(URL, cookies=cookies)
    assert [s["id"] for s in r.json()["items"]] == [sorteo["id"]]
    r = await client.get(f"{URL}/{sorteo['id']}/entries", cookies=cookies)
    assert r.status_code == 200 and r.json()["total"] == 0
    r = await client.post(f"{URL}/{sorteo['id']}/draw", cookies=cookies, headers=_k())
    assert r.status_code == 422 and "no participants" in r.text
    r = await client.post(f"{URL}/{sorteo['id']}/delete", cookies=cookies)
    assert r.status_code == 204, r.text
    assert (await client.get(URL, cookies=cookies)).json()["total"] == 0


async def test_reenviar_el_alta_no_crea_dos(client, owner, lav):
    cookies, clave = session_cookies(owner), _k()
    assert (
        await client.post(URL, json=_cuerpo(), cookies=cookies, headers=clave)
    ).status_code == 201
    r = await client.post(URL, json=_cuerpo(), cookies=cookies, headers=clave)
    assert r.status_code == 409
    assert (await client.get(URL, cookies=cookies)).json()["total"] == 1


async def test_los_sorteos_son_solo_del_dueno(client, db_session, tenant_a, lav):
    cajero = await _staff(db_session, tenant_a, "Cajero", set(Permission))
    assert (await client.get(URL, cookies=cajero)).status_code == 403
    r = await client.post(URL, json=_cuerpo(), cookies=cajero, headers=_k())
    assert r.status_code == 403


async def test_un_minimo_de_visitas_imposible_se_rechaza(client, owner, lav):
    r = await client.post(
        URL, json=_cuerpo(min_visits=10_000), cookies=session_cookies(owner), headers=_k()
    )
    assert r.status_code == 422, r.text
