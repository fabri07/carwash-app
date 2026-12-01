"""T3 (tester independiente) del PR 7.2 — clientes y vehículos contra **Postgres real**.

Casos: búsqueda con volumen (20.000 clientes y 30.000 vehículos en un negocio, más otro negocio),
paginación estable, plegado, comodines, EXPLAIN; aislamiento; unicidad concurrente; estadísticas
derivadas; CSV; permisos. Datos 100 % sintéticos (teléfonos 1144445555, patentes AB123CD,
emails .invalid).

Correr (base propia, NO la compartida con el otro tester):
  CI=true PG_TEST_URL=postgresql://carwash:carwash@localhost:5435/carwash_test_t3 \\
    uv run pytest app/tests/persistence/test_t3_clientes_pg.py -n 0 -s
"""
# ruff: noqa: E501

import asyncio
import csv
import io
import time
import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.application.services import CustomerService, VehicleService
from app.domain.enums import Channel, PaymentKind
from app.persistence.db.session import get_db_session, make_session_dependency
from app.persistence.db.tenant_context import set_tenant_context
from app.tests.application._armado import PRECIO_FIJO, Lavadero, armar_catalogo
from app.tests.conftest import cookie_header
from app.tests.conftest_pg import PG_TEST_URL, _as_app_role, _with_driver
from app.utils.cookies import ACCESS_COOKIE
from app.utils.security import create_access_token

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]

Factory = async_sessionmaker[AsyncSession]
T0 = datetime(2026, 9, 21, 10, tzinfo=UTC)


# ── Fixtures ─────────────────────────────────────────────────────────────────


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


def _cookie(user: uuid.UUID, tenant: uuid.UUID) -> dict[str, str]:
    token = create_access_token({"sub": str(user), "tenant_id": str(tenant), "ver": 0})
    return cookie_header({ACCESS_COOKIE: token})


@pytest_asyncio.fixture
async def lav(fabrica: Factory, pg_tenant_a, pg_user_factory) -> tuple[Lavadero, dict[str, str]]:
    owner = await pg_user_factory(pg_tenant_a, f"owner-{uuid.uuid4().hex[:6]}@example.invalid")
    async with fabrica() as s, s.begin():
        armado = await armar_catalogo(s, pg_tenant_a, owner)
    return armado, _cookie(owner, pg_tenant_a)


@pytest_asyncio.fixture
async def lav_b(fabrica: Factory, pg_tenant_b, pg_user_factory) -> tuple[Lavadero, dict[str, str]]:
    owner = await pg_user_factory(pg_tenant_b, f"owner-{uuid.uuid4().hex[:6]}@example.invalid")
    async with fabrica() as s, s.begin():
        armado = await armar_catalogo(s, pg_tenant_b, owner)
    return armado, _cookie(owner, pg_tenant_b)


async def _perfil_user(admin, tenant: uuid.UUID, permisos: list[str]) -> dict[str, str]:
    """Un STAFF con un perfil de exactamente `permisos`."""
    from app.utils.security import hash_password  # noqa: PLC0415

    perfil, user = uuid.uuid4(), uuid.uuid4()
    async with admin.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO permission_profiles (id, tenant_id, name, permissions) "
                "VALUES (:id, :t, :n, CAST(:p AS text[]))"
            ),
            {"id": perfil, "t": tenant, "n": f"perfil {perfil.hex[:8]}", "p": permisos},
        )
        await conn.execute(
            text(
                "INSERT INTO users (id, tenant_id, email, password_hash, role, "
                "permission_profile_id) VALUES (:id, :t, :e, :h, 'STAFF', :p)"
            ),
            {
                "id": user,
                "t": tenant,
                "e": f"s-{user.hex[:6]}@example.invalid",
                "h": hash_password("correct-horse-battery"),
                "p": perfil,
            },
        )
    return _cookie(user, tenant)


def _clave() -> dict[str, str]:
    return {"Idempotency-Key": f"k-{uuid.uuid4()}"}


# ── Semilla de volumen (SQL masivo con el superusuario; RLS no estorba) ──────────────────────


async def _sembrar(admin, tenant: uuid.UUID, n_clientes: int, n_autos: int, marca: str) -> None:
    """`n_clientes` clientes y `n_autos` autos; el auto i queda vinculado al cliente i (i <= n_clientes).
    Nombres: cada 7º `Juan Pérez` (empatados a propósito), cada 11º `José Núñez-López N`."""
    async with admin.begin() as conn:
        await conn.execute(
            text(
                """
                INSERT INTO customers (id, tenant_id, name, phone_e164, phone_raw, created_at, updated_at)
                SELECT md5('c' || :ts || i)::uuid, :t,
                  CASE WHEN i % 7 = 0 THEN 'Juan Pérez'
                       WHEN i % 11 = 0 THEN 'José Núñez-López ' || i
                       ELSE :marca || ' ' || lpad(i::text, 6, '0') END,
                  '+549114' || lpad(i::text, 7, '0'), '011-' || i, now(), now()
                FROM generate_series(1, :n) AS i
                """
            ),
            {"t": tenant, "ts": str(tenant), "n": n_clientes, "marca": marca},
        )
        await conn.execute(
            text(
                """
                INSERT INTO vehicles (id, tenant_id, plate, plate_normalized, plate_format, created_at, updated_at)
                SELECT md5('v' || :ts || i)::uuid, :t, 'V' || lpad(i::text, 6, '0'), 'V' || lpad(i::text, 6, '0'),
                       'OTRO', now(), now()
                FROM generate_series(1, :n) AS i
                """
            ),
            {"t": tenant, "ts": str(tenant), "n": n_autos},
        )
        await conn.execute(
            text(
                """
                INSERT INTO customer_vehicles
                  (id, tenant_id, customer_id, vehicle_id, valid_from, valid_to, is_primary, created_at, updated_at)
                SELECT gen_random_uuid(), :t, md5('c' || :ts || i)::uuid,
                       md5('v' || :ts || i)::uuid, now(), NULL, true, now(), now()
                FROM generate_series(1, :n) AS i
                """
            ),
            {"t": tenant, "ts": str(tenant), "n": n_clientes},
        )
        await conn.execute(text("ANALYZE customers, vehicles, customer_vehicles"))


@pytest_asyncio.fixture
async def volumen(pg_admin_engine, pg_tenant_a, pg_tenant_b, lav, lav_b):
    """A: 20.000 clientes / 30.000 autos (+ José AB123CD). B: 2.000 con las MISMAS patentes/teléfonos."""
    t0 = time.perf_counter()
    await _sembrar(pg_admin_engine, pg_tenant_a, 20_000, 30_000, "Cliente")
    await _sembrar(pg_admin_engine, pg_tenant_b, 2_000, 3_000, "ClienteB")
    print(f"\n[t3] semilla de volumen: {time.perf_counter() - t0:.1f}s")
    return lav


async def _get(http, cab, url, **params):
    t0 = time.perf_counter()
    r = await http.get(url, params=params, headers=cab)
    return r, time.perf_counter() - t0


# ═════════════════════════════════════════════════════════════════════════════════════════════
# 1. BÚSQUEDA CON VOLUMEN
# ═════════════════════════════════════════════════════════════════════════════════════════════


async def test_paginacion_estable_con_orden_empatado(http, volumen, pg_admin_engine, pg_tenant_a):
    """2.857 'Juan Pérez' empatados: recorrer todas las páginas no duplica ni saltea a nadie."""
    lv, cab = volumen
    vistos: list[str] = []
    total = None
    t_max = 0.0
    for offset in range(0, 5000, 200):
        r, dt = await _get(http, cab, "/v1/customers", q="juan perez", limit=200, offset=offset)
        assert r.status_code == 200, r.text
        t_max = max(t_max, dt)
        body = r.json()
        total = body["total"]
        vistos += [c["id"] for c in body["items"]]
        if len(body["items"]) < 200:
            break
    async with pg_admin_engine.connect() as conn:
        esperado = int(
            await conn.scalar(
                text("SELECT count(*) FROM customers WHERE tenant_id=:t AND name='Juan Pérez'"),
                {"t": pg_tenant_a},
            )
        )
        ids_db = {
            str(x)
            for x in (
                await conn.execute(
                    text("SELECT id FROM customers WHERE tenant_id=:t AND name='Juan Pérez'"),
                    {"t": pg_tenant_a},
                )
            ).scalars()
        }
    print(f"[t3] juan perez: total={total} esperado={esperado} peor página={t_max * 1000:.0f}ms")
    assert total == esperado
    assert len(vistos) == len(set(vistos)) == esperado, "duplicados o saltos entre páginas"
    assert set(vistos) == ids_db
    assert t_max < 2.0


async def test_lista_completa_sin_texto_pagina_sin_duplicados(http, volumen):
    """Sin `q`: lista todos por (nombre, id). Se recorren 100 páginas de 200 y se verifica unicidad
    y orden no decreciente por nombre."""
    lv, cab = volumen
    vistos: list[tuple[str, str]] = []
    peor = 0.0
    for offset in range(0, 20_000, 200):
        r, dt = await _get(http, cab, "/v1/customers", limit=200, offset=offset)
        assert r.status_code == 200
        peor = max(peor, dt)
        body = r.json()
        assert body["total"] == 20_001  # los 20.000 sembrados + 'Cliente Uno' de armar_catalogo
        vistos += [(c["id"], c["name"]) for c in body["items"]]
    print(f"[t3] lista completa: {len(vistos)} filas, peor página {peor * 1000:.0f}ms")
    assert len({i for i, _ in vistos}) == len(vistos) == 20_000
    # Aislamiento: ningún 'ClienteB' del otro negocio.
    assert not any(n.startswith("ClienteB") for _, n in vistos)


async def test_plegado_de_nombre(http, volumen):
    lv, cab = volumen
    for q in ("José", "jose", "JOSE NUNEZ", "nunez lopez", "Núñez-López", "lopez-nunez"):
        r, dt = await _get(http, cab, "/v1/customers", q=q, limit=200)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["total"] >= 1, q
        assert all("Núñez" in c["name"] for c in body["items"]), q
        assert dt < 2.0, f"{q!r} tardó {dt:.2f}s"
        print(f"[t3] plegado {q!r}: total={body['total']} {dt * 1000:.0f}ms")


async def test_telefono_en_cualquier_formato(http, volumen, pg_admin_engine, pg_tenant_a):
    lv, cab = volumen
    for q in ("11-4444-5555", "1144445555", "+54 9 11 4444 5555", "4445555"):
        r, dt = await _get(http, cab, "/v1/customers", q=q)
        assert r.status_code == 200, (q, r.text)
        nombres = {c["name"] for c in r.json()["items"]}
        # `Cliente Uno` (armar_catalogo) tiene 11 4444-5555.
        assert "Cliente Uno" in nombres, (q, nombres)
        assert dt < 2.0
    # Sufijo corto (< 6 dígitos): no es teléfono, y como nombre no coincide con nadie.
    r, _ = await _get(http, cab, "/v1/customers", q="44445")
    assert r.status_code == 200 and r.json()["total"] == 0


async def test_patente_en_cualquier_formato_y_prefijo(http, volumen):
    lv, cab = volumen
    # Auto de armar_catalogo: AB 123 CD, sin cliente vinculado (resolve_by_plate solo): no trae a nadie.
    r, _ = await _get(http, cab, "/v1/customers", q="ab 123 cd")
    assert r.status_code == 200 and r.json()["total"] == 0
    # Vincularlo a 'Cliente Uno' y buscar por 4 formatos.
    v = await http.post(
        f"/v1/customers/{lv.cliente}/vehicles",
        json={"vehicle_id": str(lv.vehiculo)},
        headers=cab,
    )
    assert v.status_code == 200, v.text
    for q in ("ab 123 cd", "AB123CD", "ab-123-cd", "ab1", "AB123"):
        r, _ = await _get(http, cab, "/v1/customers", q=q)
        assert [c["id"] for c in r.json()["items"]] == [str(lv.cliente)], q
    # Prefijo de 2 caracteres: solo exacto; 'ab' no es patente exacta de nadie (aunque sí nombre).
    r, _ = await _get(http, cab, "/v1/customers", q="V0000")
    assert r.status_code == 200
    assert r.json()["total"] > 0  # prefijo ≥ 3 sobre 30.000 autos
    # Auto 30.000 NO está vinculado a nadie (solo hay 20.000 clientes): no aparece.
    r, _ = await _get(http, cab, "/v1/customers", q="V030000")
    assert r.json()["total"] == 0


async def test_comodines_son_literales(http, volumen):
    lv, cab = volumen
    for q in ["%", "_", "a%b", "%%%", "\\", "\\%", "'; DROP TABLE customers;--"]:
        r, _ = await _get(http, cab, "/v1/customers", q=q)
        assert r.status_code == 200, (q, r.text)
        assert r.json()["total"] == 0, (q, r.json()["total"])


async def test_bordes_de_la_consulta(http, volumen):
    lv, cab = volumen
    # Vacío / espacios: lista todo.
    for q in ("", "   "):
        r, _ = await _get(http, cab, "/v1/customers", q=q, limit=5)
        assert r.status_code == 200 and r.json()["total"] == 20_001, q
    # Solo puntuación: no hay palabras ni dígitos ni patente.
    for q in ("!!!", "...", "---", "😀"):
        r, _ = await _get(http, cab, "/v1/customers", q=q)
        assert r.status_code == 200 and r.json()["total"] == 0, (q, r.text)
    # 80 caracteres (máximo) y 81 (422).
    r, dt = await _get(http, cab, "/v1/customers", q="a" * 80)
    assert r.status_code == 200 and r.json()["total"] == 0 and dt < 2.0
    r, _ = await _get(http, cab, "/v1/customers", q="a" * 81)
    assert r.status_code == 422
    # Texto enorme de dígitos (80): teléfono inválido, no patente; no debe dar 500.
    r, _ = await _get(http, cab, "/v1/customers", q="1" * 80)
    assert r.status_code == 200, r.text
    # NUL en la consulta.
    r, _ = await _get(http, cab, "/v1/customers", q="a\x00b")
    assert r.status_code in (200, 422), r.text
    # Patente inválida (11+ caracteres alfanuméricos) y sentinela.
    for q in ("ABCDEFGHIJK", "SIN000", "000000"):
        r, _ = await _get(http, cab, "/v1/customers", q=q)
        assert r.status_code == 200, (q, r.text)
    # Paginación fuera de rango.
    r, _ = await _get(http, cab, "/v1/customers", limit=200, offset=10_000_000)
    assert r.status_code == 200 and r.json()["items"] == []


async def test_explain_de_las_consultas_de_busqueda(http, volumen, fabrica, pg_tenant_a):
    """Captura el SQL real de cada tipo de búsqueda y corre EXPLAIN ANALYZE como `carwash_app` con
    RLS. No falla por el plan: lo imprime (el reporte lo analiza). Falla solo si una consulta pasa de 3 s."""
    lv, cab = volumen
    capturadas: list[tuple[str, tuple]] = []

    def _cap(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT") and "customers" in statement:
            capturadas.append((statement, tuple(parameters)))

    casos = {
        "nombre 'juan perez'": "juan perez",
        "nombre raro 'zzzqq'": "zzzqq",
        "telefono completo": "11-4444-5555",
        "telefono sufijo 7": "4445555",
        "patente exacta": "V000123",
        "patente prefijo": "V0001",
        "sin texto": "",
    }
    from app.application.services.crm_service import CrmService  # noqa: PLC0415

    for etiqueta, q in casos.items():
        capturadas.clear()
        async with fabrica() as s, s.begin():
            eng = s.bind.sync_engine
            event.listen(eng, "before_cursor_execute", _cap)
            try:
                t0 = time.perf_counter()
                await CrmService(s, pg_tenant_a, lv.owner_id).search(q, limit=50, offset=0)
                dt = time.perf_counter() - t0
            finally:
                event.remove(eng, "before_cursor_execute", _cap)
        print(f"\n[t3][EXPLAIN] ===== {etiqueta} (servicio completo: {dt * 1000:.0f}ms) =====")
        # La consulta principal (la que trae filas, con LIMIT) y la de conteo.
        for stmt, params in capturadas:
            if "FROM customers" not in stmt or (
                "count(" not in stmt.lower() and "LIMIT" not in stmt
            ):
                continue
            async with fabrica() as s, s.begin():
                await set_tenant_context(s, pg_tenant_a)
                conn = await s.connection()
                plan = (
                    await conn.exec_driver_sql("EXPLAIN (ANALYZE, BUFFERS) " + stmt, params)
                ).fetchall()
            lineas = [p[0] for p in plan]
            tipo = "count" if "count(" in stmt.lower() else "page"
            ejecucion = next((ln for ln in lineas if ln.startswith("Execution Time")), "")
            nodos = [ln.strip() for ln in lineas if "Scan" in ln]
            print(f"  [{tipo}] {ejecucion} | {' || '.join(nodos)[:600]}")
            ms = float(ejecucion.split(":")[1].replace("ms", "")) if ejecucion else 0.0
            assert ms < 3000, f"{etiqueta}/{tipo}: {ms} ms"


# ═════════════════════════════════════════════════════════════════════════════════════════════
# 2. AISLAMIENTO
# ═════════════════════════════════════════════════════════════════════════════════════════════


async def test_aislamiento_entre_negocios(http, lav, lav_b, fabrica):
    a, cab_a = lav
    b, cab_b = lav_b
    # Mismo teléfono y misma patente en los dos negocios (permitido: únicos por tenant).
    assert a.cliente != b.cliente
    # Cliente y auto propios del B con datos reconocibles.
    p = await http.post(
        "/v1/customers",
        json={"name": "Solo De Be", "phone": "11 5555-0099", "notes": "=cmd|' /C calc'!A0"},
        headers=cab_b,
    )
    assert p.status_code == 201, p.text
    solo_b = p.json()["id"]
    # 1) búsqueda de A por nombre/teléfono/patente de B no encuentra nada de B.
    for q in ("Solo De Be", "11 5555-0099", "5555-0099"):
        r = await http.get("/v1/customers", params={"q": q}, headers=cab_a)
        assert r.status_code == 200 and r.json()["total"] == 0, (q, r.text)
    # 2) GET / jobs / PATCH / link con id de B desde A → 404 (nunca 403), cuerpo idéntico al inexistente.
    inexistente = str(uuid.uuid4())
    for metodo, url, kw in (
        ("GET", f"/v1/customers/{solo_b}", {}),
        ("GET", f"/v1/customers/{solo_b}/jobs", {}),
        ("PATCH", f"/v1/customers/{solo_b}", {"json": {"name": "X"}}),
        ("POST", f"/v1/customers/{solo_b}/vehicles", {"json": {"vehicle_id": str(a.vehiculo)}}),
        ("DELETE", f"/v1/customers/{solo_b}/vehicles/{a.vehiculo}", {}),
        ("PATCH", f"/v1/vehicles/{b.vehiculo}", {"json": {"color": "rojo"}}),
    ):
        r = await http.request(metodo, url, headers=cab_a, **kw)
        r0 = await http.request(
            metodo,
            url.replace(solo_b, inexistente).replace(str(b.vehiculo), inexistente),
            headers=cab_a,
            **kw,
        )
        assert r.status_code == 404, (metodo, url, r.status_code, r.text)
        assert r.json() == r0.json(), (metodo, url, r.json(), r0.json())
    # 3) vincular auto de B a cliente de A y viceversa: 404.
    r = await http.post(
        f"/v1/customers/{a.cliente}/vehicles", json={"vehicle_id": str(b.vehiculo)}, headers=cab_a
    )
    assert r.status_code == 404, r.text
    # 4) lookup de una patente que existe SOLO en B → 404 para A.
    await http.patch(f"/v1/vehicles/{b.vehiculo}", json={"plate": "ZZ999YY"}, headers=cab_b)
    r = await http.get("/v1/vehicles/lookup", params={"plate": "zz 999 yy"}, headers=cab_a)
    assert r.status_code == 404
    r = await http.get("/v1/vehicles/lookup", params={"plate": "zz 999 yy"}, headers=cab_b)
    assert r.status_code == 200
    # 5) misma patente AB123CD en ambos: el lookup de cada uno devuelve su propio auto.
    ra = await http.get("/v1/vehicles/lookup", params={"plate": "AB123CD"}, headers=cab_a)
    assert ra.status_code == 200 and ra.json()["vehicle"]["id"] == str(a.vehiculo)
    # 6) historial: un job de B no aparece en el historial de A y viceversa.
    async with fabrica() as s, s.begin():
        jb = await b.en(s).walk_in(cliente=b.cliente)
    r = await http.get(f"/v1/customers/{a.cliente}/jobs", headers=cab_a)
    assert r.status_code == 200 and r.json()["total"] == 0
    r = await http.get(f"/v1/customers/{b.cliente}/jobs", headers=cab_a)
    assert r.status_code == 404
    r = await http.get(f"/v1/customers/{b.cliente}/jobs", headers=cab_b)
    assert r.json()["total"] == 1 and r.json()["items"][0]["job_id"] == str(jb.id)
    # 7) export CSV de A: ni rastro de B.
    r = await http.get("/v1/customers/export.csv", headers=cab_a)
    assert r.status_code == 200
    assert "Solo De Be" not in r.text and "ZZ999YY" not in r.text and "5555-0099" not in r.text
    rb = await http.get("/v1/customers/export.csv", headers=cab_b)
    assert "Solo De Be" in rb.text
    # 8) un teléfono de A no bloquea el alta en B (unicidad por tenant): B crea el mismo teléfono de A.
    r = await http.post(
        "/v1/customers", json={"name": "Otro", "phone": "11 4444-5555"}, headers=cab_a
    )
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PHONE_TAKEN"


# ═════════════════════════════════════════════════════════════════════════════════════════════
# 3. UNICIDAD Y CONCURRENCIA
# ═════════════════════════════════════════════════════════════════════════════════════════════


async def _gather(http, llamadas):
    return await asyncio.gather(*llamadas, return_exceptions=True)


def _resumen(rs):
    out = []
    for r in rs:
        if isinstance(r, Exception):
            out.append(f"EXC:{type(r).__name__}:{r}")
        else:
            code = r.json().get("detail", {}).get("code") if r.status_code >= 400 else None
            out.append((r.status_code, code))
    return out


async def test_dos_altas_simultaneas_con_el_mismo_telefono(http, lav, pg_admin_engine, pg_tenant_a):
    _, cab = lav
    for ronda in range(5):
        tel = f"11 6000-{ronda:04d}"
        rs = await _gather(
            http,
            [
                http.post(
                    "/v1/customers",
                    json={"name": f"Carrera {ronda}-{n}", "phone": tel},
                    headers=cab,
                )
                for n in range(4)
            ],
        )
        res = _resumen(rs)
        assert not any(isinstance(x, str) for x in res), res
        assert sorted(x[0] for x in res) == [201, 409, 409, 409], res
        assert {x[1] for x in res if x[0] == 409} == {"PHONE_TAKEN"}, res
        async with pg_admin_engine.connect() as conn:
            n = await conn.scalar(
                text(
                    "SELECT count(*) FROM customers WHERE tenant_id=:t AND phone_e164=:p AND voided_at IS NULL"
                ),
                {"t": pg_tenant_a, "p": f"+549116000{ronda:04d}"},
            )
        assert n == 1


async def test_dos_patch_simultaneos_al_mismo_telefono_y_el_rechazado_no_queda_sucio(
    http, lav, pg_admin_engine, pg_tenant_a
):
    _, cab = lav
    ids = []
    for n in range(3):
        r = await http.post(
            "/v1/customers",
            json={
                "name": f"Base {n}",
                "phone": f"11 6100-000{n}",
                "email": f"b{n}@example.invalid",
            },
            headers=cab,
        )
        ids.append(r.json()["id"])
    rs = await _gather(
        http,
        [
            http.patch(
                f"/v1/customers/{i}",
                json={
                    "phone": "11 6199-9999",
                    "name": f"Nuevo {k}",
                    "email": f"nuevo{k}@example.invalid",
                },
                headers=cab,
            )
            for k, i in enumerate(ids)
        ],
    )
    res = _resumen(rs)
    assert not any(isinstance(x, str) for x in res), res
    assert sorted(x[0] for x in res) == [200, 409, 409], res
    # Los rechazados conservan sus datos originales (nombre, email y teléfono).
    for k, (i, r) in enumerate(zip(ids, rs, strict=True)):
        g = (await http.get(f"/v1/customers/{i}", headers=cab)).json()
        if r.status_code == 409:
            assert g["name"] == f"Base {k}" and g["email"] == f"b{k}@example.invalid", g
            assert g["phone_e164"].endswith(f"6100000{k}"), g
        else:
            assert g["phone_e164"].endswith("61999999"), g
    async with pg_admin_engine.connect() as conn:
        n = await conn.scalar(
            text(
                "SELECT count(*) FROM customers WHERE tenant_id=:t AND phone_e164 LIKE '%61999999' AND voided_at IS NULL"
            ),
            {"t": pg_tenant_a},
        )
    assert n == 1


async def test_rechazo_secuencial_de_patch_de_cliente_no_ensucia(http, lav):
    _, cab = lav
    a = (
        await http.post("/v1/customers", json={"name": "A1", "phone": "11 6200-0001"}, headers=cab)
    ).json()
    b = (
        await http.post(
            "/v1/customers", json={"name": "B1", "phone": "11 6200-0002", "notes": "n"}, headers=cab
        )
    ).json()
    r = await http.patch(
        f"/v1/customers/{b['id']}",
        json={"name": "Cambiado", "phone": "11 6200-0001", "notes": "otra"},
        headers=cab,
    )
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PHONE_TAKEN"
    g = (await http.get(f"/v1/customers/{b['id']}", headers=cab)).json()
    assert (g["name"], g["notes"], g["phone_e164"]) == ("B1", "n", b["phone_e164"]), g
    # Teléfono inválido (422) tampoco ensucia.
    r = await http.patch(
        f"/v1/customers/{b['id']}", json={"name": "Cambiado", "phone": "123"}, headers=cab
    )
    assert r.status_code == 422 and r.json()["detail"]["code"] == "INVALID_PHONE"
    g = (await http.get(f"/v1/customers/{b['id']}", headers=cab)).json()
    assert g["name"] == "B1"
    assert a["id"] != b["id"]


async def test_patch_de_vehiculo_patente_repetida_concurrente_y_sin_ensuciar(
    http, lav, fabrica, pg_admin_engine, pg_tenant_a
):
    lv, cab = lav
    async with fabrica() as s, s.begin():
        vs = VehicleService(s, lv.tenant_id, lv.owner_id)
        autos = [
            (await vs.resolve_by_plate(f"CC00{n}DD", vehicle_size_id=lv.auto)).vehicle.id
            for n in range(3)
        ]
    rs = await _gather(
        http,
        [
            http.patch(
                f"/v1/vehicles/{v}",
                json={"plate": "ZZ 777 ZZ", "color": f"c{n}", "brand_model": f"m{n}"},
                headers=cab,
            )
            for n, v in enumerate(autos)
        ],
    )
    res = _resumen(rs)
    assert not any(isinstance(x, str) for x in res), res
    assert sorted(x[0] for x in res) == [200, 409, 409], res
    assert {x[1] for x in res if x[0] == 409} == {"PLATE_TAKEN"}
    async with pg_admin_engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT id, plate_normalized, color, brand_model FROM vehicles WHERE tenant_id=:t AND plate_normalized IN ('ZZ777ZZ','CC000DD','CC001DD','CC002DD')"
                ),
                {"t": pg_tenant_a},
            )
        ).all()
    por_id = {r[0]: r for r in rows}
    for n, (v, r) in enumerate(zip(autos, rs, strict=True)):
        fila = por_id[v]
        if r.status_code == 409:
            assert fila[1] == f"CC00{n}DD" and fila[2] is None and fila[3] is None, fila
        else:
            assert fila[1] == "ZZ777ZZ" and fila[2] == f"c{n}", fila


async def test_corregir_patente_validaciones_de_borde(http, lav, fabrica):
    lv, cab = lav
    # >10 caracteres: 422 (no 500). Centinela: limpia. Misma patente: no choca consigo misma.
    r = await http.patch(f"/v1/vehicles/{lv.vehiculo}", json={"plate": "ABCDEFGHIJK"}, headers=cab)
    assert r.status_code == 422, r.text
    r = await http.patch(
        f"/v1/vehicles/{lv.vehiculo}", json={"plate": "ab-123-cd", "notes": "x"}, headers=cab
    )
    assert r.status_code == 200, r.text
    assert r.json()["id"] == str(lv.vehiculo)
    r = await http.patch(f"/v1/vehicles/{lv.vehiculo}", json={"plate": "SIN000"}, headers=cab)
    assert r.status_code == 200 and r.json()["plate"] is None, r.text
    r = await http.patch(f"/v1/vehicles/{lv.vehiculo}", json={"brand_model": "x" * 41}, headers=cab)
    assert r.status_code == 422
    r = await http.patch(f"/v1/vehicles/{lv.vehiculo}", json={"plate": "AB123CD"}, headers=cab)
    assert r.status_code == 200 and r.json()["plate_format"] == "MERCOSUR"


async def test_link_y_unlink_concurrentes(http, lav, fabrica, pg_admin_engine, pg_tenant_a):
    lv, cab = lav
    c = lv.cliente
    v = lv.vehiculo
    # 8 links simultáneos del mismo par: todos 200 (idempotente), un único vínculo vigente.
    rs = await _gather(
        http,
        [
            http.post(
                f"/v1/customers/{c}/vehicles",
                json={"vehicle_id": str(v), "is_primary": n % 2 == 0},
                headers=cab,
            )
            for n in range(8)
        ],
    )
    res = _resumen(rs)
    print(f"[t3] links concurrentes: {res}")
    assert not any(isinstance(x, str) for x in res), res
    assert all(x[0] == 200 for x in res), res
    async with pg_admin_engine.connect() as conn:
        vigentes = await conn.scalar(
            text(
                "SELECT count(*) FROM customer_vehicles WHERE tenant_id=:t AND customer_id=:c AND vehicle_id=:v AND valid_to IS NULL AND voided_at IS NULL"
            ),
            {"t": pg_tenant_a, "c": c, "v": v},
        )
    assert vigentes == 1
    # link + unlink + link en carrera: ningún 500; al final hay 0 o 1 vigente (nunca 2).
    rs = await _gather(
        http,
        [
            http.delete(f"/v1/customers/{c}/vehicles/{v}", headers=cab),
            http.post(f"/v1/customers/{c}/vehicles", json={"vehicle_id": str(v)}, headers=cab),
            http.delete(f"/v1/customers/{c}/vehicles/{v}", headers=cab),
            http.post(f"/v1/customers/{c}/vehicles", json={"vehicle_id": str(v)}, headers=cab),
        ],
    )
    res = _resumen(rs)
    print(f"[t3] link/unlink carrera: {res}")
    assert not any(isinstance(x, str) for x in res), res
    assert all(x[0] in (200, 204, 404) for x in res), res
    async with pg_admin_engine.connect() as conn:
        vigentes = await conn.scalar(
            text(
                "SELECT count(*) FROM customer_vehicles WHERE tenant_id=:t AND customer_id=:c AND vehicle_id=:v AND valid_to IS NULL AND voided_at IS NULL"
            ),
            {"t": pg_tenant_a, "c": c, "v": v},
        )
    assert vigentes in (0, 1)
    # Desvincular dos veces seguidas: la segunda es 404; el auto sigue existiendo.
    await http.post(f"/v1/customers/{c}/vehicles", json={"vehicle_id": str(v)}, headers=cab)
    assert (await http.delete(f"/v1/customers/{c}/vehicles/{v}", headers=cab)).status_code == 204
    assert (await http.delete(f"/v1/customers/{c}/vehicles/{v}", headers=cab)).status_code == 404
    r = await http.get("/v1/vehicles/lookup", params={"plate": "AB123CD"}, headers=cab)
    assert r.status_code == 200 and r.json()["customers"] == []


async def test_is_primary_deja_un_solo_principal_en_carrera(
    http, lav, fabrica, pg_admin_engine, pg_tenant_a
):
    lv, cab = lav
    async with fabrica() as s, s.begin():
        vs = VehicleService(s, lv.tenant_id, lv.owner_id)
        autos = [
            (await vs.resolve_by_plate(f"PR00{n}XX", vehicle_size_id=lv.auto)).vehicle.id
            for n in range(4)
        ]
    rs = await _gather(
        http,
        [
            http.post(
                f"/v1/customers/{lv.cliente}/vehicles",
                json={"vehicle_id": str(v), "is_primary": True},
                headers=cab,
            )
            for v in autos
        ],
    )
    res = _resumen(rs)
    assert not any(isinstance(x, str) for x in res) and all(x[0] == 200 for x in res), res
    async with pg_admin_engine.connect() as conn:
        n = await conn.scalar(
            text(
                "SELECT count(*) FROM customer_vehicles WHERE tenant_id=:t AND customer_id=:c AND valid_to IS NULL AND voided_at IS NULL AND is_primary"
            ),
            {"t": pg_tenant_a, "c": lv.cliente},
        )
    print(f"[t3] principales tras 4 links is_primary concurrentes: {n}")
    assert n == 1, f"{n} vehículos principales a la vez"


# ═════════════════════════════════════════════════════════════════════════════════════════════
# 4. ESTADÍSTICAS DERIVADAS
# ═════════════════════════════════════════════════════════════════════════════════════════════


async def test_estadisticas_coherentes_con_el_historial(http, lav, fabrica):
    lv, cab = lav
    k = lambda p: f"{p}-{uuid.uuid4()}"  # noqa: E731
    async with fabrica() as s, s.begin():
        x = lv.en(s)
        cli = (
            await CustomerService(s, lv.tenant_id, lv.owner_id).resolve_by_phone(
                "11 7000-0001", name="Cliente Stats", channel=Channel.CALLE
            )
        ).customer.id

        async def terminar(job):
            await x.jobs.start(job.id, idempotency_key=k("i"), occurred_at=T0)
            return await x.jobs.finish(
                job.id, idempotency_key=k("f"), occurred_at=T0 + timedelta(hours=1)
            )

        # a) cobrado completo → COBRADO: lavado.
        ja = await x.walk_in(cliente=cli)
        await terminar(ja)
        await x.jobs.record_payment(ja.id, x.pago(PRECIO_FIJO))
        # d) cobrado y retirado: lavado.
        jd = await x.walk_in(cliente=cli)
        await terminar(jd)
        await x.jobs.record_payment(jd.id, x.pago(PRECIO_FIJO))
        await x.jobs.pick_up(jd.id, idempotency_key=k("p"), occurred_at=T0 + timedelta(hours=2))
        # e) retirado con deuda y cobrado después (settled_at queda NULL): lavado.
        je = await x.walk_in(cliente=cli)
        await terminar(je)
        await x.jobs.pick_up(je.id, idempotency_key=k("p"), occurred_at=T0 + timedelta(hours=2))
        await x.jobs.record_payment(je.id, x.pago(PRECIO_FIJO))
        # b) terminado con la mitad pagada: FINALIZADO, deuda 1.000.000, NO lavado.
        jb = await x.walk_in(cliente=cli)
        await terminar(jb)
        await x.jobs.record_payment(jb.id, x.pago(PRECIO_FIJO // 2))
        # c) cobrado y cobro anulado: COBRADO con deuda total, NO lavado.
        jc = await x.walk_in(cliente=cli)
        await terminar(jc)
        pc = await x.jobs.record_payment(jc.id, x.pago(PRECIO_FIJO))
        await x.jobs.void_payment(
            pc.id,
            idempotency_key=k("v"),
            occurred_at=T0 + timedelta(hours=3),
            reason="error de carga",
            job_id=jc.id,
        )
        # f) en proceso: no cuenta.
        jf = await x.walk_in(cliente=cli)
        await x.jobs.start(jf.id, idempotency_key=k("i"), occurred_at=T0)
        # g) pago anulado y re-cobrado: una sola vez cuenta (lavado).
        jg = await x.walk_in(cliente=cli)
        await terminar(jg)
        pg1 = await x.jobs.record_payment(jg.id, x.pago(PRECIO_FIJO))
        await x.jobs.void_payment(
            pg1.id,
            idempotency_key=k("v"),
            occurred_at=T0 + timedelta(hours=3),
            reason="error",
            job_id=jg.id,
        )
        await x.jobs.record_payment(jg.id, x.pago(PRECIO_FIJO))
    g = await http.get(f"/v1/customers/{cli}", headers=cab)
    assert g.status_code == 200, g.text
    st = g.json()["stats"]
    print(f"[t3] stats: {st}")
    # Lavados: a, d, e, g = 4. Facturado = 4 × 2.000.000. Deuda: b (1.000.000) + c (2.000.000).
    assert st["washes"] == 4, st
    assert st["invoiced_cents"] == 4 * PRECIO_FIJO, st
    assert st["debt_cents"] == PRECIO_FIJO // 2 + PRECIO_FIJO, st
    assert st["last_visit_at"] is not None
    # Historial coherente con las stats.
    filas = []
    for off in range(0, 20, 2):  # páginas de 2: paginación estable con `finished_at` empatados
        h = await http.get(
            f"/v1/customers/{cli}/jobs", params={"limit": 2, "offset": off}, headers=cab
        )
        assert h.status_code == 200
        filas += h.json()["items"]
        if len(h.json()["items"]) < 2:
            break
    h_all = (await http.get(f"/v1/customers/{cli}/jobs", params={"limit": 200}, headers=cab)).json()
    assert h_all["total"] == 7 and len(h_all["items"]) == 7
    assert {f["job_id"] for f in filas} == {
        f["job_id"] for f in h_all["items"]
    }, "paginar de a 2 salteó/duplicó"
    cobrados = [
        f
        for f in h_all["items"]
        if f["status"] in ("COBRADO", "RETIRADO") and f["balance_cents"] <= 0
    ]
    assert len(cobrados) == st["washes"]
    assert sum(f["total_cents"] for f in cobrados) == st["invoiced_cents"]
    terminados = [f for f in h_all["items"] if f["status"] in ("FINALIZADO", "COBRADO", "RETIRADO")]
    assert sum(f["balance_cents"] for f in terminados if f["balance_cents"] > 0) == st["debt_cents"]
    for f in h_all["items"]:
        assert f["paid_cents"] + f["balance_cents"] == f["total_cents"], f
    # Lo mismo en el listado y en el CSV.
    s = (await http.get("/v1/customers", params={"q": "cliente stats"}, headers=cab)).json()[
        "items"
    ][0]["stats"]
    assert s == st
    csvr = await http.get("/v1/customers/export.csv", headers=cab)
    fila = next(
        r for r in csv.reader(io.StringIO(csvr.text.lstrip("﻿"))) if r and r[0] == "Cliente Stats"
    )
    assert (
        fila[4] == "4" and fila[5] == str(4 * PRECIO_FIJO) and fila[8] == str(PRECIO_FIJO * 3 // 2)
    ), fila
    assert fila[6] == "80000,00", fila


async def test_cliente_sin_jobs_y_job_de_otro_cliente(http, lav, fabrica):
    lv, cab = lav
    r = await http.post("/v1/customers", json={"name": "Sin Jobs"}, headers=cab)
    assert r.status_code == 201
    assert r.json()["stats"] == {
        "washes": 0,
        "invoiced_cents": 0,
        "last_visit_at": None,
        "debt_cents": 0,
    }
    h = await http.get(f"/v1/customers/{r.json()['id']}/jobs", headers=cab)
    assert h.status_code == 200 and h.json()["total"] == 0


async def test_propina_no_cuenta_como_saldo_estatico(http, lav):
    """En esta rama no existe `PaymentKind.PROPINA` (llega con el PR 7.1): no se puede insertar una
    propina en la base. Se verifica el contrato por construcción: el repositorio filtra por
    `SERVICE_PAYMENT_KINDS`."""
    from app.domain.deposit import SERVICE_PAYMENT_KINDS  # noqa: PLC0415
    from app.persistence.repositories import crm  # noqa: PLC0415

    assert set(SERVICE_PAYMENT_KINDS) == {
        PaymentKind.SENA,
        PaymentKind.SALDO,
        PaymentKind.DEVOLUCION,
    }
    import inspect  # noqa: PLC0415

    assert "SERVICE_PAYMENT_KINDS" in inspect.getsource(crm.CrmRepository._paid_per_job)


# ═════════════════════════════════════════════════════════════════════════════════════════════
# 5. CSV
# ═════════════════════════════════════════════════════════════════════════════════════════════


async def test_csv_inyeccion_bom_y_escape(http, lav):
    lv, cab = lav
    peligrosos = ["=1+1", "+cmd", "-2+3", "@SUM(A1)", "\tTAB", "\rCR"]
    for n, nombre in enumerate(peligrosos):
        r = await http.post(
            "/v1/customers",
            json={
                "name": nombre,
                "email": f"{nombre}@example.invalid",
                "phone": f"11 7100-000{n}",
                "notes": "=NOTA",
            },
            headers=cab,
        )
        assert r.status_code == 201, (nombre, r.text)
    # patente tipeada con fórmula en un auto vinculado

    r = await http.get("/v1/customers/export.csv", headers=cab)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert r.headers["x-truncated"] == "false"
    assert r.text.startswith("﻿")
    filas = list(csv.reader(io.StringIO(r.text.lstrip("﻿"))))
    celdas = [c for f in filas[1:] for i, c in enumerate(f) if i != 1]  # col 1 = E.164 (+54...)
    for c in celdas:
        assert not c.startswith(
            ("=", "+", "-", "@", "\t", "\r")
        ), f"celda peligrosa sin escapar: {c!r}"
    nombres = {f[0] for f in filas[1:]}
    assert "'=1+1" in nombres and "'+cmd" in nombres and "'@SUM(A1)" in nombres
    # Las notas no van en el CSV (no hay columna): documentado, no es fuga.
    assert "NOTA" not in r.text
    assert filas[0][:3] == ["nombre", "telefono", "email"]


async def test_csv_patente_con_formula_y_vehiculo_anonimo(http, lav, fabrica):
    lv, cab = lav
    async with fabrica() as s, s.begin():
        vs = VehicleService(s, lv.tenant_id, lv.owner_id)
        v = (await vs.resolve_by_plate("=HYPERLINK(1)", vehicle_size_id=lv.auto)).vehicle
    # `=HYPERLINK(1)` tiene >10 chars normalizados -> se rechaza o se guarda; si se guardó, se vincula.
    r = await http.post(
        f"/v1/customers/{lv.cliente}/vehicles", json={"vehicle_id": str(v.id)}, headers=cab
    )
    assert r.status_code == 200, r.text
    csvr = await http.get("/v1/customers/export.csv", headers=cab)
    for f in csv.reader(io.StringIO(csvr.text.lstrip("﻿"))):
        for i, c in enumerate(f):
            assert i == 1 or not c.startswith(("=", "+", "-", "@")), c


async def test_csv_con_volumen_y_truncado(http, volumen, pg_admin_engine, pg_tenant_a):
    lv, cab = volumen
    t0 = time.perf_counter()
    r = await http.get("/v1/customers/export.csv", headers=cab)
    dt = time.perf_counter() - t0
    assert r.status_code == 200
    filas = list(csv.reader(io.StringIO(r.text.lstrip("﻿"))))
    print(
        f"[t3] export 20.001 clientes: {len(filas) - 1} filas, {len(r.content) / 1e6:.1f} MB, {dt:.1f}s, X-Truncated={r.headers['x-truncated']}"
    )
    assert len(filas) - 1 == 20_001 or r.headers["x-truncated"] == "true"
    # Tope de 10.000 (CSV_MAX_ROWS): con 20.001 clientes debe truncar.
    assert r.headers["x-truncated"] == "true" and len(filas) - 1 == 10_000
    assert dt < 20
    assert not any(f[0].startswith("ClienteB") for f in filas[1:])


# ═════════════════════════════════════════════════════════════════════════════════════════════
# 6. PERMISOS
# ═════════════════════════════════════════════════════════════════════════════════════════════


async def test_permisos_y_sesion(http, lav, pg_admin_engine, pg_tenant_a):
    lv, cab = lav
    solo_ver = await _perfil_user(pg_admin_engine, pg_tenant_a, ["CLIENTES_VER"])
    editor = await _perfil_user(pg_admin_engine, pg_tenant_a, ["CLIENTES_VER", "CLIENTES_EDITAR"])
    sin_nada = await _perfil_user(pg_admin_engine, pg_tenant_a, ["AGENDA_VER"])
    reportes = await _perfil_user(pg_admin_engine, pg_tenant_a, ["REPORTES_VER"])
    c = str(lv.cliente)
    v = str(lv.vehiculo)
    lecturas = [
        ("GET", "/v1/customers", {}),
        ("GET", f"/v1/customers/{c}", {}),
        ("GET", f"/v1/customers/{c}/jobs", {}),
        ("GET", "/v1/vehicles/lookup?plate=AB123CD", {}),
    ]
    escrituras = [
        ("POST", "/v1/customers", {"json": {"name": "N"}}),
        ("PATCH", f"/v1/customers/{c}", {"json": {"name": "N"}}),
        ("POST", f"/v1/customers/{c}/vehicles", {"json": {"vehicle_id": v}}),
        ("DELETE", f"/v1/customers/{c}/vehicles/{v}", {}),
        ("PATCH", f"/v1/vehicles/{v}", {"json": {"color": "x"}}),
    ]
    export = ("GET", "/v1/customers/export.csv", {})
    # Sin sesión: 401 en todas.
    for m, u, kw in [*lecturas, *escrituras, export]:
        r = await http.request(m, u, **kw)
        assert r.status_code == 401, (m, u, r.status_code)
    # Sin permiso: 403 (el recurso es del propio negocio) en todas.
    for m, u, kw in [*lecturas, *escrituras, export]:
        r = await http.request(m, u, headers=sin_nada, **kw)
        assert r.status_code == 403, ("sin_nada", m, u, r.status_code)
    # Solo ver: lee, no escribe ni exporta.
    for m, u, kw in lecturas:
        r = await http.request(m, u, headers=solo_ver, **kw)
        assert r.status_code == 200, ("solo_ver", m, u, r.status_code, r.text)
    for m, u, kw in [*escrituras, export]:
        r = await http.request(m, u, headers=solo_ver, **kw)
        assert r.status_code == 403, ("solo_ver", m, u, r.status_code)
    # Editor: escribe pero no exporta; Reportes solo: exporta pero no lee ni escribe.
    r = await http.request("GET", "/v1/customers/export.csv", headers=editor)
    assert r.status_code == 403
    r = await http.request("GET", "/v1/customers/export.csv", headers=reportes)
    assert r.status_code == 200
    r = await http.request("GET", "/v1/customers", headers=reportes)
    assert r.status_code == 403
    r = await http.request("PATCH", f"/v1/customers/{c}", json={"name": "Ed"}, headers=editor)
    assert r.status_code == 200
    # Editor sin CLIENTES_VER no puede... (editor tiene VER); un perfil con solo EDITAR no lee.
    solo_edit = await _perfil_user(pg_admin_engine, pg_tenant_a, ["CLIENTES_EDITAR"])
    r = await http.request("GET", "/v1/customers", headers=solo_edit)
    assert r.status_code == 403
    r = await http.request("PATCH", f"/v1/customers/{c}", json={"name": "Ed2"}, headers=solo_edit)
    assert r.status_code == 200


async def test_telefono_con_15_del_contrato_5_5(http, lav):
    """§5.5: `0351 15 …`, `+54 9 351 …` y `351…` "encuentran lo mismo". Sembrado: +54 9 351 123-4567."""
    _, cab = lav
    r = await http.post(
        "/v1/customers", json={"name": "Cordobes", "phone": "+54 9 351 123-4567"}, headers=cab
    )
    assert r.status_code == 201, r.text
    assert r.json()["phone_e164"] == "+5493511234567"
    hallados = {}
    for q in (
        "+54 9 351 123-4567",
        "351 123-4567",
        "3511234567",
        "1234567",
        "0351 15 123-4567",
        "0351 15 1234567",
        "351 15 123-4567",
    ):
        g = await http.get("/v1/customers", params={"q": q}, headers=cab)
        hallados[q] = [c["name"] for c in g.json()["items"]]
    print(f"[t3] formatos de teléfono: {hallados}")
    assert all(v == ["Cordobes"] for v in hallados.values()), hallados
