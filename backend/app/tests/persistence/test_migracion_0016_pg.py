"""La migración 0016 sobre Postgres real (FASE-7C-CONTRATO §2).

Sube desde 0015, es idempotente, fuerza RLS en las tablas nuevas, deja `loyalty_entries`
append-only, corta por slug ocupado y la bajada corta si hay premios vivos. Sintético.
"""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.main import head_de_alembic
from app.tests.persistence.test_migracion_0005_pg import _alembic, _ejecutar, _version

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]

ANTERIOR = "0015_costos_f7b"
TABLAS = (
    "loyalty_promos",
    "loyalty_promo_versions",
    "loyalty_promo_periods",
    "loyalty_cards",
    "loyalty_entries",
    "rewards",
)


async def _existen(conn) -> set[str]:
    filas = await conn.execute(
        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename = ANY(:t)"),
        {"t": list(TABLAS)},
    )
    return {r[0] for r in filas}


async def test_subir_crea_las_tablas_con_rls_forzado_y_es_idempotente(pg_admin_engine):
    _alembic("downgrade", ANTERIOR)
    try:
        _alembic("upgrade", "head")
        _alembic("upgrade", "head")
        assert await _version(pg_admin_engine) == head_de_alembic()
        async with pg_admin_engine.connect() as conn:
            assert await _existen(conn) == set(TABLAS)
            for tabla in TABLAS:
                forzada = await conn.scalar(
                    text("SELECT relforcerowsecurity FROM pg_class WHERE relname = :t"),
                    {"t": tabla},
                )
                assert forzada is True, tabla
            tipos = [
                r[0]
                for r in await conn.execute(text("SELECT unnest(enum_range(NULL::job_event_type))"))
            ]
            assert {"REWARD_APPLIED", "REWARD_REMOVED", "CUSTOMER_ASSIGNED"} <= set(tipos)
    finally:
        _alembic("upgrade", "head")


async def _promo(pg_admin_engine, tenant) -> tuple[uuid.UUID, uuid.UUID]:
    promo, version = uuid.uuid4(), uuid.uuid4()
    await _ejecutar(
        pg_admin_engine,
        "INSERT INTO loyalty_promos (id, tenant_id, name, earn_type) "
        "VALUES (:i, :t, 'Demo', 'VISITAS')",
        i=promo,
        t=tenant,
    )
    await _ejecutar(
        pg_admin_engine,
        "INSERT INTO loyalty_promo_versions (id, tenant_id, promo_id, number, threshold, "
        "service_ids, reward_kind, reward_text) "
        "VALUES (:i, :t, :p, 1, 4, ARRAY[]::text[], 'TEXTO', 'Aromatizante')",
        i=version,
        t=tenant,
        p=promo,
    )
    return promo, version


async def test_los_movimientos_de_sellos_son_append_only(pg_admin_engine, pg_tenant_factory):
    tenant = await pg_tenant_factory("Lavadero Demo Sellos")
    promo, version = await _promo(pg_admin_engine, tenant)
    cliente, tarjeta, mov = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await _ejecutar(
        pg_admin_engine,
        "INSERT INTO customers (id, tenant_id, name) VALUES (:i, :t, 'Cliente Demo')",
        i=cliente,
        t=tenant,
    )
    await _ejecutar(
        pg_admin_engine,
        "INSERT INTO loyalty_cards (id, tenant_id, promo_id, version_id, customer_id, opened_on) "
        "VALUES (:i, :t, :p, :v, :c, current_date)",
        i=tarjeta,
        t=tenant,
        p=promo,
        v=version,
        c=cliente,
    )
    await _ejecutar(
        pg_admin_engine,
        "INSERT INTO loyalty_entries (id, tenant_id, card_id, delta, source, reason) "
        "VALUES (:i, :t, :c, 1, 'AJUSTE', 'carga inicial')",
        i=mov,
        t=tenant,
        c=tarjeta,
    )
    for sql in (
        "UPDATE loyalty_entries SET delta = 2 WHERE id = :i",
        "DELETE FROM loyalty_entries WHERE id = :i",
    ):
        with pytest.raises(DBAPIError, match="append-only"):
            await _ejecutar(pg_admin_engine, sql, i=mov)


async def test_la_guarda_de_slugs_corta_antes_de_tocar_nada(pg_admin_engine, pg_tenant_factory):
    _alembic("downgrade", ANTERIOR)
    try:
        tenant = await pg_tenant_factory("Lavadero Demo Slug")
        await _ejecutar(
            pg_admin_engine, "UPDATE tenants SET slug = 'fidelidad' WHERE id = :t", t=tenant
        )
        with pytest.raises(Exception, match="fidelidad"):
            _alembic("upgrade", "head")
        assert await _version(pg_admin_engine) == ANTERIOR
        async with pg_admin_engine.connect() as conn:
            assert await _existen(conn) == set()
    finally:
        await _ejecutar(
            pg_admin_engine,
            "UPDATE tenants SET slug = :s WHERE id = :t",
            s=f"demo-{tenant.hex[:8]}",
            t=tenant,
        )
        _alembic("upgrade", "head")


async def test_la_bajada_corta_si_hay_premios_vivos(pg_admin_engine, pg_tenant_factory):
    tenant = await pg_tenant_factory("Lavadero Demo Bajada")
    premio = uuid.uuid4()
    await _ejecutar(
        pg_admin_engine,
        "INSERT INTO rewards (id, tenant_id, code, origin, kind, reward_text, status, "
        "transferable, service_ids) "
        "VALUES (:i, :t, 'P-222222', 'MANUAL', 'TEXTO', 'Demo', 'DISPONIBLE', true, "
        "ARRAY[]::text[])",
        i=premio,
        t=tenant,
    )
    try:
        with pytest.raises(Exception, match="premios"):
            _alembic("downgrade", ANTERIOR)
        assert await _version(pg_admin_engine) == head_de_alembic()
    finally:
        await _ejecutar(
            pg_admin_engine,
            "UPDATE rewards SET voided_at = now(), void_reason = 'ERROR_DE_CARGA' WHERE id = :i",
            i=premio,
        )
        _alembic("upgrade", "head")
