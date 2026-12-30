"""El worker bajo RLS y con dos procesos a la vez (7C.4)."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text

from app.application.services.notification_sender import run_once
from app.config.settings import get_settings
from app.infrastructure.meta_whatsapp import MetaClient
from app.infrastructure.secret_box import seal
from app.tests.application._meta_falso import TOKEN, MetaFalso
from app.tests.persistence.test_migracion_0005_pg import _ejecutar
from app.tests.persistence.test_migracion_0006_pg import _tenant

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]

PLANTILLAS = '{"PREMIO": {"name": "carwash_premio", "status": "APPROVED", "category": "UTILITY"}}'


async def _negocio_con_un_aviso(admin, token_cifrado: str) -> uuid.UUID:
    tenant = await _tenant(admin, f"wk-{uuid.uuid4().hex[:8]}")
    ids = {k: uuid.uuid4() for k in ("cliente", "premio", "cuenta", "permiso", "aviso")}
    telefono = f"+549351{uuid.uuid4().int % 10**7:07d}"
    await _ejecutar(
        admin,
        "INSERT INTO customers (id, tenant_id, name, phone_e164) VALUES (:id, :t, 'Ana', :p)",
        id=ids["cliente"],
        t=tenant,
        p=telefono,
    )
    await _ejecutar(
        admin,
        "INSERT INTO rewards (id, tenant_id, code, customer_id, origin, kind, reward_text, "
        "service_ids, status, reason) VALUES (:id, :t, :code, :c, 'MANUAL', 'TEXTO', 'x', "
        "'{}', 'DISPONIBLE', 'y')",
        id=ids["premio"],
        t=tenant,
        code=f"P-{uuid.uuid4().hex[:6].upper()}",
        c=ids["cliente"],
    )
    await _ejecutar(
        admin,
        "INSERT INTO whatsapp_accounts (id, tenant_id, waba_id, phone_number_id, display_phone, "
        "verified_name, token_encrypted, templates) VALUES (:id, :t, :w, :n, '+54', 'x', :k, "
        "CAST(:p AS jsonb))",
        id=ids["cuenta"],
        t=tenant,
        w=f"W-{ids['cuenta']}",
        n=f"N-{ids['cuenta']}",
        k=token_cifrado,
        p=PLANTILLAS,
    )
    await _ejecutar(
        admin,
        "INSERT INTO customer_consents (id, tenant_id, customer_id, granted, phone_e164, source) "
        "VALUES (:id, :t, :c, true, :p, 'FICHA')",
        id=ids["permiso"],
        t=tenant,
        c=ids["cliente"],
        p=telefono,
    )
    await _ejecutar(
        admin,
        "INSERT INTO notifications (id, tenant_id, customer_id, kind, reward_id, status) "
        "VALUES (:id, :t, :c, 'PREMIO', :r, 'PENDIENTE')",
        id=ids["aviso"],
        t=tenant,
        c=ids["cliente"],
        r=ids["premio"],
    )
    return tenant


class Lento(MetaFalso):
    async def send_template(self, *args, **datos):
        await asyncio.sleep(0.2)
        return await super().send_template(*args, **datos)


async def _estado(admin, tenant: uuid.UUID) -> str:
    async with admin.connect() as conn:
        return await conn.scalar(
            text("SELECT status FROM notifications WHERE tenant_id = :t"), {"t": tenant}
        )


async def test_dos_workers_mandan_una_sola_vez_cada_negocio(
    pg_session_factory, pg_admin_engine, monkeypatch
):
    monkeypatch.setattr(
        get_settings(), "CREDENTIALS_ENCRYPTION_KEY", Fernet.generate_key().decode()
    )
    await _ejecutar(pg_admin_engine, "UPDATE notifications SET status = 'CANCELADO'")
    a = await _negocio_con_un_aviso(pg_admin_engine, seal(TOKEN))
    b = await _negocio_con_un_aviso(pg_admin_engine, seal(TOKEN))
    falso = Lento()
    ahora = datetime.now(UTC) + timedelta(seconds=5)
    tomados = await asyncio.gather(
        *(run_once(pg_session_factory, cast(MetaClient, falso), now=ahora) for _ in range(2))
    )
    assert sum(tomados) == 2 and len(falso.enviados) == 2
    assert await _estado(pg_admin_engine, a) == await _estado(pg_admin_engine, b) == "ENVIADO"


async def test_un_colgado_se_encuentra_aunque_no_haya_pendientes(
    pg_session_factory, pg_admin_engine, monkeypatch
):
    monkeypatch.setattr(
        get_settings(), "CREDENTIALS_ENCRYPTION_KEY", Fernet.generate_key().decode()
    )
    await _ejecutar(pg_admin_engine, "UPDATE notifications SET status = 'CANCELADO'")
    tenant = await _negocio_con_un_aviso(pg_admin_engine, seal(TOKEN))
    await _ejecutar(
        pg_admin_engine,
        "UPDATE notifications SET status = 'ENVIANDO', locked_at = now() - interval '11 minutes' "
        "WHERE tenant_id = :t",
        t=tenant,
    )
    falso = MetaFalso()
    await run_once(pg_session_factory, cast(MetaClient, falso), now=datetime.now(UTC))
    assert await _estado(pg_admin_engine, tenant) == "INCIERTO" and falso.llamadas == []
