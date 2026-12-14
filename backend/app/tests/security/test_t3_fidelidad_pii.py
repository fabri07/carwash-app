"""T3, tester de aislamiento de la PR 7C.1: PII en Sentry (FASE-7C-CONTRATO §9).

«Teléfono, nombre, código de premio y motivos van en el scrubbing.» Se capturan eventos reales del
SDK (mismas opciones que producción, sin red). Datos sintéticos.

Regresiones de hallazgos ya corregidos.
"""

import json
from collections.abc import Iterator

import pytest
import sentry_sdk

from app.application.services.loyalty_service import LoyaltyService
from app.observability.sentry import sdk_options
from app.tests.conftest import session_cookies

CODIGO = "P-QWXZKM"
NOMBRE = "Zulema Sintetica"
MOTIVO = "compensacion demo irrepetible"


@pytest.fixture
def eventos() -> Iterator[list[dict]]:
    capturados: list[dict] = []
    opciones = sdk_options("web")
    opciones.pop("traces_sampler")
    opciones["dsn"] = "http://clave@127.0.0.1:9/1"
    opciones["traces_sample_rate"] = 0.0
    original = opciones["before_send"]

    def guardar(evento, pista):
        capturados.append(original(evento, pista))

    opciones["before_send"] = guardar
    sentry_sdk.init(**opciones)
    try:
        yield capturados
    finally:
        sentry_sdk.get_client().close(timeout=0)
        sentry_sdk.get_global_scope().set_client(None)


def _romper(monkeypatch, metodo: str) -> None:
    async def falla(*args, **kwargs):
        raise RuntimeError("falla sintetica")

    monkeypatch.setattr(LoyaltyService, metodo, falla)


def _pedido(eventos: list[dict]) -> str:
    assert eventos, "no se capturó ningún evento"
    return json.dumps([e.get("request") for e in eventos], default=str)


async def test_el_codigo_no_viaja_en_el_query_string(client, owner, monkeypatch, eventos):
    _romper(monkeypatch, "lookup")
    r = await client.get(
        "/v1/loyalty/rewards/lookup", params={"code": CODIGO}, cookies=session_cookies(owner)
    )
    assert r.status_code == 500
    assert CODIGO not in _pedido(eventos)


async def test_el_motivo_del_regalo_no_viaja(client, owner, monkeypatch, eventos):
    _romper(monkeypatch, "grant_reward")
    r = await client.post(
        "/v1/loyalty/rewards",
        json={"kind": "TEXTO", "text": "demo", "transferable": True, "reason": MOTIVO},
        cookies=session_cookies(owner),
        headers={"Idempotency-Key": "t3-pii-regalo"},
    )
    assert r.status_code == 500
    assert MOTIVO not in _pedido(eventos)


def test_el_scrubbing_cubre_nombre_codigo_y_motivo_en_el_cuerpo():
    from app.observability.sentry import _scrub_event  # noqa: PLC0415

    evento = {"request": {"data": {"name": NOMBRE, "code": CODIGO, "reason": MOTIVO}}}
    limpio = json.dumps(_scrub_event(evento, {}))
    assert not [v for v in (NOMBRE, CODIGO, MOTIVO) if v in limpio]
