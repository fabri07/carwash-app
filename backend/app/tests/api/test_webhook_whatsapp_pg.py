"""El webhook bajo RLS: el negocio sale de la función `SECURITY DEFINER` (7C.4)."""

import uuid

import pytest
from sqlalchemy import text

from app.application.services.whatsapp_webhook import process
from app.infrastructure.secret_box import seal
from app.tests.application.test_worker_avisos_pg import _negocio_con_un_aviso
from app.tests.persistence.test_migracion_0005_pg import _ejecutar

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]


async def test_baja_y_entrega_solo_en_el_negocio_del_waba(
    pg_session_factory, pg_admin_engine, monkeypatch
):
    from cryptography.fernet import Fernet

    from app.config.settings import get_settings

    monkeypatch.setattr(
        get_settings(), "CREDENTIALS_ENCRYPTION_KEY", Fernet.generate_key().decode()
    )
    a = await _negocio_con_un_aviso(pg_admin_engine, seal("t"))
    b = await _negocio_con_un_aviso(pg_admin_engine, seal("t"))
    wamid = f"wamid.{uuid.uuid4()}"
    for tenant in (a, b):
        await _ejecutar(
            pg_admin_engine,
            "UPDATE notifications SET status = 'ENVIADO', meta_message_id = :m "
            "WHERE tenant_id = :t",
            m=wamid,
            t=tenant,
        )
    async with pg_admin_engine.connect() as conn:
        waba = await conn.scalar(
            text("SELECT waba_id FROM whatsapp_accounts WHERE tenant_id = :t"), {"t": a}
        )
        telefono = await conn.scalar(
            text("SELECT phone_e164 FROM customers WHERE tenant_id = :t"), {"t": a}
        )
    value = {
        "statuses": [{"id": wamid, "status": "delivered"}],
        "messages": [{"from": telefono.removeprefix("+"), "text": {"body": "Baja"}}],
    }
    await process(
        pg_session_factory,
        {"entry": [{"id": waba, "changes": [{"field": "messages", "value": value}]}]},
    )
    async with pg_admin_engine.connect() as conn:
        estado = text("SELECT status FROM notifications WHERE tenant_id = :t")
        assert await conn.scalar(estado, {"t": a}) == "ENTREGADO"
        assert await conn.scalar(estado, {"t": b}) == "ENVIADO"
        bajas = await conn.execute(
            text(
                "SELECT tenant_id FROM customer_consents WHERE source = 'BAJA' "
                "AND tenant_id IN (:a, :b)"
            ),
            {"a": a, "b": b},
        )
        assert [fila.tenant_id for fila in bajas] == [a]
