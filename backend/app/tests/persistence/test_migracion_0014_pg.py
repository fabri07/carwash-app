"""La migración 0014 sobre datos reales: `plate` queda igual a `plate_normalized`.

Subir desde 0013 con una patente con espacio y guion, una ya canónica y un auto sin patente; subir
dos veces no falla (A6); `plate_normalized` no cambia; la tabla sigue con
`FORCE ROW LEVEL SECURITY`.
`finally` deja la base en el head. Datos sintéticos.
"""

import uuid

import pytest
from sqlalchemy import text

from app.main import head_de_alembic
from app.tests.persistence.test_migracion_0005_pg import _alembic, _ejecutar, _version

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]

ANTERIOR = "0013_patente_en_mayusculas"


async def test_subir_iguala_plate_a_la_normalizada_y_es_idempotente(
    pg_admin_engine, pg_tenant_factory
):
    _alembic("downgrade", ANTERIOR)
    try:
        tenant = await pg_tenant_factory("Lavadero Demo Canonica")
        sucia, limpia, sin_patente = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        for vid, plate, norm in (
            (sucia, "ZZ 007-ZZ", "ZZ007ZZ"),
            (limpia, "ZZ005ZZ", "ZZ005ZZ"),
            (sin_patente, None, None),
        ):
            await _ejecutar(
                pg_admin_engine,
                "INSERT INTO vehicles (id, tenant_id, plate, plate_normalized) "
                "VALUES (:i, :t, :p, :n)",
                i=vid,
                t=tenant,
                p=plate,
                n=norm,
            )
        _alembic("upgrade", "head")
        _alembic("upgrade", "head")  # idempotente
        assert await _version(pg_admin_engine) == head_de_alembic()
        async with pg_admin_engine.connect() as conn:
            filas = dict(
                (
                    await conn.execute(
                        text(
                            "SELECT id, coalesce(plate, '-') || '|' "
                            "|| coalesce(plate_normalized, '-') "
                            "FROM vehicles WHERE tenant_id = :t"
                        ),
                        {"t": tenant},
                    )
                ).all()
            )
            forzada = await conn.scalar(
                text("SELECT relforcerowsecurity FROM pg_class WHERE relname = 'vehicles'")
            )
        assert filas[sucia] == "ZZ007ZZ|ZZ007ZZ"
        assert filas[limpia] == "ZZ005ZZ|ZZ005ZZ"
        assert filas[sin_patente] == "-|-"
        assert forzada is True
    finally:
        _alembic("upgrade", "head")
