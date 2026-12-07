"""La migración 0015 sobre datos reales (FASE-7B-CONTRATO §1).

Sube desde 0014 y deja las tablas, los tipos, las columnas del libro y el CHECK de origen; es
idempotente (A6); la guarda de slugs corta antes de tocar nada; la bajada **corta** si hay egresos
vivos y, sin ellos, deja el esquema como estaba. `finally` deja la base en el head. Sintético.
"""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.main import head_de_alembic
from app.tests.persistence.test_migracion_0005_pg import _alembic, _ejecutar, _version

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]

ANTERIOR = "0014_patente_canonica"
TABLAS = ("employees", "staff_payments", "expenses", "withdrawals")


async def _existen(conn, tablas) -> set[str]:
    filas = await conn.execute(
        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename = ANY(:t)"),
        {"t": list(tablas)},
    )
    return {r[0] for r in filas}


async def test_subir_crea_tablas_columnas_y_checks_y_es_idempotente(pg_admin_engine):
    _alembic("downgrade", ANTERIOR)
    try:
        _alembic("upgrade", "head")
        _alembic("upgrade", "head")  # idempotente
        assert await _version(pg_admin_engine) == head_de_alembic()
        async with pg_admin_engine.connect() as conn:
            assert await _existen(conn, TABLAS) == set(TABLAS)
            columnas = {
                r[0]
                for r in await conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name = 'cash_movements'"
                    )
                )
            }
            assert {"expense_id", "withdrawal_id", "staff_payment_id"} <= columnas
            valores = [
                r[0]
                for r in await conn.execute(
                    text("SELECT unnest(enum_range(NULL::cash_movement_kind))")
                )
            ]
            assert valores[-3:] == ["GASTO", "RETIRO", "PAGO_EMPLEADO"]
            for tabla in TABLAS:
                forzada = await conn.scalar(
                    text("SELECT relforcerowsecurity FROM pg_class WHERE relname = :t"),
                    {"t": tabla},
                )
                assert forzada is True, tabla
    finally:
        _alembic("upgrade", "head")


async def test_el_check_de_origen_rechaza_un_egreso_sin_su_origen(
    pg_admin_engine, pg_tenant_factory, pg_user_factory
):
    tenant = await pg_tenant_factory("Lavadero Demo Egresos")
    usuario = await pg_user_factory(tenant, f"egresos-{uuid.uuid4()}@example.com")
    medio = uuid.uuid4()
    await _ejecutar(
        pg_admin_engine,
        "INSERT INTO payment_methods (id, tenant_id, code, label, commission_bps, for_expense) "
        "VALUES (:i, :t, 'EFECTIVO', 'Efectivo', 0, true)",
        i=medio,
        t=tenant,
    )
    with pytest.raises(IntegrityError):  # un GASTO sin `expense_id`
        await _ejecutar(
            pg_admin_engine,
            "INSERT INTO cash_movements (id, tenant_id, direction, kind, amount_cents, "
            "payment_method_id, occurred_at, actor_user_id, idempotency_key) "
            "VALUES (:i, :t, 'SALIDA', 'GASTO', 100, :m, now(), :u, :k)",
            i=uuid.uuid4(),
            t=tenant,
            m=medio,
            u=usuario,
            k=f"k-{uuid.uuid4()}",
        )


async def test_la_guarda_de_slugs_corta_antes_de_tocar_nada(pg_admin_engine, pg_tenant_factory):
    _alembic("downgrade", ANTERIOR)
    try:
        tenant = await pg_tenant_factory("Lavadero Demo Slug")
        await _ejecutar(
            pg_admin_engine, "UPDATE tenants SET slug = 'gastos' WHERE id = :t", t=tenant
        )
        with pytest.raises(Exception, match="gastos"):
            _alembic("upgrade", "head")
        assert await _version(pg_admin_engine) == ANTERIOR
        async with pg_admin_engine.connect() as conn:
            assert await _existen(conn, TABLAS) == set()
    finally:
        await _ejecutar(
            pg_admin_engine,
            "UPDATE tenants SET slug = :s WHERE id = :t",
            s=f"demo-{tenant.hex[:8]}",
            t=tenant,
        )
        _alembic("upgrade", "head")


async def test_bajar_y_subir_de_nuevo_con_un_gasto_anulado_en_el_libro(
    pg_admin_engine, pg_tenant_factory, pg_user_factory
):
    tenant = await pg_tenant_factory("Lavadero Demo Bajada")
    usuario = await pg_user_factory(tenant, f"bajada-{uuid.uuid4()}@example.com")
    medio, gasto = uuid.uuid4(), uuid.uuid4()
    await _ejecutar(
        pg_admin_engine,
        "INSERT INTO payment_methods (id, tenant_id, code, label, commission_bps, for_expense) "
        "VALUES (:i, :t, 'EFECTIVO', 'Efectivo', 0, true)",
        i=medio,
        t=tenant,
    )
    await _ejecutar(
        pg_admin_engine,
        "INSERT INTO expenses (id, tenant_id, expense_date, category, amount_cents, "
        "payment_method_id, actor_user_id, idempotency_key, voided_at, void_reason) "
        "VALUES (:g, :t, current_date, 'Insumos', 100, :m, :u, :k, now(), 'ERROR_DE_CARGA')",
        g=gasto,
        t=tenant,
        m=medio,
        u=usuario,
        k=f"k-{uuid.uuid4()}",
    )
    await _ejecutar(
        pg_admin_engine,
        "INSERT INTO cash_movements (id, tenant_id, direction, kind, amount_cents, "
        "payment_method_id, occurred_at, actor_user_id, idempotency_key, expense_id, "
        "voided_at, void_reason) "
        "VALUES (:i, :t, 'SALIDA', 'GASTO', 100, :m, now(), :u, :k, :g, now(), 'ERROR_DE_CARGA')",
        i=uuid.uuid4(),
        t=tenant,
        m=medio,
        u=usuario,
        k=f"k-{uuid.uuid4()}",
        g=gasto,
    )
    try:
        _alembic("downgrade", ANTERIOR)
        _alembic("upgrade", "head")  # antes fallaba: el CHECK de origen veía un GASTO sin origen
        assert await _version(pg_admin_engine) == head_de_alembic()
    finally:
        _alembic("upgrade", "head")
