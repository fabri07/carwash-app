"""La lista de avisos y «Reenviar» (FASE-7C-CONTRATO §5, enmienda 7C.4). Todo del dueño."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio

from app.domain.enums import NotificationKind, NotificationStatus
from app.domain.permissions import Permission
from app.domain.roles import Role
from app.persistence.models.whatsapp import Notification
from app.tests.application._armado import Lavadero, armar_catalogo
from app.tests.conftest import make_profile, make_user, session_cookies

URL = "/v1/notifications"


def _k() -> dict[str, str]:
    return {"Idempotency-Key": f"k-{uuid.uuid4()}"}


@pytest_asyncio.fixture
async def lav(db_session, tenant_a, owner) -> Lavadero:
    return await armar_catalogo(db_session, tenant_a.id, owner.id)


async def _aviso(db_session, lav, estado, *, hace: int = 0) -> Notification:
    cuando = datetime.now(UTC) - timedelta(days=hace)
    fila = Notification(
        tenant_id=lav.tenant_id,
        customer_id=lav.cliente,
        kind=NotificationKind.PREMIO,
        reward_id=uuid.uuid4(),
        status=estado,
        attempts=5,
        last_error="131026",
        created_at=cuando,
    )
    db_session.add(fila)
    await db_session.flush()
    return fila


async def test_la_lista_paginada_y_por_estado(client, cookies_a, cookies_b, db_session, lav):
    viejo = await _aviso(db_session, lav, NotificationStatus.FALLIDO, hace=2)
    nuevo = await _aviso(db_session, lav, NotificationStatus.ENVIADO)
    r = await client.get(URL, cookies=cookies_a)
    assert r.status_code == 200, r.text
    cuerpo = r.json()
    assert cuerpo["total"] == 2
    assert [i["id"] for i in cuerpo["items"]] == [str(nuevo.id), str(viejo.id)]
    item = cuerpo["items"][1]
    assert item["customer_name"] == "Cliente Uno" and item["customer_id"] == str(lav.cliente)
    assert (item["kind"], item["status"], item["reason"]) == ("PREMIO", "FALLIDO", "131026")

    r = await client.get(URL, params={"status": "FALLIDO", "limit": 1}, cookies=cookies_a)
    assert r.json()["total"] == 1 and r.json()["items"][0]["id"] == str(viejo.id)
    assert (await client.get(URL, cookies=cookies_b)).json()["total"] == 0


@pytest.mark.parametrize(
    "estado",
    [NotificationStatus.FALLIDO, NotificationStatus.INCIERTO, NotificationStatus.CANCELADO],
)
async def test_reenviar(client, cookies_a, db_session, lav, estado):
    aviso = await _aviso(db_session, lav, estado, hace=30)
    clave = _k()
    r = await client.post(f"{URL}/{aviso.id}/retry", cookies=cookies_a, headers=clave)
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["reason"]) == ("PENDIENTE", None)
    await db_session.refresh(aviso)
    assert aviso.attempts == 0
    # Vuelven a contar los 7 días de espera.
    assert aviso.created_at.replace(tzinfo=UTC) > datetime.now(UTC) - timedelta(minutes=1)
    r = await client.post(f"{URL}/{aviso.id}/retry", cookies=cookies_a, headers=clave)
    assert r.status_code == 409


@pytest.mark.parametrize(
    "estado",
    [
        NotificationStatus.PENDIENTE,
        NotificationStatus.ENVIANDO,
        NotificationStatus.ENVIADO,
        NotificationStatus.ENTREGADO,
    ],
)
async def test_lo_que_va_bien_no_se_reenvia(client, cookies_a, db_session, lav, estado):
    aviso = await _aviso(db_session, lav, estado)
    r = await client.post(f"{URL}/{aviso.id}/retry", cookies=cookies_a, headers=_k())
    assert r.status_code == 422, r.text


async def test_ajeno_y_empleado(client, cookies_a, cookies_b, db_session, tenant_a, lav):
    aviso = await _aviso(db_session, lav, NotificationStatus.FALLIDO)
    r = await client.post(f"{URL}/{aviso.id}/retry", cookies=cookies_b, headers=_k())
    assert r.status_code == 404
    perfil = await make_profile(db_session, tenant_a, "Todo", set(Permission))
    staff = await make_user(db_session, tenant_a, Role.STAFF, "s@example.com", profile=perfil)
    cookies = session_cookies(staff)
    assert (await client.get(URL, cookies=cookies)).status_code == 403
    r = await client.post(f"{URL}/{aviso.id}/retry", cookies=cookies, headers=_k())
    assert r.status_code == 403
