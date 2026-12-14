"""T3, tester de aislamiento de la PR 7C.1 (FASE-7C-CONTRATO §4 y §8, F9) contra Postgres real.

Dos negocios con datos de fidelidad. B ataca a A por cada ruta, campo de cuerpo y query param, y por
SQL directo con el rol `carwash_app`. Datos sintéticos.
"""

# ruff: noqa: F811  (los fixtures importados se piden por nombre)
import json
import uuid
from datetime import datetime, time
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.tests.application._armado import Lavadero, armar_catalogo
from app.tests.application.test_fidelidad_pg import _ahora, _cobrar, _finalizado, _ok
from app.tests.application.test_operacion_pg import _clave, fabrica, http, lav  # noqa: F401
from app.tests.conftest import cookie_header
from app.utils.cookies import ACCESS_COOKIE
from app.utils.security import create_access_token

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]

TABLAS = (
    "loyalty_promos",
    "loyalty_promo_versions",
    "loyalty_promo_periods",
    "loyalty_cards",
    "loyalty_entries",
    "rewards",
)


def _hoy() -> str:
    """El día del negocio: los rangos del resumen son locales, no UTC."""
    return datetime.now(ZoneInfo("America/Argentina/Cordoba")).date().isoformat()


def _cabecera(user: uuid.UUID, tenant: uuid.UUID) -> dict[str, str]:
    token = create_access_token({"sub": str(user), "tenant_id": str(tenant), "ver": 0})
    return cookie_header({ACCESS_COOKIE: token})


async def _datos(http, cabecera, lv: Lavadero) -> dict[str, str]:
    """Una promo con premio emitido, otra con tarjeta abierta, un vale y un trabajo sin canjear."""
    ids: dict[str, str] = {}
    for clave, umbral in (("promo", 1), ("promo_abierta", 5)):
        promo = await _ok(
            await http.post(
                "/v1/loyalty/promos",
                json={
                    "name": f"Promo {uuid.uuid4().hex[:6]}",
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
        ids[clave] = promo["id"]
    ids["cobrado"] = await _finalizado(http, cabecera, lv)
    await _ok(await _cobrar(http, cabecera, lv, ids["cobrado"]))
    ficha = await _ok(await http.get(f"/v1/customers/{lv.cliente}/loyalty", headers=cabecera))
    (premio,) = ficha["rewards"]
    ids["premio"], ids["codigo"] = premio["id"], premio["code"]
    vale = await _ok(
        await http.post(
            "/v1/loyalty/rewards",
            json={"kind": "MONTO", "value": 100, "transferable": True, "reason": "vale demo"},
            headers={**cabecera, **_clave()},
        )
    )
    ids["vale"], ids["codigo_vale"] = vale["id"], vale["code"]
    ids["abierto"] = await _finalizado(http, cabecera, lv)
    return ids


@pytest_asyncio.fixture
async def dos(http, lav, fabrica, pg_tenant_a, pg_tenant_b, pg_user_factory):
    lv_a, cab_a = lav
    owner_b = await pg_user_factory(pg_tenant_b, f"b-{uuid.uuid4().hex[:6]}@example.com")
    async with fabrica() as s, s.begin():
        lv_b = await armar_catalogo(s, pg_tenant_b, owner_b)
        for dia in range(1, 8):
            await lv_b.catalogo.add_business_hours(dia, time(0, 0), time(23, 59))
    cab_b = _cabecera(owner_b, pg_tenant_b)
    a = await _datos(http, cab_a, lv_a)
    b = await _datos(http, cab_b, lv_b)
    return lv_a, cab_a, a, lv_b, cab_b, b


async def _foto(admin, tenant: uuid.UUID) -> dict[str, list[str]]:
    """Todo lo de un negocio que la fidelidad puede tocar."""
    foto = {}
    async with admin.connect() as conn:
        for tabla in (*TABLAS, "jobs", "customers", "job_events"):
            filas = await conn.execute(
                text(f"SELECT row_to_json(t)::text FROM {tabla} t WHERE tenant_id = :t"),  # noqa: S608
                {"t": tenant},
            )
            foto[tabla] = sorted(r[0] for r in filas)
    return foto


def _ataques(lv_a: Lavadero, a: dict, lv_b: Lavadero, b: dict) -> list[tuple[str, str, dict]]:
    """(nombre, método y URL, kwargs) de todo pedido de B que nombra algo de A."""
    hoy = _hoy()
    rango = {"from": hoy, "to": hoy}
    regla = {
        "threshold": 2,
        "reward_kind": "SERVICIO_GRATIS",
        "reward_service_id": str(lv_b.lavado),
    }
    con_alcance = regla | {"service_ids": [str(lv_a.lavado)]}
    con_premio = regla | {"reward_service_id": str(lv_a.lavado)}

    def alta(rule: dict) -> dict:
        return {"json": {"name": "x", "earn_type": "VISITAS", "rule": rule}}

    cambio = {"json": {"name": "x", "rule": regla}}
    out = [
        ("patch promo", f"PATCH /v1/loyalty/promos/{a['promo']}", cambio),
        ("activate", f"POST /v1/loyalty/promos/{a['promo']}/activate", {}),
        ("deactivate", f"POST /v1/loyalty/promos/{a['promo']}/deactivate", {}),
        ("delete", f"POST /v1/loyalty/promos/{a['promo']}/delete", {}),
        ("alta alcance ajeno", "POST /v1/loyalty/promos", alta(con_alcance)),
        ("alta premio ajeno", "POST /v1/loyalty/promos", alta(con_premio)),
        (
            "patch alcance ajeno",
            f"PATCH /v1/loyalty/promos/{b['promo']}",
            {"json": {"name": "x", "rule": con_alcance}},
        ),
        (
            "patch premio ajeno",
            f"PATCH /v1/loyalty/promos/{b['promo']}",
            {"json": {"name": "x", "rule": con_premio}},
        ),
        ("clientes por promo", "GET /v1/loyalty/customers", {"params": {"promo_id": a["promo"]}}),
        ("ficha", f"GET /v1/customers/{lv_a.cliente}/loyalty", {}),
        (
            "ajuste cliente ajeno",
            f"POST /v1/customers/{lv_a.cliente}/loyalty/adjust",
            {"json": {"promo_id": b["promo"], "delta": 1, "reason": "x"}},
        ),
        (
            "ajuste promo ajena",
            f"POST /v1/customers/{lv_b.cliente}/loyalty/adjust",
            {"json": {"promo_id": a["promo_abierta"], "delta": 1, "reason": "x"}},
        ),
        ("recalcular", f"POST /v1/customers/{lv_a.cliente}/loyalty/recalculate", {}),
        ("premios por promo", "GET /v1/loyalty/rewards", {"params": {"promo_id": a["promo"]}}),
        (
            "regalo a cliente ajeno",
            "POST /v1/loyalty/rewards",
            {
                "json": {
                    "customer_id": str(lv_a.cliente),
                    "kind": "MONTO",
                    "value": 1,
                    "reason": "x",
                }
            },
        ),
        (
            "regalo con servicio ajeno",
            "POST /v1/loyalty/rewards",
            {
                "json": {
                    "transferable": True,
                    "kind": "SERVICIO_GRATIS",
                    "service_id": str(lv_a.lavado),
                    "reason": "x",
                }
            },
        ),
        ("anular", f"POST /v1/loyalty/rewards/{a['premio']}/void", {"json": {"reason": "x"}}),
        ("lookup", "GET /v1/loyalty/rewards/lookup", {"params": {"code": a["codigo"]}}),
        ("lookup vale", "GET /v1/loyalty/rewards/lookup", {"params": {"code": a["codigo_vale"]}}),
        ("resumen", "GET /v1/loyalty/summary", {"params": rango | {"promo_id": a["promo"]}}),
        (
            "resumen jobs",
            "GET /v1/loyalty/summary/jobs",
            {"params": rango | {"promo_id": a["promo"]}},
        ),
        (
            "canje código ajeno",
            f"POST /v1/jobs/{b['abierto']}/reward",
            {"json": _ahora() | {"code": a["codigo_vale"]}},
        ),
        (
            "canje id ajeno",
            f"POST /v1/jobs/{b['abierto']}/reward",
            {"json": _ahora() | {"reward_id": a["vale"]}},
        ),
        (
            "canje en job ajeno",
            f"POST /v1/jobs/{a['abierto']}/reward",
            {"json": _ahora() | {"code": b["codigo_vale"]}},
        ),
        (
            "quitar en job ajeno",
            f"POST /v1/jobs/{a['cobrado']}/reward/remove",
            {"json": _ahora() | {"reason": "x"}},
        ),
        (
            "asignar en job ajeno",
            f"POST /v1/jobs/{a['abierto']}/customer",
            {"json": _ahora() | {"customer_id": str(lv_b.cliente), "reason": "x"}},
        ),
        (
            "asignar en job ajeno por teléfono",
            f"POST /v1/jobs/{a['abierto']}/customer",
            {"json": _ahora() | {"name": "Intruso", "phone": "11 2222-3333", "reason": "x"}},
        ),
        (
            "asignar cliente ajeno",
            f"POST /v1/jobs/{b['abierto']}/customer",
            {"json": _ahora() | {"customer_id": str(lv_a.cliente), "reason": "x"}},
        ),
    ]
    return out


async def test_b_no_toca_ni_ve_nada_de_a(http, dos, pg_admin_engine, pg_tenant_a, pg_tenant_b):
    lv_a, _, a, lv_b, cab_b, b = dos
    antes_a = await _foto(pg_admin_engine, pg_tenant_a)
    antes_b = await _foto(pg_admin_engine, pg_tenant_b)
    fallas = []
    for nombre, ruta, kwargs in _ataques(lv_a, a, lv_b, b):
        metodo, url = ruta.split(" ", 1)
        r = await http.request(metodo, url, headers={**cab_b, **_clave()}, **kwargs)
        if r.status_code != 404:
            fallas.append((nombre, r.status_code, r.text))
            continue
        cuerpo = r.text
        for secreto in (a["codigo"], a["codigo_vale"], a["premio"], a["promo"]):
            if secreto in cuerpo:
                fallas.append((nombre, "filtra", cuerpo))
    assert not fallas, fallas
    assert await _foto(pg_admin_engine, pg_tenant_a) == antes_a
    assert await _foto(pg_admin_engine, pg_tenant_b) == antes_b


async def test_lo_ajeno_y_lo_inexistente_responden_igual(http, dos):
    """Sin oráculo de existencia: mismo estado y mismo error para un id de A y uno al azar."""
    lv_a, _, a, lv_b, cab_b, b = dos
    azar = str(uuid.uuid4())
    falsos = {k: azar for k in a} | {"codigo": "P-ZZZZZZ", "codigo_vale": "P-YYYYYY"}

    class Falso:
        lavado = cliente = azar

    reales = _ataques(lv_a, a, lv_b, b)
    inventados = _ataques(Falso, falsos, lv_b, b)
    for (nombre, ruta, kw), (_, ruta_f, kw_f) in zip(reales, inventados, strict=True):
        respuestas = []
        for r, k in ((ruta, kw), (ruta_f, kw_f)):
            metodo, url = r.split(" ", 1)
            res = await http.request(metodo, url, headers={**cab_b, **_clave()}, **k)
            cuerpo = res.json()
            respuestas.append(
                (res.status_code, json.dumps(cuerpo.get("error", cuerpo), default=str))
            )
        estados = [s for s, _ in respuestas]
        assert estados == [404, 404], (nombre, respuestas)


async def test_los_listados_y_totales_de_b_no_cuentan_nada_de_a(http, dos):
    lv_a, _, a, lv_b, cab_b, b = dos
    hoy = _hoy()
    promos = await _ok(await http.get("/v1/loyalty/promos", headers=cab_b))
    assert {p["id"] for p in promos["items"]} == {b["promo"], b["promo_abierta"]}
    premios = await _ok(await http.get("/v1/loyalty/rewards", headers=cab_b))
    assert {p["id"] for p in premios["items"]} == {b["premio"], b["vale"]}
    for filtro in ("TODOS", "CON_TARJETA", "A_UNO", "VUELVEN", "INACTIVOS", "POR_VENCER"):
        lista = await _ok(
            await http.get(
                "/v1/loyalty/customers",
                params={"filter": filtro, "from": hoy, "to": hoy},
                headers=cab_b,
            )
        )
        assert str(lv_a.cliente) not in {c["customer_id"] for c in lista["items"]}, filtro
        assert lista["total"] <= 1, (filtro, lista["total"])
    resumen = await _ok(
        await http.get("/v1/loyalty/summary", params={"from": hoy, "to": hoy}, headers=cab_b)
    )
    assert resumen["customers_with_card"] == 1
    assert resumen["rewards_available"] == 2
    assert resumen["visitors"] == 1
    trabajos = await _ok(
        await http.get("/v1/loyalty/summary/jobs", params={"from": hoy, "to": hoy}, headers=cab_b)
    )
    assert [j["job_id"] for j in trabajos["items"]] == [b["cobrado"]]


async def test_un_dato_ajeno_en_un_campo_que_el_tipo_no_usa_se_descarta(http, dos):
    lv_a, _, _, lv_b, cab_b, _ = dos
    premio = await _ok(
        await http.post(
            "/v1/loyalty/rewards",
            json={
                "transferable": True,
                "kind": "MONTO",
                "value": 1,
                "service_id": str(lv_a.lavado),
                "reason": "x",
                "tenant_id": str(lv_a.tenant_id),
            },
            headers={**cab_b, **_clave()},
        )
    )
    assert premio["reward_service_id"] is None
    promo = await _ok(
        await http.post(
            "/v1/loyalty/promos",
            json={
                "name": "x",
                "earn_type": "VISITAS",
                "rule": {
                    "threshold": 2,
                    "reward_kind": "TEXTO",
                    "reward_text": "demo",
                    "reward_service_id": str(lv_a.lavado),
                },
            },
            headers={**cab_b, **_clave()},
        )
    )
    assert promo["rule"]["reward_service_id"] is None


async def test_la_misma_clave_de_idempotencia_en_dos_negocios_no_se_cruza(http, dos):
    _, cab_a, a, _, cab_b, b = dos
    clave = {"Idempotency-Key": "t3-misma-clave"}
    cuerpo = {"transferable": True, "kind": "MONTO", "value": 1, "reason": "x"}
    ra = await _ok(await http.post("/v1/loyalty/rewards", json=cuerpo, headers={**cab_a, **clave}))
    rb = await _ok(await http.post("/v1/loyalty/rewards", json=cuerpo, headers={**cab_b, **clave}))
    assert ra["id"] != rb["id"]

    canje = {"Idempotency-Key": "t3-mismo-canje"}
    for cab, ids in ((cab_a, a), (cab_b, b)):
        r = await _ok(
            await http.post(
                f"/v1/jobs/{ids['abierto']}/reward",
                json=_ahora() | {"reward_id": ids["vale"]},
                headers={**cab, **canje},
            )
        )
        assert r["id"] == ids["abierto"]
        assert r["reward"]["id"] == ids["vale"]


async def test_un_token_de_a_con_el_tenant_de_b_no_entra(http, dos, pg_tenant_b, pg_admin_engine):
    """El `sub` es de A y el `tenant_id` de B: el usuario no existe en B."""
    _, cab_a, _, _, _, _ = dos
    async with pg_admin_engine.connect() as conn:
        owner_a = await conn.scalar(
            text("SELECT id FROM users WHERE tenant_id <> :t LIMIT 1"), {"t": pg_tenant_b}
        )
    r = await http.get("/v1/loyalty/promos", headers=_cabecera(owner_a, pg_tenant_b))
    assert r.status_code == 401


# ── Permisos por rol (§4, D7C-9) ─────────────────────────────────────────────


async def _staff(pg_admin_engine, pg_user_factory, tenant: uuid.UUID, permisos: list[str]):
    from app.domain.roles import Role  # noqa: PLC0415

    user = await pg_user_factory(tenant, f"s-{uuid.uuid4().hex[:8]}@example.com", Role.STAFF)
    async with pg_admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE permission_profiles SET permissions = :p WHERE id = "
                "(SELECT permission_profile_id FROM users WHERE id = :u)"
            ),
            {"p": permisos, "u": user},
        )
    return _cabecera(user, tenant)


async def test_los_permisos_en_ejecucion(http, dos, pg_admin_engine, pg_user_factory, pg_tenant_a):
    lv_a, cab_a, a, _, _, _ = dos
    operador = await _staff(pg_admin_engine, pg_user_factory, pg_tenant_a, ["JOBS_OPERAR"])
    cajero = await _staff(pg_admin_engine, pg_user_factory, pg_tenant_a, ["COBROS_REGISTRAR"])
    lector = await _staff(pg_admin_engine, pg_user_factory, pg_tenant_a, ["CLIENTES_VER"])
    reportes = await _staff(pg_admin_engine, pg_user_factory, pg_tenant_a, ["REPORTES_VER"])
    hoy = _hoy()
    rango = {"from": hoy, "to": hoy}

    for cab in (operador, cajero, lector, reportes):
        for url, cuerpo in (
            ("/v1/loyalty/promos", {}),
            (f"/v1/loyalty/promos/{a['promo']}/delete", None),
            ("/v1/loyalty/rewards", {"kind": "MONTO", "value": 1, "reason": "x"}),
            (f"/v1/loyalty/rewards/{a['vale']}/void", {"reason": "x"}),
            (
                f"/v1/customers/{lv_a.cliente}/loyalty/adjust",
                {"promo_id": a["promo"], "delta": 1, "reason": "x"},
            ),
        ):
            r = await http.post(url, json=cuerpo, headers={**cab, **_clave()})
            assert r.status_code == 403, (url, r.status_code)

    async def ver(cab, url, **kw) -> int:
        return (await http.get(url, headers=cab, **kw)).status_code

    codigo = {"params": {"code": a["codigo_vale"]}}
    assert await ver(operador, "/v1/loyalty/rewards/lookup", **codigo) == 403
    assert await ver(lector, "/v1/loyalty/rewards/lookup", **codigo) == 403
    assert await ver(cajero, "/v1/loyalty/rewards/lookup", **codigo) == 200
    for cab in (operador, cajero, reportes):
        assert await ver(cab, "/v1/loyalty/rewards") == 403
        assert await ver(cab, "/v1/loyalty/customers") == 403
        assert await ver(cab, f"/v1/customers/{lv_a.cliente}/loyalty") == 403
    assert await ver(reportes, "/v1/loyalty/summary", params=rango) == 200
    assert await ver(reportes, "/v1/loyalty/summary/jobs", params=rango) == 403
    assert await ver(lector, "/v1/loyalty/summary/jobs", params=rango) == 403

    # Cambiar un cliente ya puesto es del dueño: 403.
    r = await http.post(
        f"/v1/jobs/{a['abierto']}/customer",
        json=_ahora() | {"name": "Otro Demo", "reason": "x"},
        headers={**operador, **_clave()},
    )
    assert r.status_code == 403, r.text
    async with pg_admin_engine.connect() as conn:
        assert (
            await conn.scalar(text("SELECT count(*) FROM customers WHERE name = 'Otro Demo'")) == 0
        ), "el rechazo dejó un cliente creado"

    # Quitar el premio de un trabajo ya cobrado es del dueño.
    r = await http.post(
        f"/v1/jobs/{a['abierto']}/reward",
        json=_ahora() | {"reward_id": a["premio"]},
        headers={**cajero, **_clave()},
    )
    assert (r.status_code, r.json()["status"]) == (200, "COBRADO"), r.text
    r = await http.post(
        f"/v1/jobs/{a['abierto']}/reward/remove",
        json=_ahora() | {"reason": "x"},
        headers={**cajero, **_clave()},
    )
    assert r.status_code == 403, r.text


# ── SQL directo con el rol de la app: RLS, GRANT y FKs compuestas ────────────


async def _contexto(session, tenant: uuid.UUID) -> None:
    await session.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant)})


async def test_rls_y_grants_de_las_tablas_de_fidelidad(dos, fabrica, pg_tenant_a, pg_tenant_b):
    for tabla in TABLAS:
        async with fabrica() as s, s.begin():
            assert await s.scalar(text(f"SELECT count(*) FROM {tabla}")) == 0, tabla  # noqa: S608
        async with fabrica() as s, s.begin():
            await _contexto(s, pg_tenant_b)
            ajenas = text(f"SELECT count(*) FROM {tabla} WHERE tenant_id = :t")  # noqa: S608
            assert await s.scalar(ajenas, {"t": pg_tenant_a}) == 0, tabla
        prohibidas = [f"DELETE FROM {tabla}", f"TRUNCATE {tabla}"]
        if tabla == "loyalty_entries":
            prohibidas.append("UPDATE loyalty_entries SET delta = delta + 1")
        else:
            async with fabrica() as s, s.begin():
                await _contexto(s, pg_tenant_b)
                r = await s.execute(
                    text(f"UPDATE {tabla} SET tenant_id = tenant_id WHERE tenant_id = :t"),  # noqa: S608
                    {"t": pg_tenant_a},
                )
                assert r.rowcount == 0, tabla
            # Mudar una fila propia al negocio ajeno: WITH CHECK.
            with pytest.raises(DBAPIError, match="row-level security"):
                async with fabrica() as s, s.begin():
                    await _contexto(s, pg_tenant_b)
                    await s.execute(
                        text(f"UPDATE {tabla} SET tenant_id = :t"),  # noqa: S608
                        {"t": pg_tenant_a},
                    )
        for sql in prohibidas:
            with pytest.raises(DBAPIError, match="permission denied"):
                async with fabrica() as s, s.begin():
                    await _contexto(s, pg_tenant_b)
                    await s.execute(text(sql))


CRUCES = [
    ("loyalty_promo_versions", "promo_id", "loyalty_promos"),
    ("loyalty_promo_versions", "reward_service_id", "services"),
    ("loyalty_promo_periods", "promo_id", "loyalty_promos"),
    ("loyalty_cards", "promo_id", "loyalty_promos"),
    ("loyalty_cards", "version_id", "loyalty_promo_versions"),
    ("loyalty_cards", "customer_id", "customers"),
    ("loyalty_entries", "card_id", "loyalty_cards"),
    ("loyalty_entries", "job_id", "jobs"),
    ("loyalty_entries", "actor_user_id", "users"),
    ("rewards", "customer_id", "customers"),
    ("rewards", "promo_id", "loyalty_promos"),
    ("rewards", "card_id", "loyalty_cards"),
    ("rewards", "reward_service_id", "services"),
    ("rewards", "job_id", "jobs"),
    ("rewards", "actor_user_id", "users"),
]


async def test_insertar_con_el_tenant_o_el_padre_de_otro_negocio(
    dos, fabrica, pg_admin_engine, pg_tenant_a, pg_tenant_b
):
    for tabla, columna, padre in CRUCES:
        async with pg_admin_engine.connect() as conn:
            fila = await conn.scalar(
                text(f"SELECT row_to_json(t)::text FROM {tabla} t WHERE tenant_id = :t LIMIT 1"),  # noqa: S608
                {"t": pg_tenant_b},
            )
            ajeno = await conn.scalar(
                text(f"SELECT id FROM {padre} WHERE tenant_id = :t LIMIT 1"),  # noqa: S608
                {"t": pg_tenant_a},
            )
        base = json.loads(fila) | {"id": str(uuid.uuid4())}
        if tabla == "loyalty_promo_versions":
            base["number"] = 99
        if tabla == "loyalty_promo_periods":
            base["deactivated_at"] = base["activated_at"]
        if tabla == "rewards":
            base |= {"code": f"P-{uuid.uuid4().hex[:6]}", "status": "DISPONIBLE", "job_id": None}
            if columna == "job_id":
                base["status"] = "CANJEADO"
        insertar = text(
            f"INSERT INTO {tabla} SELECT * FROM "  # noqa: S608
            f"jsonb_populate_record(NULL::{tabla}, CAST(:j AS jsonb))"
        )
        with pytest.raises(DBAPIError, match="foreign key"):
            async with fabrica() as s, s.begin():
                await _contexto(s, pg_tenant_b)
                await s.execute(insertar, {"j": json.dumps(base | {columna: str(ajeno)})})
        with pytest.raises(DBAPIError, match="row-level security"):
            async with fabrica() as s, s.begin():
                await _contexto(s, pg_tenant_b)
                await s.execute(insertar, {"j": json.dumps(base | {"tenant_id": str(pg_tenant_a)})})
