"""El webhook de Meta (FASE-7C-CONTRATO §5, enmienda 7C.4): sin sesión, firmado."""

import hashlib
import hmac
import json
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.config.settings import get_settings
from app.domain.enums import ConsentSource, NotificationKind, NotificationStatus
from app.domain.roles import Role
from app.persistence.models import Customer
from app.persistence.models.whatsapp import CustomerConsent, Notification, WhatsappAccount
from app.tests.application._armado import Lavadero, armar_catalogo
from app.tests.conftest import make_user

URL = "/v1/webhooks/whatsapp"
SECRETO = "secreto-inventado"


@pytest.fixture(autouse=True)
def plataforma(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "META_APP_SECRET", SECRETO)
    monkeypatch.setattr(s, "META_VERIFY_TOKEN", "verificacion")


async def _negocio(db_session, tenant, owner_id, waba: str) -> Lavadero:
    lav = await armar_catalogo(db_session, tenant.id, owner_id)
    db_session.add(
        WhatsappAccount(
            tenant_id=tenant.id,
            waba_id=waba,
            phone_number_id=f"P-{waba}",
            display_phone="+54 9 11 0000-0000",
            verified_name="Prueba",
            token_encrypted="cifrado",
            templates={
                "PREMIO": {"name": "carwash_premio", "status": "PENDING", "category": "UTILITY"}
            },
        )
    )
    await db_session.flush()
    return lav


@pytest_asyncio.fixture
async def lav(db_session, tenant_a, owner) -> Lavadero:
    return await _negocio(db_session, tenant_a, owner.id, "WABA-A")


@pytest_asyncio.fixture
async def lav_b(db_session, tenant_b) -> Lavadero:
    owner_b = await make_user(db_session, tenant_b, Role.OWNER, "b-webhook@example.com")
    return await _negocio(db_session, tenant_b, owner_b.id, "WABA-B")


def _firma(cuerpo: bytes, secreto: str = SECRETO) -> str:
    return "sha256=" + hmac.new(secreto.encode(), cuerpo, hashlib.sha256).hexdigest()


async def _mandar(client, waba: str, field: str, value: dict, **headers):
    cuerpo = json.dumps(
        {
            "object": "whatsapp_business_account",
            "entry": [{"id": waba, "changes": [{"field": field, "value": value}]}],
        }
    ).encode()
    return await client.post(
        URL, content=cuerpo, headers={"X-Hub-Signature-256": _firma(cuerpo), **headers}
    )


async def _enviado(db_session, lav, wamid: str = "wamid.1") -> Notification:
    fila = Notification(
        tenant_id=lav.tenant_id,
        customer_id=lav.cliente,
        kind=NotificationKind.PREMIO,
        reward_id=uuid.uuid4(),
        status=NotificationStatus.ENVIADO,
        meta_message_id=wamid,
    )
    db_session.add(fila)
    await db_session.flush()
    return fila


def _estado(estado: str, wamid: str = "wamid.1", **extra) -> dict:
    return {"statuses": [{"id": wamid, "status": estado, **extra}]}


async def _registros(db_session) -> list[CustomerConsent]:
    return list((await db_session.scalars(select(CustomerConsent))).all())


async def test_meta_verifica_la_direccion(client):
    params = {"hub.mode": "subscribe", "hub.verify_token": "verificacion", "hub.challenge": "123"}
    r = await client.get(URL, params=params)
    assert r.status_code == 200 and r.text == "123"
    r = await client.get(URL, params=params | {"hub.verify_token": "otro"})
    assert r.status_code == 403


@pytest.mark.parametrize("firma", [None, "sha256=00", "md5=x", "con-otro-secreto"])
async def test_sin_firma_valida_no_entra(client, db_session, lav, firma):
    aviso = await _enviado(db_session, lav)
    cuerpo = json.dumps(
        {
            "entry": [
                {"id": "WABA-A", "changes": [{"field": "messages", "value": _estado("delivered")}]}
            ]
        }
    ).encode()
    if firma == "con-otro-secreto":
        firma = _firma(cuerpo, "otro")
    headers = {} if firma is None else {"X-Hub-Signature-256": firma}
    r = await client.post(URL, content=cuerpo, headers=headers)
    assert r.status_code == 401
    await db_session.refresh(aviso)
    assert aviso.status == NotificationStatus.ENVIADO


async def test_la_entrega_no_retrocede(client, db_session, lav):
    aviso = await _enviado(db_session, lav)
    for estado in ("delivered", "read", "delivered", "sent", "failed"):
        r = await _mandar(client, "WABA-A", "messages", _estado(estado))
        assert r.status_code == 200, r.text
        await db_session.refresh(aviso)
        assert aviso.status == NotificationStatus.ENTREGADO


async def test_un_rechazo_tardio(client, db_session, lav):
    aviso = await _enviado(db_session, lav)
    valor = _estado("failed", errors=[{"code": 131042, "title": "con datos"}])
    assert (await _mandar(client, "WABA-A", "messages", valor)).status_code == 200
    await db_session.refresh(aviso)
    assert (aviso.status, aviso.last_error) == (NotificationStatus.FALLIDO, "131042")
    cuenta = await db_session.scalar(select(WhatsappAccount))
    assert cuenta.problem == "PAYMENT"


def _mensaje(texto: str, desde: str) -> dict:
    return {"messages": [{"from": desde, "type": "text", "text": {"body": texto}}]}


async def _desde(db_session, lav, *, sin_nueve: bool = False) -> str:
    cliente = await db_session.get(Customer, lav.cliente)
    digitos = cliente.phone_e164.removeprefix("+")
    return "54" + digitos.removeprefix("549") if sin_nueve else digitos


@pytest.mark.parametrize(
    "texto",
    [
        "BAJA",
        "baja",
        " Baja. ",
        "¡BAJA!",
        "*BAJA*",
        "Baja…",
        "“Baja”",
        "(baja)",
        "BAJA 👍",
        "\u200ebaja\u00a0",
    ],
)
@pytest.mark.parametrize("sin_nueve", [False, True])
async def test_baja(client, db_session, lav, texto, sin_nueve):
    valor = _mensaje(texto, await _desde(db_session, lav, sin_nueve=sin_nueve))
    for _ in range(2):  # Meta reenvía
        assert (await _mandar(client, "WABA-A", "messages", valor)).status_code == 200
    (registro,) = await _registros(db_session)
    assert (registro.granted, registro.source) == (False, ConsentSource.BAJA)
    assert registro.customer_id == lav.cliente


@pytest.mark.parametrize("texto", ["no me den de baja el turno", "bajar", "hola", ""])
async def test_una_frase_cualquiera_no_da_de_baja(client, db_session, lav, texto):
    valor = _mensaje(texto, await _desde(db_session, lav))
    assert (await _mandar(client, "WABA-A", "messages", valor)).status_code == 200
    assert await _registros(db_session) == []


async def test_un_negocio_no_toca_al_otro(client, db_session, lav, lav_b):
    aviso = await _enviado(db_session, lav)
    assert (await _mandar(client, "WABA-B", "messages", _estado("delivered"))).status_code == 200
    valor = _mensaje("BAJA", await _desde(db_session, lav))
    assert (await _mandar(client, "WABA-B", "messages", valor)).status_code == 200
    await db_session.refresh(aviso)
    assert aviso.status == NotificationStatus.ENVIADO
    # El teléfono de prueba es el mismo en los dos: la baja es solo del negocio B.
    assert [r.tenant_id for r in await _registros(db_session)] == [lav_b.tenant_id]


async def test_una_cuenta_desconocida_se_ignora(client, db_session, lav):
    r = await _mandar(client, "WABA-NADIE", "messages", _mensaje("BAJA", "5493510000001"))
    assert r.status_code == 200 and await _registros(db_session) == []


async def test_plantillas_y_desconexion(client, db_session, lav):
    cambios = {"message_template_name": "carwash_premio"}
    await _mandar(
        client, "WABA-A", "message_template_status_update", cambios | {"event": "APPROVED"}
    )
    await _mandar(
        client, "WABA-A", "template_category_update", cambios | {"new_category": "MARKETING"}
    )
    cuenta = await db_session.scalar(select(WhatsappAccount))
    await db_session.refresh(cuenta)
    assert cuenta.templates["PREMIO"] == {
        "name": "carwash_premio",
        "status": "APPROVED",
        "category": "MARKETING",
    }
    valor = {"event": "PARTNER_REMOVED", "waba_info": {"waba_id": "WABA-A"}}
    await _mandar(client, "OTRO-ID", "account_update", valor)
    await db_session.refresh(cuenta)
    assert cuenta.problem == "RECONNECT"


@pytest.mark.parametrize(
    "cuerpo", [b"", b"no es json", b"[]", b'{"entry": 3}', b'{"entry": [{"changes": [null]}]}']
)
async def test_un_cuerpo_raro_bien_firmado_no_rompe(client, lav, cuerpo):
    r = await client.post(URL, content=cuerpo, headers={"X-Hub-Signature-256": _firma(cuerpo)})
    assert r.status_code == 200, r.text


async def test_el_historial_de_coexistencia_no_se_guarda(client, db_session, lav):
    valor = {"history": [{"threads": [{"messages": [{"text": {"body": "BAJA"}}]}]}]}
    assert (await _mandar(client, "WABA-A", "history", valor)).status_code == 200
    assert await _registros(db_session) == []


async def test_un_lote_grande_entra_y_uno_enorme_no(client, lav):
    grande = json.dumps({"entry": [], "relleno": "x" * 2_000_000}).encode()
    r = await client.post(URL, content=grande, headers={"X-Hub-Signature-256": _firma(grande)})
    assert r.status_code == 200
    enorme = b"x" * (4 * 1024 * 1024 + 1)
    r = await client.post(URL, content=enorme, headers={"X-Hub-Signature-256": _firma(enorme)})
    assert r.status_code == 413


async def test_la_baja_de_un_numero_que_ya_no_esta_en_la_ficha(client, db_session, lav):
    cliente = await db_session.get(Customer, lav.cliente)
    viejo = cliente.phone_e164
    db_session.add(
        CustomerConsent(
            tenant_id=lav.tenant_id,
            customer_id=cliente.id,
            granted=True,
            phone_e164=viejo,
            source=ConsentSource.FICHA,
        )
    )
    cliente.phone_e164 = "+5493510000999"
    await db_session.flush()
    valor = _mensaje("BAJA", viejo.removeprefix("+"))
    assert (await _mandar(client, "WABA-A", "messages", valor)).status_code == 200
    bajas = [r for r in await _registros(db_session) if r.source == ConsentSource.BAJA]
    assert [(r.customer_id, r.phone_e164) for r in bajas] == [(cliente.id, viejo)]


async def test_entregado_y_rechazado_en_el_mismo_lote(client, db_session, lav):
    """Producción usa `autoflush=False`."""
    aviso = await _enviado(db_session, lav)
    valor = {"statuses": [*_estado("delivered")["statuses"], *_estado("failed")["statuses"]]}
    with db_session.no_autoflush:
        assert (await _mandar(client, "WABA-A", "messages", valor)).status_code == 200
    await db_session.refresh(aviso)
    assert aviso.status == NotificationStatus.ENTREGADO


async def test_con_las_dos_aprobadas_se_borra_el_problema_de_plantillas(client, db_session, lav):
    cuenta = await db_session.scalar(select(WhatsappAccount))
    cuenta.problem, cuenta.templates = "TEMPLATES", {}
    await db_session.commit()
    for nombre, esperado in (("carwash_tarjeta", "TEMPLATES"), ("carwash_premio", None)):
        valor = {"message_template_name": nombre, "event": "APPROVED"}
        await _mandar(client, "WABA-A", "message_template_status_update", valor)
        await db_session.refresh(cuenta)
        assert cuenta.problem == esperado
