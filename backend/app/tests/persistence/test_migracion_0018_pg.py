"""La migración 0018 sobre Postgres real: idempotente, RLS forzado, funciones que dan solo ids."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.main import head_de_alembic
from app.tests.persistence.test_migracion_0005_pg import _alembic, _ejecutar, _version

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]

ANTERIOR = "0017_sorteos"
TABLAS = ("whatsapp_accounts", "customer_consents", "notifications")


async def _cuenta(engine, tenant: uuid.UUID, waba: str) -> None:
    await _ejecutar(
        engine,
        "INSERT INTO whatsapp_accounts (id, tenant_id, waba_id, phone_number_id, display_phone, "
        "verified_name, token_encrypted) VALUES (:i, :t, :w, :p, '+54 9 11 5555-0000', "
        "'Lavadero Demo', 'cifrado')",
        i=uuid.uuid4(),
        t=tenant,
        w=waba,
        p=f"pn-{waba}",
    )


async def _cliente(engine, tenant: uuid.UUID) -> uuid.UUID:
    cliente = uuid.uuid4()
    await _ejecutar(
        engine,
        "INSERT INTO customers (id, tenant_id, name) VALUES (:i, :t, 'Cliente Demo')",
        i=cliente,
        t=tenant,
    )
    return cliente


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


async def test_el_runtime_sin_tenant_no_lee_filas_pero_resuelve_ids(
    pg_admin_engine, pg_session_factory, pg_tenant_factory
):
    tenant = await pg_tenant_factory("Lavadero Demo Avisos")
    waba = f"waba-{uuid.uuid4().hex[:10]}"
    await _cuenta(pg_admin_engine, tenant, waba)
    cliente = await _cliente(pg_admin_engine, tenant)
    ahora = datetime.now(UTC)
    premio = uuid.uuid4()
    await _ejecutar(
        pg_admin_engine,
        "INSERT INTO rewards (id, tenant_id, code, origin, customer_id, kind, reward_text, "
        "status, transferable, service_ids) VALUES "
        "(:i, :t, :c, 'SORTEO', :cl, 'TEXTO', 'Demo', 'DISPONIBLE', false, ARRAY[]::text[])",
        i=premio,
        t=tenant,
        c=f"P-{premio.hex[:6]}",
        cl=cliente,
    )
    await _ejecutar(
        pg_admin_engine,
        "INSERT INTO notifications (id, tenant_id, customer_id, kind, reward_id, status, "
        "next_attempt_at) VALUES (:i, :t, :c, 'PREMIO', :r, 'PENDIENTE', :n)",
        i=uuid.uuid4(),
        t=tenant,
        c=cliente,
        r=premio,
        n=ahora,
    )

    async def pendientes(momento: datetime) -> list[uuid.UUID]:
        async with pg_session_factory() as session, session.begin():
            filas = await session.execute(
                text("SELECT * FROM notification_pending_tenants(:n)"), {"n": momento}
            )
            return list(filas.scalars())

    async with pg_session_factory() as session, session.begin():
        assert await session.scalar(text("SELECT count(*) FROM whatsapp_accounts")) == 0
        assert await session.scalar(text("SELECT count(*) FROM notifications")) == 0
        assert (
            await session.scalar(text("SELECT whatsapp_tenant_by_waba(:w)"), {"w": waba}) == tenant
        )
    assert tenant in await pendientes(ahora + timedelta(seconds=1))
    assert tenant not in await pendientes(ahora - timedelta(hours=1))
    # Una fila que quedó `ENVIANDO` más de 10 minutos también hay que ir a buscarla.
    await _ejecutar(
        pg_admin_engine,
        "UPDATE notifications SET status = 'ENVIANDO', locked_at = :n WHERE tenant_id = :t",
        n=ahora,
        t=tenant,
    )
    assert tenant not in await pendientes(ahora + timedelta(minutes=5))
    assert tenant in await pendientes(ahora + timedelta(minutes=11))


async def test_el_consentimiento_es_append_only_y_la_bajada_corta_si_hay(
    pg_admin_engine, pg_tenant_factory
):
    tenant = await pg_tenant_factory("Lavadero Demo Permisos")
    cliente = await _cliente(pg_admin_engine, tenant)
    await _ejecutar(
        pg_admin_engine,
        "INSERT INTO customer_consents (id, tenant_id, customer_id, granted, phone_e164, source) "
        "VALUES (:i, :t, :c, true, '+5491155550000', 'FICHA')",
        i=uuid.uuid4(),
        t=tenant,
        c=cliente,
    )
    with pytest.raises(DBAPIError, match="append-only"):
        await _ejecutar(
            pg_admin_engine,
            "UPDATE customer_consents SET granted = false WHERE tenant_id = :t",
            t=tenant,
        )
    try:
        with pytest.raises(Exception, match="consentimientos"):
            _alembic("downgrade", ANTERIOR)
        assert await _version(pg_admin_engine) == head_de_alembic()
    finally:
        _alembic("upgrade", "head")
