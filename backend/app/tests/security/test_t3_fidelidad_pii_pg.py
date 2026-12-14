"""T3: §1.2 y §9. Si `sync_job` falla en Postgres, el cobro se guarda y el error va a Sentry y al
log **sin PII**. La falla se provoca con un CHECK temporal sobre `rewards`. Datos sintéticos.
"""

# ruff: noqa: F811  (los fixtures importados se piden por nombre)
import json
import logging

import pytest
from sqlalchemy import text

from app.tests.application.test_fidelidad_pg import _cobrar, _finalizado, _ok, _promo
from app.tests.application.test_operacion_pg import fabrica, http, lav  # noqa: F401
from app.tests.security.test_t3_fidelidad_pii import eventos  # noqa: F401

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]


async def test_la_falla_de_sync_no_manda_el_codigo(http, lav, pg_admin_engine, eventos, caplog):
    lv, cabecera = lav
    await _promo(http, cabecera, lv, 1)
    job = await _finalizado(http, cabecera, lv)
    async with pg_admin_engine.begin() as conn:
        await conn.execute(
            text("ALTER TABLE rewards ADD CONSTRAINT t3_falla CHECK (false) NOT VALID")
        )
    try:
        with caplog.at_level(logging.DEBUG):
            cobrado = await _ok(await _cobrar(http, cabecera, lv, job))
    finally:
        async with pg_admin_engine.begin() as conn:
            await conn.execute(text("ALTER TABLE rewards DROP CONSTRAINT t3_falla"))
    assert cobrado["status"] == "COBRADO"
    assert eventos, "la falla no llegó a Sentry"
    todo = json.dumps(eventos, default=str)
    assert "P-" not in todo, todo[todo.index("P-") - 300 : todo.index("P-") + 100]
