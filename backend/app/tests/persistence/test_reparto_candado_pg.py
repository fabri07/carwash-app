"""R8 con carga concurrente: el reparto de propinas serializa por negocio (candado de transacción).

Contra Postgres real: dos transacciones abiertas a la vez, una sesión cada una (NullPool).
"""

import uuid
from collections.abc import AsyncGenerator

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.application.services.staff_service import StaffPaymentService, tip_pool_lock_key
from app.tests.conftest_pg import PG_TEST_URL, _as_app_role, _with_driver

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]

Factory = async_sessionmaker[AsyncSession]

_TRY = text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))")


@pytest_asyncio.fixture
async def fabrica(pg_admin_engine, pg_engine) -> AsyncGenerator[Factory, None]:
    await pg_engine.dispose()
    engine = create_async_engine(
        _as_app_role(_with_driver(PG_TEST_URL, "asyncpg")), poolclass=NullPool
    )
    yield async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    await engine.dispose()


async def test_un_reparto_en_vuelo_bloquea_a_otro_del_mismo_negocio_hasta_terminar(
    fabrica: Factory,
) -> None:
    tenant, otro = uuid.uuid4(), uuid.uuid4()
    async with fabrica() as a, fabrica() as b:
        async with a.begin():
            await StaffPaymentService(a, tenant, uuid.uuid4())._lock_tip_pool()
            async with b.begin():
                assert (await b.scalar(_TRY, {"key": tip_pool_lock_key(tenant)})) is False
                # Otro negocio no espera al primero.
                assert (await b.scalar(_TRY, {"key": tip_pool_lock_key(otro)})) is True
        async with b.begin():
            assert (await b.scalar(_TRY, {"key": tip_pool_lock_key(tenant)})) is True
