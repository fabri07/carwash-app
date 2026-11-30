"""La migración 0012 sobre datos reales — FASE-7-CONTRATO §2.

- subir desde 0011: los tipos aceptan `PROPINA`, existe `cash_closings` con `FORCE ROW LEVEL
  SECURITY` y los permisos del rol de runtime (sin `DELETE`), y subir dos veces no falla (A6);
- el CHECK `propina_con_job` existe y una propina con job entra;
- `cash_closings` rechaza importes negativos, una diferencia incoherente y un segundo cierre vivo
  del mismo día y medio (pero deja cargar otro tras anular el primero);
- el downgrade corta, diciendo por qué, si hay una propina o un cierre vivos, y baja limpio si no.

`finally` deja la base en el head para los tests que siguen (corren en serie, `-n 0`).
Datos sintéticos.
"""

import uuid
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.domain.enums import CashMovementKind, PaymentKind
from app.main import head_de_alembic
from app.tests.conftest_pg import migrate_head, owner_url
from app.tests.persistence.test_migracion_0005_pg import _alembic, _ejecutar, _version
from app.tests.persistence.test_migracion_0011_pg import _job

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]

ANTERIOR = "0011_operacion_f6"
AHORA = datetime(2026, 12, 1, 13, tzinfo=UTC)


async def _medio(admin, tenant: uuid.UUID, codigo: str = "EFECTIVO") -> uuid.UUID:
    medio = uuid.uuid4()
    await _ejecutar(
        admin,
        "INSERT INTO payment_methods (id, tenant_id, code, label) VALUES (:i, :t, :c, 'Efectivo')",
        i=medio,
        t=tenant,
        c=codigo,
    )
    return medio


async def _pago(
    admin, tenant: uuid.UUID, usuario: uuid.UUID, job: uuid.UUID, medio: uuid.UUID, tipo: str
) -> uuid.UUID:
    pago = uuid.uuid4()
    await _ejecutar(
        admin,
        "INSERT INTO payments (id, tenant_id, job_id, kind, amount_cents, payment_method_id, "
        "commission_bps, commission_cents, occurred_at, actor_user_id, idempotency_key) "
        "VALUES (:i, :t, :j, CAST(:k AS payment_kind), 1000, :m, 0, 0, :o, :u, :key)",
        i=pago,
        t=tenant,
        j=job,
        k=tipo,
        m=medio,
        o=AHORA,
        u=usuario,
        key=f"k-{pago}",
    )
    return pago


async def _cierre(
    admin, tenant: uuid.UUID, usuario: uuid.UUID, medio: uuid.UUID, dia: date, **extra: object
) -> uuid.UUID:
    cierre = uuid.uuid4()
    columnas: dict[str, object] = {
        "id": cierre,
        "tenant_id": tenant,
        "business_date": dia,
        "payment_method_id": medio,
        "opening_cents": 0,
        "expected_cents": 5000,
        "counted_cents": 5000,
        "difference_cents": 0,
        "actor_user_id": usuario,
        "idempotency_key": f"c-{cierre}",
        **extra,
    }
    nombres = ", ".join(columnas)
    valores = ", ".join(f":{c}" for c in columnas)
    await _ejecutar(admin, f"INSERT INTO cash_closings ({nombres}) VALUES ({valores})", **columnas)
    return cierre


async def test_los_enums_del_dominio_tienen_la_propina():
    assert PaymentKind.PROPINA.value == "PROPINA"
    assert CashMovementKind.PROPINA.value == "PROPINA"


async def test_subir_desde_0011_agrega_la_propina_y_los_cierres_y_es_idempotente(pg_admin_engine):
    _alembic("downgrade", ANTERIOR)
    try:
        _alembic("upgrade", "head")
        _alembic("upgrade", "head")  # idempotente
        assert await _version(pg_admin_engine) == head_de_alembic()
        async with pg_admin_engine.connect() as conn:
            tipos = {
                nombre: set(
                    (
                        await conn.execute(text(f"SELECT unnest(enum_range(NULL::{nombre}))"))
                    ).scalars()
                )
                for nombre in ("payment_kind", "cash_movement_kind")
            }
            rls = await conn.scalar(
                text(
                    "SELECT relrowsecurity AND relforcerowsecurity FROM pg_class "
                    "WHERE relname = 'cash_closings'"
                )
            )
            check = await conn.scalar(
                text(
                    "SELECT convalidated FROM pg_constraint "
                    "WHERE conname = 'ck_payments_propina_con_job'"
                )
            )
            permisos = {
                fila[0]
                for fila in (
                    await conn.execute(
                        text(
                            "SELECT privilege_type FROM information_schema.role_table_grants "
                            "WHERE table_name = 'cash_closings' AND grantee = 'carwash_app'"
                        )
                    )
                ).all()
            }
        assert {p.value for p in PaymentKind} <= tipos["payment_kind"]
        assert {m.value for m in CashMovementKind} <= tipos["cash_movement_kind"]
        assert rls is True and check is True
        assert permisos == {"SELECT", "INSERT", "UPDATE"}  # sin DELETE: anular es la única baja
    finally:
        migrate_head(owner_url())


async def test_reaplicar_con_el_stamp_atrasado_no_falla(pg_admin_engine):
    await _ejecutar(pg_admin_engine, "UPDATE alembic_version SET version_num = :v", v=ANTERIOR)
    try:
        _alembic("upgrade", "head")
        assert await _version(pg_admin_engine) == head_de_alembic()
    finally:
        migrate_head(owner_url())


async def test_una_propina_con_job_entra_y_una_sin_job_ni_turno_no(
    pg_admin_engine, pg_tenant_factory, pg_user_factory
):
    tenant = await pg_tenant_factory("Lavadero Demo Propina")
    usuario = await pg_user_factory(tenant, "dueno@example.com")
    medio = await _medio(pg_admin_engine, tenant)
    job = await _job(pg_admin_engine, tenant, usuario)
    await _pago(pg_admin_engine, tenant, usuario, job, medio, "PROPINA")
    with pytest.raises(DBAPIError):  # sin job ni turno: el CHECK de siempre lo frena
        await _ejecutar(
            pg_admin_engine,
            "INSERT INTO payments (id, tenant_id, kind, amount_cents, payment_method_id, "
            "commission_bps, commission_cents, occurred_at, actor_user_id, idempotency_key) "
            "VALUES (:i, :t, CAST('PROPINA' AS payment_kind), 1000, :m, 0, 0, :o, :u, :key)",
            i=uuid.uuid4(),
            t=tenant,
            m=medio,
            o=AHORA,
            u=usuario,
            key=f"k-{uuid.uuid4()}",
        )


async def test_un_cierre_rechaza_lo_incoherente_y_un_segundo_vivo_del_mismo_dia_y_medio(
    pg_admin_engine, pg_tenant_factory, pg_user_factory
):
    tenant = await pg_tenant_factory("Lavadero Demo Cierres")
    usuario = await pg_user_factory(tenant, "dueno@example.com")
    medio = await _medio(pg_admin_engine, tenant)
    dia = date(2026, 12, 1)
    primero = await _cierre(pg_admin_engine, tenant, usuario, medio, dia)
    for malo in (
        {"opening_cents": -1},
        {"counted_cents": -1, "difference_cents": -6000},
        {"difference_cents": 1},  # no es contado − esperado
    ):
        with pytest.raises(DBAPIError):
            await _cierre(pg_admin_engine, tenant, usuario, medio, date(2026, 12, 2), **malo)
    with pytest.raises(IntegrityError):  # M11: uno vivo por día y medio
        await _cierre(pg_admin_engine, tenant, usuario, medio, dia)
    await _ejecutar(
        pg_admin_engine,
        "UPDATE cash_closings SET voided_at = now(), void_reason = 'ERROR_DE_CARGA' WHERE id = :i",
        i=primero,
    )
    await _cierre(pg_admin_engine, tenant, usuario, medio, dia)  # tras anular, otro entra


async def test_el_downgrade_corta_si_perderia_plata_registrada_y_baja_limpio_si_no(
    pg_admin_engine, pg_tenant_factory, pg_user_factory
):
    tenant = await pg_tenant_factory("Lavadero Demo Downgrade")
    usuario = await pg_user_factory(tenant, "dueno@example.com")
    medio = await _medio(pg_admin_engine, tenant)
    job = await _job(pg_admin_engine, tenant, usuario)
    propina = await _pago(pg_admin_engine, tenant, usuario, job, medio, "PROPINA")
    cierre = await _cierre(pg_admin_engine, tenant, usuario, medio, date(2026, 12, 3))

    with pytest.raises(Exception, match="propinas vivas"):
        _alembic("downgrade", ANTERIOR)
    assert await _version(pg_admin_engine) == head_de_alembic()

    anular = "UPDATE {t} SET voided_at = now(), void_reason = 'ERROR_DE_CARGA' WHERE id = :i"
    await _ejecutar(pg_admin_engine, anular.format(t="payments"), i=propina)
    with pytest.raises(Exception, match="cierres de caja vivos"):
        _alembic("downgrade", ANTERIOR)  # la propina ya no; el cierre sí

    await _ejecutar(pg_admin_engine, anular.format(t="cash_closings"), i=cierre)
    try:
        _alembic("downgrade", ANTERIOR)
        assert await _version(pg_admin_engine) == ANTERIOR
        async with pg_admin_engine.connect() as conn:
            assert await conn.scalar(text("SELECT to_regclass('cash_closings')")) is None
            assert (
                await conn.scalar(
                    text(
                        "SELECT count(*) FROM pg_constraint "
                        "WHERE conname = 'ck_payments_propina_con_job'"
                    )
                )
                == 0
            )
            forzadas = await conn.scalar(
                text(
                    "SELECT bool_and(relforcerowsecurity) FROM pg_class "
                    "WHERE relname IN ('payments', 'cash_movements')"
                )
            )
        assert forzadas is True
    finally:
        migrate_head(owner_url())
    assert await _version(pg_admin_engine) == head_de_alembic()
