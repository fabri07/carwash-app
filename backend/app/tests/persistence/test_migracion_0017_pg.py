"""La migración 0017 sobre Postgres real: idempotente, RLS forzado y bajada segura."""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.main import head_de_alembic
from app.tests.persistence.test_migracion_0005_pg import _alembic, _ejecutar, _version

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]

ANTERIOR = "0016_fidelidad_f7c"
TABLAS = ("raffles", "raffle_entries")


async def test_subir_crea_las_tablas_con_rls_forzado_y_es_idempotente(pg_admin_engine):
    _alembic("downgrade", ANTERIOR)
    try:
        _alembic("upgrade", "head")
        _alembic("upgrade", "head")
        assert await _version(pg_admin_engine) == head_de_alembic()
        async with pg_admin_engine.connect() as conn:
            for tabla in TABLAS:
                forzada = await conn.scalar(
                    text("SELECT relforcerowsecurity FROM pg_class WHERE relname = :t"),
                    {"t": tabla},
                )
                assert forzada is True, tabla
    finally:
        _alembic("upgrade", "head")


async def test_las_entradas_son_append_only_y_la_bajada_corta_con_sorteos(
    pg_admin_engine, pg_tenant_factory
):
    tenant = await pg_tenant_factory("Lavadero Demo Sorteo")
    sorteo, cliente, premio, usuario = (uuid.uuid4() for _ in range(4))
    await _ejecutar(
        pg_admin_engine,
        "INSERT INTO users (id, tenant_id, email, password_hash, role) "
        "VALUES (:i, :t, :e, 'x', 'OWNER')",
        i=usuario,
        t=tenant,
        e=f"{usuario.hex[:10]}@demo.invalid",
    )
    await _ejecutar(
        pg_admin_engine,
        "INSERT INTO customers (id, tenant_id, name) VALUES (:i, :t, 'Cliente Demo')",
        i=cliente,
        t=tenant,
    )
    await _ejecutar(
        pg_admin_engine,
        "INSERT INTO rewards (id, tenant_id, code, origin, customer_id, kind, reward_text, "
        "status, transferable, service_ids) VALUES "
        "(:i, :t, 'P-333333', 'SORTEO', :c, 'TEXTO', 'Demo', 'ANULADO', false, ARRAY[]::text[])",
        i=premio,
        t=tenant,
        c=cliente,
    )
    await _ejecutar(
        pg_admin_engine,
        "INSERT INTO raffles (id, tenant_id, name, date_from, date_to, min_visits, reward_kind, "
        "reward_text, drawn_at, winner_customer_id, reward_id, actor_user_id) VALUES "
        "(:i, :t, 'Demo', '2026-09-01', '2026-09-30', 1, 'TEXTO', 'Demo', now(), :c, :p, :u)",
        i=sorteo,
        t=tenant,
        c=cliente,
        p=premio,
        u=usuario,
    )
    await _ejecutar(
        pg_admin_engine,
        "INSERT INTO raffle_entries (id, tenant_id, raffle_id, customer_id, visits) "
        "VALUES (:i, :t, :s, :c, 1)",
        i=uuid.uuid4(),
        t=tenant,
        s=sorteo,
        c=cliente,
    )
    with pytest.raises(DBAPIError, match="append-only"):
        await _ejecutar(
            pg_admin_engine,
            "UPDATE raffle_entries SET visits = 9 WHERE raffle_id = :s",
            s=sorteo,
        )
    try:
        with pytest.raises(Exception, match="sorteos"):
            _alembic("downgrade", ANTERIOR)
        assert await _version(pg_admin_engine) == head_de_alembic()
    finally:
        _alembic("upgrade", "head")
