"""Fidelidad por HTTP (PR 7C.1): el recorrido completo, errores, permisos, idempotencia y 404
uniforme — FASE-7C-CONTRATO §4. Datos sintéticos; las reglas finas están en `tests/application/`.
"""

import uuid
from datetime import UTC, datetime, time, timedelta

import pytest_asyncio

from app.domain.permissions import Permission
from app.domain.roles import Role
from app.tests.application._armado import PRECIO_FIJO, Lavadero, armar_catalogo
from app.tests.conftest import make_profile, make_user, session_cookies

AHORA = datetime.now(UTC).replace(microsecond=0)
HOY = AHORA.date()


def _k() -> dict[str, str]:
    return {"Idempotency-Key": f"k-{uuid.uuid4()}"}


@pytest_asyncio.fixture
async def lav(db_session, tenant_a, owner) -> Lavadero:
    lv = await armar_catalogo(db_session, tenant_a.id, owner.id)
    for dia in range(1, 8):
        await lv.catalogo.add_business_hours(dia, time(0, 0), time(23, 59))
    return lv


async def _staff(db_session, tenant, nombre: str, permisos: set[Permission]):
    perfil = await make_profile(db_session, tenant, nombre, permisos)
    user = await make_user(
        db_session, tenant, Role.STAFF, f"{nombre.lower()}@example.com", profile=perfil
    )
    return session_cookies(user)


def _promo(lav: Lavadero, **pisar) -> dict:
    return {
        "name": "Lavados 2+1",
        "earn_type": "VISITAS",
        "rule": {
            "threshold": 2,
            "service_ids": [str(lav.lavado)],
            "reward_kind": "SERVICIO_GRATIS",
            "reward_service_id": str(lav.lavado),
        },
    } | pisar


async def _finalizado(client, cookies, lav: Lavadero, *, cliente: bool = True) -> dict:
    cuando = {"occurred_at": datetime.now(UTC).isoformat()}
    cuerpo = cuando | {
        "vehicle_id": str(lav.vehiculo),
        "vehicle_size_id": str(lav.auto),
        "service_ids": [str(lav.lavado)],
    }
    if cliente:
        cuerpo["customer_id"] = str(lav.cliente)
    r = await client.post("/v1/jobs", json=cuerpo, cookies=cookies, headers=_k())
    assert r.status_code == 201, r.text
    job = r.json()["id"]
    for accion in ("start", "finish"):
        r = await client.post(
            f"/v1/jobs/{job}/{accion}", json=cuando, cookies=cookies, headers=_k()
        )
        assert r.status_code == 200, r.text
    return r.json()


async def _cobrar(client, cookies, lav: Lavadero, job: dict) -> dict:
    r = await client.post(
        f"/v1/jobs/{job['id']}/payments",
        json={
            "occurred_at": datetime.now(UTC).isoformat(),
            "payment_method_id": str(lav.efectivo),
        },
        cookies=cookies,
        headers=_k(),
    )
    assert r.status_code == 200, r.text
    return r.json()


async def test_el_recorrido_promo_sellos_canje_y_entrega_en_cero(client, cookies_a, lav):
    r = await client.post("/v1/loyalty/promos", json=_promo(lav), cookies=cookies_a, headers=_k())
    assert r.status_code == 201, r.text
    promo = r.json()
    assert promo["active"] and promo["rule"]["threshold"] == 2

    for _ in range(2):
        await _cobrar(client, cookies_a, lav, await _finalizado(client, cookies_a, lav))
    ficha = (await client.get(f"/v1/customers/{lav.cliente}/loyalty", cookies=cookies_a)).json()
    assert [(c["progress"], c["completed"]) for c in ficha["cards"]] == [(2, True)]
    (premio,) = ficha["rewards"]

    hallado = await client.get(
        "/v1/loyalty/rewards/lookup", params={"code": premio["code"].lower()}, cookies=cookies_a
    )
    assert hallado.status_code == 200 and hallado.json()["id"] == premio["id"]

    job = await _finalizado(client, cookies_a, lav)
    ahora = {"occurred_at": datetime.now(UTC).isoformat()}
    clave = _k()
    for _ in range(2):  # el reenvío no canjea dos veces
        r = await client.post(
            f"/v1/jobs/{job['id']}/reward",
            json=ahora | {"code": premio["code"]},
            cookies=cookies_a,
            headers=clave,
        )
        assert r.status_code == 200, r.text
    canjeado = r.json()
    assert (canjeado["status"], canjeado["total_cents"]) == ("COBRADO", 0)
    assert canjeado["reward_discount_cents"] == PRECIO_FIJO
    assert canjeado["reward"]["code"] == premio["code"]

    entregado = await client.post(
        f"/v1/jobs/{job['id']}/charge-and-deliver", json=ahora, cookies=cookies_a, headers=_k()
    )
    assert entregado.status_code == 200, entregado.text
    assert entregado.json()["status"] == "RETIRADO"

    rango = {"from": str(HOY - timedelta(days=1)), "to": str(HOY + timedelta(days=1))}
    resumen = await client.get("/v1/loyalty/summary", params=rango, cookies=cookies_a)
    assert resumen.status_code == 200, resumen.text
    assert resumen.json()["rewards_redeemed"] == 1
    assert resumen.json()["reward_cost_cents"] == PRECIO_FIJO
    trabajos = await client.get("/v1/loyalty/summary/jobs", params=rango, cookies=cookies_a)
    assert trabajos.json()["total_cents"] == resumen.json()["stamped_revenue_cents"]
    assert trabajos.json()["total"] == 2
    canjes = await client.get(
        "/v1/loyalty/rewards", params={"status": "CANJEADO", **rango}, cookies=cookies_a
    )
    assert canjes.json()["total"] == 1
    lista = await client.get(
        "/v1/loyalty/customers", params={"filter": "VUELVEN", **rango}, cookies=cookies_a
    )
    assert [c["customer_id"] for c in lista.json()["items"]] == [str(lav.cliente)]


async def test_editar_apagar_prender_y_eliminar_una_promo(client, cookies_a, lav):
    promo = (
        await client.post("/v1/loyalty/promos", json=_promo(lav), cookies=cookies_a, headers=_k())
    ).json()
    cambio = _promo(lav, name="Otra")
    cambio.pop("earn_type")
    cambio["rule"]["threshold"] = 6
    r = await client.patch(f"/v1/loyalty/promos/{promo['id']}", json=cambio, cookies=cookies_a)
    assert r.status_code == 200, r.text
    assert (r.json()["name"], r.json()["rule"]["threshold"]) == ("Otra", 6)
    for accion, activa in (("deactivate", False), ("activate", True)):
        r = await client.post(f"/v1/loyalty/promos/{promo['id']}/{accion}", cookies=cookies_a)
        assert r.status_code == 200 and r.json()["active"] is activa
    r = await client.post(f"/v1/loyalty/promos/{promo['id']}/delete", cookies=cookies_a)
    assert r.status_code == 200 and r.json() == {"discarded_cards": 0}
    lista = await client.get("/v1/loyalty/promos", cookies=cookies_a)
    assert lista.json()["items"] == []


async def test_regalar_ajustar_anular_y_asignar_cliente(client, cookies_a, lav):
    promo = (
        await client.post("/v1/loyalty/promos", json=_promo(lav), cookies=cookies_a, headers=_k())
    ).json()
    clave = _k()
    ajuste = {"promo_id": promo["id"], "delta": 1, "reason": "Tarjeta en papel"}
    url = f"/v1/customers/{lav.cliente}/loyalty/adjust"
    r = await client.post(url, json=ajuste, cookies=cookies_a, headers=clave)
    assert r.status_code == 200, r.text
    r = await client.post(url, json=ajuste, cookies=cookies_a, headers=clave)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "DUPLICATE_IDEMPOTENT"
    r = await client.post(f"/v1/customers/{lav.cliente}/loyalty/recalculate", cookies=cookies_a)
    assert [c["progress"] for c in r.json()["cards"]] == [1]

    vale = await client.post(
        "/v1/loyalty/rewards",
        json={"kind": "MONTO", "value": 100_000, "transferable": True, "reason": "Regalo"},
        cookies=cookies_a,
        headers=_k(),
    )
    assert vale.status_code == 201, vale.text
    r = await client.post(
        f"/v1/loyalty/rewards/{vale.json()['id']}/void",
        json={"reason": "Mal cargado"},
        cookies=cookies_a,
        headers=_k(),
    )
    assert r.status_code == 200 and r.json()["status"] == "ANULADO"

    job = await _finalizado(client, cookies_a, lav, cliente=False)
    r = await client.post(
        f"/v1/jobs/{job['id']}/customer",
        json={
            "occurred_at": datetime.now(UTC).isoformat(),
            "name": "Persona Nueva",
            "phone": "11 5555-7777",
        },
        cookies=cookies_a,
        headers=_k(),
    )
    assert r.status_code == 200, r.text
    assert r.json()["customer"]["name"] == "Persona Nueva"


async def test_quitar_el_premio_por_http(client, cookies_a, lav):
    vale = (
        await client.post(
            "/v1/loyalty/rewards",
            json={"kind": "PORCENTAJE", "value": 5_000, "transferable": True, "reason": "x"},
            cookies=cookies_a,
            headers=_k(),
        )
    ).json()
    job = await _finalizado(client, cookies_a, lav)
    ahora = {"occurred_at": datetime.now(UTC).isoformat()}
    r = await client.post(
        f"/v1/jobs/{job['id']}/reward",
        json=ahora | {"reward_id": vale["id"]},
        cookies=cookies_a,
        headers=_k(),
    )
    assert r.json()["total_cents"] == PRECIO_FIJO // 2
    r = await client.post(
        f"/v1/jobs/{job['id']}/reward/remove", json=ahora, cookies=cookies_a, headers=_k()
    )
    assert r.status_code == 200, r.text
    assert r.json()["total_cents"] == PRECIO_FIJO and r.json()["reward"] is None


async def test_errores_y_permisos(client, cookies_a, lav, db_session, tenant_a):
    malo = _promo(lav)
    malo["rule"] = {"threshold": 2, "reward_kind": "PORCENTAJE"}
    r = await client.post("/v1/loyalty/promos", json=malo, cookies=cookies_a, headers=_k())
    assert r.status_code == 422 and r.json()["detail"]["code"] == "VALIDATION_ERROR"
    r = await client.get(
        "/v1/loyalty/rewards/lookup", params={"code": "P-ZZZZZZ"}, cookies=cookies_a
    )
    assert r.status_code == 404
    r = await client.get(f"/v1/customers/{uuid.uuid4()}/loyalty", cookies=cookies_a)
    assert r.status_code == 404

    cajero = await _staff(
        db_session, tenant_a, "Caja7c", {Permission.COBROS_REGISTRAR, Permission.JOBS_OPERAR}
    )
    for metodo, url in (
        ("get", "/v1/loyalty/promos"),
        ("get", "/v1/loyalty/customers"),
        ("get", "/v1/loyalty/rewards"),
    ):
        r = await getattr(client, metodo)(url, cookies=cajero)
        assert r.status_code == 403, url


async def test_la_imagen_de_la_tarjeta(client, cookies_a, cookies_b, db_session, tenant_a, lav):
    r = await client.post("/v1/loyalty/promos", json=_promo(lav), cookies=cookies_a, headers=_k())
    assert r.status_code == 201, r.text
    await _cobrar(client, cookies_a, lav, await _finalizado(client, cookies_a, lav))
    ficha = (await client.get(f"/v1/customers/{lav.cliente}/loyalty", cookies=cookies_a)).json()
    url = f"/v1/loyalty/cards/{ficha['cards'][0]['card_id']}/image.png"

    r = await client.get(url, cookies=cookies_a)
    assert r.status_code == 200 and r.headers["content-type"] == "image/png", r.text
    assert r.content.startswith(b"\x89PNG")
    assert (await client.get(url, cookies=cookies_b)).status_code == 404
    otro = f"/v1/loyalty/cards/{uuid.uuid4()}/image.png"
    assert (await client.get(otro, cookies=cookies_a)).status_code == 404
    sin_permiso = await _staff(db_session, tenant_a, "Operario", {Permission.JOBS_OPERAR})
    assert (await client.get(url, cookies=sin_permiso)).status_code == 403
