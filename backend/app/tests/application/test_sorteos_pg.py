"""Sorteos (7C.3) contra **Postgres real**, como `carwash_app`: el recorrido con los GRANT y el RLS
del rol de la app, y dos sorteos simultáneos. Datos sintéticos.
"""

# ruff: noqa: F811  (los fixtures importados se piden por nombre)
import asyncio
from datetime import UTC, datetime, time, timedelta

import pytest

from app.tests.application.test_fidelidad_pg import _cobrar, _ok
from app.tests.application.test_operacion_pg import (  # noqa: F401  (fixtures)
    _clave,
    fabrica,
    http,
    lav,
)

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]

URL = "/v1/loyalty/raffles"
#: Hace tres días al mediodía UTC: el mismo día en Argentina, y ya terminado.
LLEGADA = datetime.combine(datetime.now(UTC).date() - timedelta(days=3), time(15), tzinfo=UTC)


async def _visita(http, cabecera, lv) -> None:
    job = await _ok(
        await http.post(
            "/v1/jobs",
            json={
                "occurred_at": LLEGADA.isoformat(),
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
                f"/v1/jobs/{job['id']}/{accion}",
                json={"occurred_at": datetime.now(UTC).isoformat()},
                headers={**cabecera, **_clave()},
            )
        )
    await _ok(await _cobrar(http, cabecera, lv, job["id"]))


async def test_dos_sorteos_a_la_vez_dan_un_solo_ganador(http, lav):
    lv, cabecera = lav
    await _visita(http, cabecera, lv)
    sorteo = await _ok(
        await http.post(
            URL,
            json={
                "name": "Demo",
                "date_from": LLEGADA.date().isoformat(),
                "date_to": LLEGADA.date().isoformat(),
                "min_visits": 1,
                "reward_kind": "TEXTO",
                "reward_text": "Demo",
            },
            headers={**cabecera, **_clave()},
        )
    )
    url = f"{URL}/{sorteo['id']}"
    respuestas = await asyncio.gather(
        *(http.post(f"{url}/draw", headers={**cabecera, **_clave()}) for _ in range(2))
    )
    assert sorted(r.status_code for r in respuestas) == [200, 422], [r.text for r in respuestas]
    premios = await _ok(await http.get("/v1/loyalty/rewards", headers=cabecera))
    assert [p["origin"] for p in premios["items"]] == ["SORTEO"]
    entradas = await _ok(await http.get(f"{url}/entries", headers=cabecera))
    assert [e["visits"] for e in entradas["items"]] == [1]
    [fila] = (await _ok(await http.get(URL, headers=cabecera)))["items"]
    assert fila["reward_code"] == premios["items"][0]["code"]
