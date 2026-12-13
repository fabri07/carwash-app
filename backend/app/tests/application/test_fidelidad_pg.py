"""Fidelidad (PR 7C.1) contra **Postgres real**, como `carwash_app` — FASE-7C-CONTRATO §8 y §10.

Lo que SQLite no puede probar: los GRANT y el RLS del rol de la app en todo el recorrido, y las
carreras de verdad (canje doble del mismo premio; dos cobros del mismo cliente en paralelo no
abren dos tarjetas). Datos sintéticos; reusa las fixtures de `test_operacion_pg`.
"""

# ruff: noqa: F811  (los fixtures importados se piden por nombre)
import asyncio
import uuid
from datetime import UTC, datetime

import pytest

from app.tests.application.test_operacion_pg import (  # noqa: F401  (fixtures)
    _clave,
    _contar,
    fabrica,
    http,
    lav,
)

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]


def _ahora() -> dict[str, str]:
    return {"occurred_at": datetime.now(UTC).isoformat()}


async def _ok(respuesta):
    assert respuesta.status_code in (200, 201), respuesta.text
    return respuesta.json()


async def _finalizado(http, cabecera, lv) -> str:
    job = await _ok(
        await http.post(
            "/v1/jobs",
            json=_ahora()
            | {
                "vehicle_id": str(lv.vehiculo),
                "vehicle_size_id": str(lv.auto),
                "service_ids": [str(lv.lavado)],
                "customer_id": str(lv.cliente),
            },
            headers={**cabecera, **_clave()},
        )
    )
    for accion in ("start", "finish"):
        await _ok(
            await http.post(
                f"/v1/jobs/{job['id']}/{accion}", json=_ahora(), headers={**cabecera, **_clave()}
            )
        )
    return job["id"]


def _cobrar(http, cabecera, lv, job: str):
    return http.post(
        f"/v1/jobs/{job}/payments",
        json=_ahora() | {"payment_method_id": str(lv.efectivo)},
        headers={**cabecera, **_clave()},
    )


async def _promo(http, cabecera, lv, umbral: int) -> str:
    promo = await _ok(
        await http.post(
            "/v1/loyalty/promos",
            json={
                "name": "Lavados",
                "earn_type": "VISITAS",
                "rule": {
                    "threshold": umbral,
                    "reward_kind": "SERVICIO_GRATIS",
                    "reward_service_id": str(lv.lavado),
                },
            },
            headers={**cabecera, **_clave()},
        )
    )
    return promo["id"]


async def test_el_recorrido_con_el_rol_de_la_app(http, lav, pg_admin_engine, pg_tenant_a):
    lv, cabecera = lav
    promo = await _promo(http, cabecera, lv, 1)
    cobrado = await _finalizado(http, cabecera, lv)
    await _ok(await _cobrar(http, cabecera, lv, cobrado))
    ficha = await _ok(await http.get(f"/v1/customers/{lv.cliente}/loyalty", headers=cabecera))
    (premio,) = ficha["rewards"]

    gratis = await _finalizado(http, cabecera, lv)
    canje = await _ok(
        await http.post(
            f"/v1/jobs/{gratis}/reward",
            json=_ahora() | {"code": premio["code"]},
            headers={**cabecera, **_clave()},
        )
    )
    assert (canje["status"], canje["total_cents"]) == ("COBRADO", 0)
    await _ok(
        await http.post(
            f"/v1/jobs/{gratis}/reward/remove",
            json=_ahora() | {"reason": "prueba"},
            headers={**cabecera, **_clave()},
        )
    )
    # Anular el cobro: el sello se descuenta y el premio sin usar se anula.
    detalle = await _ok(await http.get(f"/v1/jobs/{cobrado}", headers=cabecera))
    (pago,) = detalle["payments"]
    await _ok(
        await http.post(
            f"/v1/jobs/{cobrado}/payments/{pago['id']}/void",
            json=_ahora() | {"reason": "mal cargado"},
            headers={**cabecera, **_clave()},
        )
    )
    ficha = await _ok(await http.get(f"/v1/customers/{lv.cliente}/loyalty", headers=cabecera))
    assert [r["status"] for r in ficha["rewards"]] == ["ANULADO"]
    rango = {"from": datetime.now(UTC).date().isoformat()}
    rango["to"] = rango["from"]
    await _ok(await http.get("/v1/loyalty/summary", params=rango, headers=cabecera))
    await _ok(await http.get("/v1/loyalty/customers", headers=cabecera))
    await _ok(await http.post(f"/v1/loyalty/promos/{promo}/delete", headers=cabecera))


async def test_el_mismo_premio_canjeado_a_la_vez_en_dos_trabajos(http, lav):
    lv, cabecera = lav
    vale = await _ok(
        await http.post(
            "/v1/loyalty/rewards",
            json={"kind": "MONTO", "value": 100, "transferable": True, "reason": "x"},
            headers={**cabecera, **_clave()},
        )
    )
    trabajos = [await _finalizado(http, cabecera, lv) for _ in range(2)]
    respuestas = await asyncio.gather(
        *(
            http.post(
                f"/v1/jobs/{job}/reward",
                json=_ahora() | {"reward_id": vale["id"]},
                headers={**cabecera, **_clave()},
            )
            for job in trabajos
        )
    )
    assert sorted(r.status_code for r in respuestas) == [200, 422], [r.text for r in respuestas]


async def test_dos_cobros_a_la_vez_del_mismo_cliente_abren_una_sola_tarjeta(
    http,
    lav,
    pg_admin_engine,
    pg_tenant_a,
):
    lv, cabecera = lav
    await _promo(http, cabecera, lv, 5)
    trabajos = [await _finalizado(http, cabecera, lv) for _ in range(2)]
    respuestas = await asyncio.gather(*(_cobrar(http, cabecera, lv, j) for j in trabajos))
    assert [r.status_code for r in respuestas] == [200, 200], [r.text for r in respuestas]
    assert await _contar(pg_admin_engine, "loyalty_cards", pg_tenant_a) == 1
    assert await _contar(pg_admin_engine, "loyalty_entries", pg_tenant_a) == 2


async def test_otro_negocio_no_ve_promos_ni_premios(http, lav, pg_tenant_b, pg_user_factory):
    from app.tests.conftest import cookie_header  # noqa: PLC0415
    from app.utils.cookies import ACCESS_COOKIE  # noqa: PLC0415
    from app.utils.security import create_access_token  # noqa: PLC0415

    lv, cabecera = lav
    promo = await _promo(http, cabecera, lv, 3)
    otro = await pg_user_factory(pg_tenant_b, f"b-{uuid.uuid4().hex[:6]}@example.com")
    token = create_access_token({"sub": str(otro), "tenant_id": str(pg_tenant_b), "ver": 0})
    b = cookie_header({ACCESS_COOKIE: token})
    assert (await _ok(await http.get("/v1/loyalty/promos", headers=b)))["items"] == []
    assert (await http.post(f"/v1/loyalty/promos/{promo}/delete", headers=b)).status_code == 404
    r = await http.get(f"/v1/customers/{lv.cliente}/loyalty", headers=b)
    assert r.status_code == 404
