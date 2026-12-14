"""T3 ronda 2 de la PR 7C.1 (arreglos de f125d02): aislamiento en lo nuevo y PII en el 500.

Postgres real como `carwash_app`, con `hide_parameters=True` como el engine de producción.
Datos sintéticos.
"""

# ruff: noqa: F811  (los fixtures importados se piden por nombre)
import asyncio
import json
import logging
import uuid
from collections.abc import AsyncGenerator

import pytest
import pytest_asyncio
import sentry_sdk
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.observability.sentry import sdk_options
from app.tests.application.test_fidelidad_pg import _ahora, _finalizado, _ok
from app.tests.application.test_operacion_pg import _clave, _contar, http, lav  # noqa: F401
from app.tests.conftest_pg import PG_TEST_URL, _as_app_role, _with_driver
from app.tests.security.test_t3_fidelidad_aislamiento_pg import _hoy, dos  # noqa: F401

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]

MOTIVO = "compensacion demo irrepetible"


@pytest_asyncio.fixture
async def fabrica(pg_admin_engine, pg_engine) -> AsyncGenerator[async_sessionmaker, None]:
    await pg_engine.dispose()
    engine = create_async_engine(
        _as_app_role(_with_driver(PG_TEST_URL, "asyncpg")),
        poolclass=NullPool,
        hide_parameters=True,
    )
    yield async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    await engine.dispose()


@pytest.fixture
def sentry_todo():
    """Todo lo que saldría a Sentry (errores, eventos de log y trazas), ya pasado por los
    `before_send*` de producción."""
    capturados: list[dict] = []
    opciones = sdk_options("web")
    opciones.pop("traces_sampler")
    opciones["dsn"] = "http://clave@127.0.0.1:9/1"
    opciones["traces_sample_rate"] = 1.0
    for gancho in ("before_send", "before_send_transaction"):

        def guardar(evento, pista, original=opciones[gancho]):
            capturados.append(original(evento, pista))

        opciones[gancho] = guardar
    sentry_sdk.init(**opciones)
    try:
        yield capturados
    finally:
        sentry_sdk.get_client().close(timeout=0)
        sentry_sdk.get_global_scope().set_client(None)


# ── Aislamiento en lo nuevo ──────────────────────────────────────────────────


async def test_visitaron_no_cruza_negocios(http, dos):
    lv_a, _, a, lv_b, cab_b, _ = dos
    rango = {"filter": "VISITARON", "from": _hoy(), "to": _hoy()}
    url = "/v1/loyalty/customers"
    r = await http.get(url, params=rango | {"promo_id": a["promo"]}, headers=cab_b)
    assert r.status_code == 404, r.text
    lista = await _ok(await http.get(url, params=rango, headers=cab_b))
    assert [c["customer_id"] for c in lista["items"]] == [str(lv_b.cliente)]
    assert lista["total"] == 1


async def test_b_no_espera_ni_toma_el_candado_de_un_cliente_de_a(
    http, dos, pg_admin_engine, pg_tenant_a
):
    """Con el candado del cliente de A tomado, lo de B que nombra cosas de A responde igual."""
    lv_a, _, a, lv_b, cab_b, b = dos
    pedidos = [
        (
            f"/v1/customers/{lv_a.cliente}/loyalty/adjust",
            {"promo_id": b["promo"], "delta": 1, "reason": "x"},
        ),
        (f"/v1/customers/{lv_a.cliente}/loyalty/recalculate", None),
        (f"/v1/jobs/{b['abierto']}/reward", _ahora() | {"reward_id": a["premio"]}),
        (f"/v1/jobs/{b['abierto']}/reward", _ahora() | {"code": a["codigo"]}),
        (f"/v1/jobs/{a['abierto']}/reward", _ahora() | {"code": a["codigo"]}),
        (f"/v1/jobs/{a['cobrado']}/reward/remove", _ahora() | {"reason": "x"}),
    ]
    async with pg_admin_engine.connect() as conn, conn.begin():
        await conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"loyalty:{pg_tenant_a}:{lv_a.cliente}"},
        )
        for url, cuerpo in pedidos:
            r = await asyncio.wait_for(
                http.post(url, json=cuerpo, headers={**cab_b, **_clave()}), timeout=10
            )
            assert r.status_code == 404, (url, r.status_code, r.text)


async def test_asignar_cliente_por_nombre_no_cruza_ni_duplica(
    http, dos, pg_admin_engine, pg_tenant_a, pg_tenant_b
):
    lv_a, cab_a, a, lv_b, cab_b, b = dos
    ids = {}
    for tenant, cab in ((pg_tenant_a, cab_a), (pg_tenant_b, cab_b)):
        job = await _ok(
            await http.post(
                "/v1/jobs",
                json=_ahora()
                | {
                    "vehicle_id": str((lv_a if cab is cab_a else lv_b).vehiculo),
                    "vehicle_size_id": str((lv_a if cab is cab_a else lv_b).auto),
                    "service_ids": [str((lv_a if cab is cab_a else lv_b).lavado)],
                },
                headers={**cab, **_clave()},
            )
        )
        ids[tenant] = job["id"]
    cuerpo = _ahora() | {"name": "Persona Sin Telefono"}
    antes_a = await _contar(pg_admin_engine, "customers", pg_tenant_a)
    # B no llega a crear nada nombrando el trabajo de A.
    r = await http.post(
        f"/v1/jobs/{ids[pg_tenant_a]}/customer", json=cuerpo, headers={**cab_b, **_clave()}
    )
    assert r.status_code == 404
    assert await _contar(pg_admin_engine, "customers", pg_tenant_a) == antes_a

    clave = {"Idempotency-Key": "t3-r2-asignar"}
    clientes = []
    for tenant, cab in ((pg_tenant_a, cab_a), (pg_tenant_b, cab_b)):
        antes = await _contar(pg_admin_engine, "customers", tenant)
        url = f"/v1/jobs/{ids[tenant]}/customer"
        primero = await _ok(await http.post(url, json=cuerpo, headers={**cab, **clave}))
        segundo = await _ok(await http.post(url, json=cuerpo, headers={**cab, **clave}))
        assert await _contar(pg_admin_engine, "customers", tenant) == antes + 1
        clientes.append((primero["customer"], segundo["customer"]))
    assert clientes[0][0] == clientes[0][1]
    assert clientes[0][0] != clientes[1][0]


# ── PII ──────────────────────────────────────────────────────────────────────


async def test_las_trazas_no_llevan_el_codigo(http, dos, sentry_todo):
    _, cab_a, a, _, _, _ = dos
    await _ok(
        await http.get(
            "/v1/loyalty/rewards/lookup", params={"code": a["codigo_vale"]}, headers=cab_a
        )
    )
    assert any(e.get("type") == "transaction" for e in sentry_todo), "no hubo traza"
    assert a["codigo_vale"] not in json.dumps(sentry_todo, default=str)


async def _regalo_que_revienta_en_la_base(http, cabecera, admin) -> None:
    async with admin.begin() as conn:
        await conn.execute(
            text("ALTER TABLE rewards ADD CONSTRAINT t3_falla CHECK (false) NOT VALID")
        )
    try:
        r = await http.post(
            "/v1/loyalty/rewards",
            json={"kind": "MONTO", "value": 1, "transferable": True, "reason": MOTIVO},
            headers={**cabecera, "Idempotency-Key": f"k-{uuid.uuid4()}"},
        )
    finally:
        async with admin.begin() as conn:
            await conn.execute(text("ALTER TABLE rewards DROP CONSTRAINT t3_falla"))
    assert r.status_code == 500, r.text


async def test_el_log_del_500_no_lleva_codigo_ni_motivo(http, lav, pg_admin_engine, caplog):
    _, cabecera = lav
    with caplog.at_level(logging.INFO):
        await _regalo_que_revienta_en_la_base(http, cabecera, pg_admin_engine)
    registro = "\n".join(r.getMessage() for r in caplog.records)
    assert "request.unhandled_exception" in registro
    assert "t3_falla" in registro, "el traceback del error de base no quedó en el log"
    assert MOTIVO not in registro
    assert "Failing row contains" not in registro


async def test_el_500_no_manda_codigo_ni_motivo_a_sentry(http, lav, pg_admin_engine, sentry_todo):
    _, cabecera = lav
    await _regalo_que_revienta_en_la_base(http, cabecera, pg_admin_engine)
    errores = [e for e in sentry_todo if e.get("type") != "transaction"]
    assert errores
    assert "Failing row" not in json.dumps(errores, default=str)
    donde = [
        (clave, "exception" in e, e.get("logger"))
        for e in errores
        for clave, valor in e.items()
        if MOTIVO in json.dumps(valor, default=str)
    ]
    assert not donde, donde


async def test_la_falla_de_sync_sigue_sin_filtrar_por_ningun_evento(
    http, lav, pg_admin_engine, sentry_todo
):
    """El mismo recorrido de H2 (ronda 1), mirando todos los eventos que salen."""
    from app.tests.application.test_fidelidad_pg import _cobrar, _promo  # noqa: PLC0415

    lv, cabecera = lav
    await _promo(http, cabecera, lv, 1)
    job = await _finalizado(http, cabecera, lv)
    async with pg_admin_engine.begin() as conn:
        await conn.execute(
            text("ALTER TABLE rewards ADD CONSTRAINT t3_falla CHECK (false) NOT VALID")
        )
    try:
        await _ok(await _cobrar(http, cabecera, lv, job))
    finally:
        async with pg_admin_engine.begin() as conn:
            await conn.execute(text("ALTER TABLE rewards DROP CONSTRAINT t3_falla"))
    errores = [e for e in sentry_todo if e.get("type") != "transaction"]
    assert errores
    todo = json.dumps(errores, default=str)
    assert "Failing row" not in todo
    assert "[parameters:" not in todo
