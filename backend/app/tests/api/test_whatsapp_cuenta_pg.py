"""Lo que SQLite no puede probar de la conexión: la búsqueda entre negocios bajo RLS (7C.4)."""

import uuid
from typing import cast

import pytest
from cryptography.fernet import Fernet

from app.application.services.errors import AlreadyExistsError
from app.application.services.whatsapp_service import WhatsappService
from app.config.settings import get_settings
from app.infrastructure.meta_whatsapp import MetaClient
from app.tests.application._meta_falso import MetaFalso
from app.tests.persistence.test_migracion_0006_pg import _tenant

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]


async def test_el_numero_de_otro_negocio_se_rechaza_bajo_rls(
    pg_session_factory, pg_admin_engine, monkeypatch
):
    monkeypatch.setattr(
        get_settings(), "CREDENTIALS_ENCRYPTION_KEY", Fernet.generate_key().decode()
    )
    tenant_a = await _tenant(pg_admin_engine, f"wa-{uuid.uuid4().hex[:8]}")
    tenant_b = await _tenant(pg_admin_engine, f"wa-{uuid.uuid4().hex[:8]}")
    waba = f"WABA-{uuid.uuid4()}"

    async def conectar(tenant: uuid.UUID, meta: MetaFalso, waba_id: str) -> None:
        async with pg_session_factory() as session, session.begin():
            servicio = WhatsappService(session, tenant, None, cast(MetaClient, meta))
            await servicio.connect(
                code="x", waba_id=waba_id, phone_number_id=None, coexistence=False
            )

    await conectar(tenant_a, MetaFalso(), waba)
    # Misma cuenta de Meta: se corta antes de tocar nada en Meta.
    meta = MetaFalso()
    with pytest.raises(AlreadyExistsError):
        await conectar(tenant_b, meta, waba)
    assert meta.llamadas == []
    # Otra cuenta, mismo número: lo corta el índice único.
    with pytest.raises(AlreadyExistsError):
        await conectar(tenant_b, MetaFalso(), f"WABA-{uuid.uuid4()}")
