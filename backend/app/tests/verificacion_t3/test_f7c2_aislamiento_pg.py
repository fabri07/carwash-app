"""T3 de la 7C.2, tester de aislamiento: quitar el premio de un trabajo **pagado y sin cerrar**
(enmienda 2026-12-23 de §1.4), por HTTP, contra Postgres real como `carwash_app`.

El resto de F9 (rutas, ids en cuerpo y query, RLS) ya lo cubre
`security/test_t3_fidelidad_aislamiento_pg.py`. Datos sintéticos.
"""

# ruff: noqa: F811  (los fixtures importados se piden por nombre)
import pytest

from app.tests.application.test_fidelidad_pg import _ahora, _cobrar, _ok
from app.tests.application.test_operacion_pg import _clave, fabrica, http, lav  # noqa: F401
from app.tests.security.test_t3_fidelidad_aislamiento_pg import _foto, _staff, dos  # noqa: F401

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]


async def _pagado_sin_cerrar(http, cabecera, lv) -> str:
    """Un trabajo `PRESENTE` con un premio del 10 % y todo lo demás cobrado."""
    vale = await _ok(
        await http.post(
            "/v1/loyalty/rewards",
            json={"kind": "PORCENTAJE", "value": 1000, "transferable": True, "reason": "demo"},
            headers={**cabecera, **_clave()},
        )
    )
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
    await _ok(
        await http.post(
            f"/v1/jobs/{job['id']}/reward",
            json=_ahora() | {"reward_id": vale["id"]},
            headers={**cabecera, **_clave()},
        )
    )
    pagado = await _ok(await _cobrar(http, cabecera, lv, job["id"]))
    assert (pagado["status"], pagado["balance_due_cents"]) == ("PRESENTE", 0), pagado
    return job["id"]


async def test_pagado_sin_cerrar_solo_el_dueno_del_negocio_quita_el_premio(
    http, dos, pg_admin_engine, pg_user_factory, pg_tenant_a, pg_tenant_b
):
    lv_a, cab_a, _, _, cab_b, _ = dos
    job = await _pagado_sin_cerrar(http, cab_a, lv_a)
    cajero = await _staff(pg_admin_engine, pg_user_factory, pg_tenant_a, ["COBROS_REGISTRAR"])
    operador = await _staff(pg_admin_engine, pg_user_factory, pg_tenant_a, ["JOBS_OPERAR"])
    cajero_b = await _staff(pg_admin_engine, pg_user_factory, pg_tenant_b, ["COBROS_REGISTRAR"])
    antes = await _foto(pg_admin_engine, pg_tenant_a)
    url = f"/v1/jobs/{job}/reward/remove"
    cuerpo = _ahora() | {"reason": "motivo demo"}

    async def quitar(cab, json=cuerpo) -> int:
        return (await http.post(url, json=json, headers={**cab, **_clave()})).status_code

    assert await quitar(cajero) == 403
    assert await quitar(cajero, _ahora()) == 403
    assert await quitar(operador) == 403
    # Otro negocio: 404 y no 403, aunque la regla del dueño aplique a ese trabajo.
    assert await quitar(cajero_b) == 404
    assert await quitar(cab_b) == 404
    assert await quitar(cab_a, _ahora()) == 422  # el dueño, sin motivo
    assert await _foto(pg_admin_engine, pg_tenant_a) == antes

    # Sin COBROS_ANULAR no puede fabricar saldo anulando el cobro para saltarse la regla.
    detalle = await _ok(await http.get(f"/v1/jobs/{job}", headers=cab_a))
    (cobro,) = detalle["payments"]
    r = await http.post(
        f"/v1/jobs/{job}/payments/{cobro['id']}/void",
        json=_ahora() | {"reason": "x"},
        headers={**cajero, **_clave()},
    )
    assert r.status_code == 403, r.text

    quitado = await _ok(await http.post(url, json=cuerpo, headers={**cab_a, **_clave()}))
    assert quitado["reward"] is None
    assert quitado["balance_due_cents"] > 0


async def test_la_misma_clave_al_quitar_en_dos_negocios_no_se_cruza(
    http, dos, pg_admin_engine, pg_tenant_a
):
    lv_a, cab_a, _, lv_b, cab_b, _ = dos
    job_a = await _pagado_sin_cerrar(http, cab_a, lv_a)
    job_b = await _pagado_sin_cerrar(http, cab_b, lv_b)
    clave = {"Idempotency-Key": "t3-7c2-quitar"}
    cuerpo = _ahora() | {"reason": "motivo demo"}
    await _ok(
        await http.post(f"/v1/jobs/{job_a}/reward/remove", json=cuerpo, headers={**cab_a, **clave})
    )
    antes_a = await _foto(pg_admin_engine, pg_tenant_a)
    # B con la clave de A sobre el trabajo de A: 404, sin devolverle el trabajo "repetido".
    r = await http.post(f"/v1/jobs/{job_a}/reward/remove", json=cuerpo, headers={**cab_b, **clave})
    assert r.status_code == 404, r.text
    propio = await _ok(
        await http.post(f"/v1/jobs/{job_b}/reward/remove", json=cuerpo, headers={**cab_b, **clave})
    )
    assert (propio["id"], propio["reward"]) == (job_b, None)
    assert await _foto(pg_admin_engine, pg_tenant_a) == antes_a
