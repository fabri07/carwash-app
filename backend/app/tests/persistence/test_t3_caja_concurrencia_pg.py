"""T3 (tester independiente) de la F7 PR 7.1: caja contra **Postgres real** — M1, M2, M3, M4, M6, M8,
M10, M11. Pedidos HTTP en paralelo, una sesión/transacción por pedido (NullPool). Datos sintéticos.
"""
# ruff: noqa: E501

import asyncio
import csv
import io
import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.persistence.db.session import get_db_session, make_session_dependency
from app.tests.application._armado import PRECIO_FIJO, Lavadero, armar_catalogo
from app.tests.conftest import cookie_header
from app.tests.conftest_pg import PG_TEST_URL, _as_app_role, _with_driver
from app.utils.cookies import ACCESS_COOKIE
from app.utils.security import create_access_token

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]

Factory = async_sessionmaker[AsyncSession]
CORDOBA = ZoneInfo("America/Argentina/Cordoba")


def _clave(prefijo: str = "k") -> dict[str, str]:
    return {"Idempotency-Key": f"{prefijo}-{uuid.uuid4()}"}


def _iso(instante: datetime) -> str:
    return instante.astimezone(UTC).isoformat()


@pytest_asyncio.fixture
async def fabrica(pg_admin_engine, pg_engine) -> AsyncGenerator[Factory, None]:
    await pg_engine.dispose()
    engine = create_async_engine(
        _as_app_role(_with_driver(PG_TEST_URL, "asyncpg")), poolclass=NullPool
    )
    yield async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    await engine.dispose()


@pytest_asyncio.fixture
async def http(fabrica: Factory, pg_clean) -> AsyncGenerator[AsyncClient, None]:
    from app.api.rate_limit import limiter  # noqa: PLC0415
    from app.main import create_app  # noqa: PLC0415

    limiter.reset()
    app = create_app()
    app.dependency_overrides[get_db_session] = make_session_dependency(fabrica)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as ac:
        yield ac


@pytest_asyncio.fixture
async def lav(fabrica: Factory, pg_tenant_a, pg_user_factory) -> tuple[Lavadero, dict[str, str]]:
    owner = await pg_user_factory(pg_tenant_a, f"owner-{uuid.uuid4().hex[:6]}@example.com")
    async with fabrica() as s, s.begin():
        armado = await armar_catalogo(s, pg_tenant_a, owner)
        for dia in range(1, 8):
            await armado.catalogo.add_business_hours(dia, time(0, 0), time(23, 59))
    token = create_access_token({"sub": str(owner), "tenant_id": str(pg_tenant_a), "ver": 0})
    return armado, cookie_header({ACCESS_COOKIE: token})


async def _sql(admin, query: str, **params):
    async with admin.connect() as conn:
        return (await conn.execute(text(query), params)).all()


async def _terminado(http, lv: Lavadero, cab: dict[str, str]) -> str:
    r = await http.post(
        "/v1/jobs",
        json={
            "occurred_at": _iso(datetime.now(UTC)),
            "plate": "AB123CD",
            "vehicle_size_id": str(lv.auto),
            "service_ids": [str(lv.lavado)],
        },
        headers={**cab, **_clave()},
    )
    assert r.status_code == 201, r.text
    jid = r.json()["id"]
    for accion in ("start", "finish"):
        x = await http.post(
            f"/v1/jobs/{jid}/{accion}",
            json={"occurred_at": _iso(datetime.now(UTC))},
            headers={**cab, **_clave()},
        )
        assert x.status_code == 200, x.text
    return jid


def _cyd(lv: Lavadero, **extra):
    return {
        "occurred_at": _iso(datetime.now(UTC)),
        "payment_method_id": str(lv.efectivo),
        "tip": {"amount_cents": 50_000, "payment_method_id": str(lv.credito)},
        **extra,
    }


async def _estado_del_job(admin, jid: str) -> dict:
    pagos = await _sql(
        admin,
        "SELECT kind::text, count(*), sum(amount_cents), "
        "count(*) FILTER (WHERE voided_at IS NULL) FROM payments WHERE job_id = :j GROUP BY kind",
        j=jid,
    )
    movs = await _sql(
        admin,
        "SELECT count(*) FROM cash_movements cm JOIN payments p ON p.id = cm.payment_id "
        "WHERE p.job_id = :j AND cm.voided_at IS NULL",
        j=jid,
    )
    pick = await _sql(
        admin,
        "SELECT count(*) FROM job_events WHERE job_id = :j AND event_type = 'JOB_PICKED_UP'",
        j=jid,
    )
    return {
        "pagos": {r[0]: (r[1], r[2], r[3]) for r in pagos},
        "movs_vivos": movs[0][0],
        "pickups": pick[0][0],
    }


# ── Caso 1 / M10 ─────────────────────────────────────────────────────────────


async def test_m10_cobrar_y_entregar_misma_clave_en_paralelo(http, lav, pg_admin_engine):
    lv, cab = lav
    jid = await _terminado(http, lv, cab)
    clave = _clave("cyd")
    rs = await asyncio.gather(
        *(
            http.post(f"/v1/jobs/{jid}/charge-and-deliver", json=_cyd(lv), headers={**cab, **clave})
            for _ in range(5)
        )
    )
    assert [r.status_code for r in rs] == [200] * 5, [(r.status_code, r.text) for r in rs]
    assert {r.json()["status"] for r in rs} == {"RETIRADO"}
    e = await _estado_del_job(pg_admin_engine, jid)
    assert e["pagos"] == {"SALDO": (1, PRECIO_FIJO, 1), "PROPINA": (1, 50_000, 1)}, e
    assert e["movs_vivos"] == 2 and e["pickups"] == 1
    final = (await http.get(f"/v1/jobs/{jid}", headers=cab)).json()
    assert final["paid_cents"] == PRECIO_FIJO and final["balance_due_cents"] == 0


async def test_m10_cobrar_y_entregar_claves_distintas_en_paralelo(http, lav, pg_admin_engine):
    lv, cab = lav
    jid = await _terminado(http, lv, cab)
    rs = await asyncio.gather(
        *(
            http.post(
                f"/v1/jobs/{jid}/charge-and-deliver", json=_cyd(lv), headers={**cab, **_clave()}
            )
            for _ in range(5)
        )
    )
    codigos = sorted(r.status_code for r in rs)
    assert codigos == [200, 409, 409, 409, 409], [(r.status_code, r.text) for r in rs]
    assert {r.json()["detail"]["code"] for r in rs if r.status_code == 409} == {
        "INVALID_TRANSITION"
    }
    e = await _estado_del_job(pg_admin_engine, jid)
    assert e["pagos"] == {"SALDO": (1, PRECIO_FIJO, 1), "PROPINA": (1, 50_000, 1)}, e
    assert e["movs_vivos"] == 2 and e["pickups"] == 1


async def test_m10_cobrar_y_entregar_contra_cobro_suelto_y_contra_otro_cyd(
    http, lav, pg_admin_engine
):
    """C&D vs /payments del saldo vs otro C&D: nunca sobrecobro, nunca 500."""
    lv, cab = lav
    jid = await _terminado(http, lv, cab)
    pago = {"occurred_at": _iso(datetime.now(UTC)), "payment_method_id": str(lv.efectivo)}
    tareas = [
        http.post(f"/v1/jobs/{jid}/charge-and-deliver", json=_cyd(lv), headers={**cab, **_clave()}),
        http.post(f"/v1/jobs/{jid}/payments", json=pago, headers={**cab, **_clave()}),
        http.post(f"/v1/jobs/{jid}/payments", json=pago, headers={**cab, **_clave()}),
        http.post(f"/v1/jobs/{jid}/charge-and-deliver", json=_cyd(lv), headers={**cab, **_clave()}),
    ]
    rs = await asyncio.gather(*tareas)
    assert all(r.status_code < 500 for r in rs), [(r.status_code, r.text) for r in rs]
    e = await _estado_del_job(pg_admin_engine, jid)
    saldo = e["pagos"]["SALDO"]
    assert saldo[1] == PRECIO_FIJO and saldo[2] == 1, e  # exactamente un SALDO vivo, el total
    assert e["pickups"] <= 1
    assert e["movs_vivos"] == sum(v[2] for v in e["pagos"].values())  # M2
    final = (await http.get(f"/v1/jobs/{jid}", headers=cab)).json()
    assert final["balance_due_cents"] == 0 and final["paid_cents"] == PRECIO_FIJO


async def test_m1_misma_clave_de_cyd_sobre_otro_job_es_conflict_no_duplicate(http, lav):
    lv, cab = lav
    j1, j2 = await _terminado(http, lv, cab), await _terminado(http, lv, cab)
    clave = _clave("cyd")
    a = await http.post(
        f"/v1/jobs/{j1}/charge-and-deliver", json=_cyd(lv), headers={**cab, **clave}
    )
    b = await http.post(
        f"/v1/jobs/{j2}/charge-and-deliver", json=_cyd(lv), headers={**cab, **clave}
    )
    assert a.status_code == 200
    assert b.status_code == 409, b.text
    assert b.json()["detail"]["code"] == "CONFLICT", b.text
    # y j2 no quedó a medias
    post = (await http.get(f"/v1/jobs/{j2}", headers=cab)).json()
    assert post["status"] == "FINALIZADO" and post["paid_cents"] == 0 and post["tips"] == []


async def test_m2_reenvio_tras_caida_a_mitad_completa_lo_que_falta(http, lav, pg_admin_engine):
    """Se simula la caída: el saldo ya cobrado con la clave derivada, sin propina ni retiro."""
    lv, cab = lav
    jid = await _terminado(http, lv, cab)
    clave = _clave("cyd")
    ahora = _iso(datetime.now(UTC))
    # Paso 1 a mano: el cobro con la clave derivada `:saldo`.
    k = clave["Idempotency-Key"]
    r = await http.post(
        f"/v1/jobs/{jid}/payments",
        json={"occurred_at": ahora, "payment_method_id": str(lv.efectivo)},
        headers={**cab, "Idempotency-Key": f"{k}:saldo"},
    )
    assert r.status_code == 200, r.text
    rs = await http.post(
        f"/v1/jobs/{jid}/charge-and-deliver", json=_cyd(lv), headers={**cab, **clave}
    )
    assert rs.status_code == 200, rs.text
    e = await _estado_del_job(pg_admin_engine, jid)
    assert e["pagos"] == {"SALDO": (1, PRECIO_FIJO, 1), "PROPINA": (1, 50_000, 1)}, e
    assert e["pickups"] == 1 and e["movs_vivos"] == 2


# ── Caso 2: cierres ─────────────────────────────────────────────────────────


def _cierre(lv: Lavadero, dia: date, medio=None, **extra):
    return {
        "business_date": dia.isoformat(),
        "payment_method_id": str(medio or lv.efectivo),
        "opening_cents": 100_000,
        "counted_cents": 100_000,
        **extra,
    }


async def test_cierres_simultaneos_misma_clave_un_solo_cierre_vivo(http, lav, pg_admin_engine):
    lv, cab = lav
    dia = datetime.now(CORDOBA).date()
    clave = _clave("cie")
    rs = await asyncio.gather(
        *(
            http.post("/v1/cash/closings", json=_cierre(lv, dia), headers={**cab, **clave})
            for _ in range(6)
        )
    )
    assert all(r.status_code == 201 for r in rs), [(r.status_code, r.text) for r in rs]
    assert len({r.json()["id"] for r in rs}) == 1
    vivos = await _sql(
        pg_admin_engine, "SELECT count(*) FROM cash_closings WHERE voided_at IS NULL"
    )
    assert vivos[0][0] == 1


async def test_cierres_simultaneos_claves_distintas_uno_gana_y_el_resto_closing_exists(
    http, lav, pg_admin_engine
):
    lv, cab = lav
    dia = datetime.now(CORDOBA).date()
    rs = await asyncio.gather(
        *(
            http.post("/v1/cash/closings", json=_cierre(lv, dia), headers={**cab, **_clave()})
            for _ in range(6)
        )
    )
    assert sorted(r.status_code for r in rs) == [201] + [409] * 5, [
        (r.status_code, r.text) for r in rs
    ]
    assert {r.json()["detail"]["code"] for r in rs if r.status_code == 409} == {"CLOSING_EXISTS"}
    vivos = await _sql(
        pg_admin_engine, "SELECT count(*) FROM cash_closings WHERE voided_at IS NULL"
    )
    assert vivos[0][0] == 1


async def test_cierres_mismo_dia_medios_distintos_conviven_y_anular_permite_recerrar(
    http, lav, pg_admin_engine
):
    lv, cab = lav
    dia = datetime.now(CORDOBA).date()
    rs = await asyncio.gather(
        http.post("/v1/cash/closings", json=_cierre(lv, dia), headers={**cab, **_clave()}),
        http.post(
            "/v1/cash/closings", json=_cierre(lv, dia, lv.credito), headers={**cab, **_clave()}
        ),
    )
    assert [r.status_code for r in rs] == [201, 201]
    cid = rs[0].json()["id"]
    v = await asyncio.gather(
        *(
            http.post(f"/v1/cash/closings/{cid}/void", json={"reason": "error"}, headers=cab)
            for _ in range(3)
        )
    )
    assert [r.status_code for r in v] == [200] * 3, [r.text for r in v]
    otra = await http.post("/v1/cash/closings", json=_cierre(lv, dia), headers={**cab, **_clave()})
    assert otra.status_code == 201, otra.text


async def test_m11_el_cierre_no_se_reescribe_con_cobros_posteriores(http, lav):
    lv, cab = lav
    hoy = datetime.now(CORDOBA).date()
    jid = await _terminado(http, lv, cab)
    r = await http.post(
        "/v1/cash/closings",
        json=_cierre(lv, hoy, opening_cents=0, counted_cents=0),
        headers={**cab, **_clave()},
    )
    assert r.status_code == 201
    esperado = r.json()["expected_cents"]
    await http.post(
        f"/v1/jobs/{jid}/payments",
        json={"occurred_at": _iso(datetime.now(UTC)), "payment_method_id": str(lv.efectivo)},
        headers={**cab, **_clave()},
    )
    dia = (await http.get("/v1/cash/day", params={"date": hoy.isoformat()}, headers=cab)).json()
    ef = next(m for m in dia["methods"] if m["payment_method_id"] == str(lv.efectivo))
    assert ef["closing"]["expected_cents"] == esperado == 0
    assert ef["net_cents"] == PRECIO_FIJO


# ── Caso 3: propina ─────────────────────────────────────────────────────────


async def test_propina_antes_del_saldo_no_baja_la_deuda_ni_asienta_y_entra_en_caja(
    http, lav, pg_admin_engine
):
    lv, cab = lav
    hoy = datetime.now(CORDOBA).date().isoformat()
    jid = await _terminado(http, lv, cab)
    t = await http.post(
        f"/v1/jobs/{jid}/tips",
        json={
            "occurred_at": _iso(datetime.now(UTC)),
            "amount_cents": PRECIO_FIJO,  # una propina IGUAL al total: si se colara, saldaría
            "payment_method_id": str(lv.efectivo),
        },
        headers={**cab, **_clave()},
    )
    assert t.status_code == 200, t.text
    j = t.json()
    assert j["status"] == "FINALIZADO" and j["paid_cents"] == 0
    assert j["balance_due_cents"] == PRECIO_FIJO and j["total_cents"] == PRECIO_FIJO
    # agenda del día (M4, hueco 2): 200 y sin colar la propina
    ag = await http.get("/v1/agenda/day", params={"date": hoy}, headers=cab)
    assert ag.status_code == 200, ag.text
    en = [e for e in ag.json()["entries"] if e.get("job_id") == jid]
    assert en, ag.json()
    blob = str(en[0])
    assert f"'balance_due_cents': {PRECIO_FIJO}" in blob or "'paid_cents': 0" in blob, blob
    # caja: propina en caja y en tips, NO en cobrado; deuda intacta
    d = (await http.get("/v1/cash/day", params={"date": hoy}, headers=cab)).json()
    assert d["tips_cents"] == PRECIO_FIJO and d["collected_cents"] == 0
    assert d["cash_cents"] == PRECIO_FIJO
    assert d["pending_cents"] == PRECIO_FIJO and d["debtors"] == 1
    assert d["arrears_cents"] == 0  # FINALIZADO = mostrador, no mora
    # ahora el saldo: queda COBRADO y la propina sigue aparte
    p = await http.post(
        f"/v1/jobs/{jid}/payments",
        json={"occurred_at": _iso(datetime.now(UTC)), "payment_method_id": str(lv.efectivo)},
        headers={**cab, **_clave()},
    )
    assert p.status_code == 200, p.text
    assert p.json()["status"] == "COBRADO" and p.json()["paid_cents"] == PRECIO_FIJO
    d = (await http.get("/v1/cash/day", params={"date": hoy}, headers=cab)).json()
    assert d["collected_cents"] == PRECIO_FIJO and d["tips_cents"] == PRECIO_FIJO
    assert d["cash_cents"] == 2 * PRECIO_FIJO and d["pending_cents"] == 0
    # anular la propina: nada cambia en el servicio, sale de caja y de la bolsa
    tip_id = p.json()["tips"][0]["id"]
    v = await http.post(
        f"/v1/jobs/{jid}/payments/{tip_id}/void",
        json={"occurred_at": _iso(datetime.now(UTC)), "reason": "error"},
        headers={**cab, **_clave()},
    )
    assert v.status_code == 200, v.text
    assert v.json()["status"] == "COBRADO" and v.json()["balance_due_cents"] == 0
    v2 = await http.post(
        f"/v1/jobs/{jid}/payments/{tip_id}/void",
        json={"occurred_at": _iso(datetime.now(UTC)), "reason": "error"},
        headers={**cab, **_clave()},
    )
    assert v2.status_code in (200, 409, 422), v2.text  # no doble resta, no 500
    d = (await http.get("/v1/cash/day", params={"date": hoy}, headers=cab)).json()
    assert d["tips_cents"] == 0 and d["cash_cents"] == PRECIO_FIJO
    bolsa = (await http.get("/v1/cash/tips", params={"from": hoy, "to": hoy}, headers=cab)).json()
    assert bolsa["gross_cents"] == 0 and bolsa["lines"] == []
    mov = await _sql(
        pg_admin_engine,
        "SELECT count(*) FROM cash_movements WHERE voided_at IS NULL",
    )
    assert mov[0][0] == 1


async def test_anular_el_saldo_de_un_job_con_propina_deja_mora_y_summary_coherente(http, lav):
    lv, cab = lav
    hoy = datetime.now(CORDOBA).date().isoformat()
    jid = await _terminado(http, lv, cab)
    r = await http.post(
        f"/v1/jobs/{jid}/charge-and-deliver", json=_cyd(lv), headers={**cab, **_clave()}
    )
    assert r.status_code == 200
    saldo_id = r.json()["payments"][0]["id"]
    v = await http.post(
        f"/v1/jobs/{jid}/payments/{saldo_id}/void",
        json={"occurred_at": _iso(datetime.now(UTC)), "reason": "error"},
        headers={**cab, **_clave()},
    )
    assert v.status_code == 200, v.text
    assert v.json()["status"] == "RETIRADO" and v.json()["balance_due_cents"] == PRECIO_FIJO
    d = (await http.get("/v1/cash/day", params={"date": hoy}, headers=cab)).json()
    assert d["pending_cents"] == PRECIO_FIJO == d["arrears_cents"]
    assert d["debtors"] == d["arrears_debtors"] == 1
    assert d["tips_cents"] == 50_000 and d["collected_cents"] == 0
    deudas = (await http.get("/v1/cash/debts", headers=cab)).json()
    assert deudas["total"] == 1 and deudas["items"][0]["status"] == "RETIRADO"
    assert deudas["items"][0]["balance_cents"] == PRECIO_FIJO


# ── Caso 4: frontera de medianoche ──────────────────────────────────────────


async def test_m8_frontera_de_medianoche_cordoba_resumen_libro_csv_coinciden(http, lav):
    lv, cab = lav
    jid = await _terminado(http, lv, cab)
    dia = date(2026, 11, 10)
    instantes = {
        "d9_ult": datetime(2026, 11, 9, 23, 59, 59, 999999, tzinfo=CORDOBA),
        "d10_ini": datetime(2026, 11, 10, 0, 0, 0, tzinfo=CORDOBA),
        "d10_ult": datetime(2026, 11, 10, 23, 59, 59, tzinfo=CORDOBA),
        "d11_ini": datetime(2026, 11, 11, 0, 0, 0, tzinfo=CORDOBA),
    }
    montos = {"d9_ult": 1_000, "d10_ini": 2_000, "d10_ult": 4_000, "d11_ini": 8_000}
    for nombre, cuando in instantes.items():
        r = await http.post(
            f"/v1/jobs/{jid}/payments",
            json={
                "occurred_at": _iso(cuando),
                "payment_method_id": str(lv.efectivo),
                "amount_cents": montos[nombre],
            },
            headers={**cab, **_clave()},
        )
        assert r.status_code == 200, (nombre, r.text)
    # el UTC de d10_ult es 11-11 02:59:59; el de d11_ini, 03:00:00
    assert _iso(instantes["d10_ult"]).startswith("2026-11-11T02:59:59")
    assert _iso(instantes["d11_ini"]).startswith("2026-11-11T03:00:00")

    async def resumen(d: date) -> dict:
        r = await http.get("/v1/cash/day", params={"date": d.isoformat()}, headers=cab)
        assert r.status_code == 200, r.text
        return r.json()

    assert (await resumen(date(2026, 11, 9)))["collected_cents"] == 1_000
    assert (await resumen(dia))["collected_cents"] == 6_000
    assert (await resumen(date(2026, 11, 11)))["collected_cents"] == 8_000
    libro = (
        await http.get(
            "/v1/cash/movements", params={"from": "2026-11-10", "to": "2026-11-10"}, headers=cab
        )
    ).json()
    assert sorted(m["amount_cents"] for m in libro["items"]) == [2_000, 4_000]
    assert libro["total"] == 2
    csvr = await http.get(
        "/v1/cash/movements/export.csv",
        params={"from": "2026-11-10", "to": "2026-11-10"},
        headers=cab,
    )
    assert csvr.status_code == 200 and csvr.headers["x-truncated"] == "false"
    assert csvr.content.startswith(b"\xef\xbb\xbf")
    filas = list(csv.reader(io.StringIO(csvr.content.decode("utf-8-sig"))))
    assert sorted(f[0] for f in filas[1:]) == ["2026-11-10 00:00:00", "2026-11-10 23:59:59"]
    # rango de varios días == suma de los resúmenes por día
    rango = (
        await http.get(
            "/v1/cash/movements", params={"from": "2026-11-09", "to": "2026-11-11"}, headers=cab
        )
    ).json()
    assert sum(m["amount_cents"] for m in rango["items"]) == 15_000
