"""A6 — la cadena de migraciones se puede re-aplicar con el stamp atrasado.

Correr `upgrade` dos veces no prueba nada (alembic saltea por versión). Acá se
retrocede el stamp SIN tocar el esquema y se vuelve a aplicar: es el estado en que
Véktor abortó un deploy entero con `DuplicateColumn`.
"""

import pytest
from sqlalchemy import text

from app.main import head_de_alembic
from app.tests.conftest_pg import migrate_head, owner_url

# loop de sesión: los engines de Postgres son session-scoped y asyncpg ata la conexión al loop.
pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]


async def test_reaplicar_con_stamp_atrasado_no_falla(pg_admin_engine):
    async with pg_admin_engine.begin() as conn:
        await conn.execute(text("DELETE FROM alembic_version"))
    migrate_head(owner_url())  # re-ejecuta TODAS las migraciones sobre un esquema que ya existe
    async with pg_admin_engine.connect() as conn:
        version = await conn.scalar(text("SELECT version_num FROM alembic_version"))
        politicas = await conn.scalar(text("SELECT count(*) FROM pg_policies"))
        funciones = await conn.scalar(
            text("SELECT count(*) FROM pg_proc WHERE proname = 'auth_lookup_user'")
        )
        triggers = await conn.scalar(
            text("SELECT count(*) FROM pg_trigger WHERE tgname = 'job_events_append_only'")
        )
        exclusiones = await conn.scalar(
            text(
                "SELECT count(*) FROM pg_constraint WHERE conname = 'xc_bookings_sin_solapamiento'"
            )
        )
    # Contra el head del código, no contra una revisión escrita a mano: con el nombre
    # hardcodeado, cada migración nueva rompe este test por una razón que no es la suya.
    assert version == head_de_alembic()
    # F2: tenants, users, idempotency_keys + lectura del dueño (4); F4 suma permission_profiles
    # (y saca dummy_resources);
    # F3: una política de aislamiento por cada una de las 20 tablas nuevas (18 + los ítems
    # de turno y de job de la adenda C1); F4.2 suma `tenant_settings`; F4.3 suma
    # `service_categories`; F4.4 suma `vehicle_makes`, `vehicle_models`, `vehicle_colors` y
    # `body_type_sizes`; F5 suma `service_schedule_rules`, `schedule_openings`,
    # `customer_incident_marks` y la lectura del dueño de `tenants` y `tenant_settings`;
    # F7 suma `cash_closings`; F7B suma `expenses`, `withdrawals`, `employees` y
    # `staff_payments`; F7C, las seis de fidelidad y las dos de sorteos.
    assert politicas == 5 + 26 + 3 + 2 + 1 + 4 + 6 + 2 + 5
    assert funciones == 1
    # Re-aplicar no duplica lo que no tiene `IF NOT EXISTS` nativo.
    assert triggers == 1
    assert exclusiones == 1
