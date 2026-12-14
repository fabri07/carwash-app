"""SQLite trata `UUID` como numérico: un id solo con dígitos y una `e` volvía como `inf`."""

import uuid

from sqlalchemy import select

from app.persistence.models import Tenant


async def test_un_id_que_parece_un_numero_vuelve_igual(db_session, tenant_a):
    parece_numero = uuid.UUID("1e999999999999999999999999999999")
    db_session.add(Tenant(id=parece_numero, name="Numérico", slug="numerico"))
    await db_session.flush()
    ids = await db_session.scalars(select(Tenant.id).where(Tenant.name == "Numérico"))
    assert ids.all() == [parece_numero]
