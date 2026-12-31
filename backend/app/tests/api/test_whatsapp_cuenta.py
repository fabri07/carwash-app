"""Conectar el WhatsApp del negocio con un botón (FASE-7C-CONTRATO §5, enmienda 7C.4)."""

import uuid

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.api.v1.whatsapp import get_meta_client
from app.config.settings import get_settings
from app.domain.enums import NotificationKind, NotificationStatus
from app.domain.permissions import Permission
from app.domain.roles import Role
from app.domain.whatsapp_templates import TEMPLATES, template_spec
from app.infrastructure import meta_whatsapp as meta
from app.infrastructure.secret_box import unseal
from app.persistence.models.whatsapp import Notification, WhatsappAccount
from app.tests.application._armado import armar_catalogo
from app.tests.application._meta_falso import NUMERO, TOKEN, MetaFalso
from app.tests.conftest import make_profile, make_user, session_cookies

CUENTA = "/v1/whatsapp/account"


def _k() -> dict[str, str]:
    return {"Idempotency-Key": f"k-{uuid.uuid4()}"}


@pytest.fixture(autouse=True)
def plataforma(monkeypatch):
    s = get_settings()
    for nombre, valor in {
        "META_APP_ID": "111",
        "META_APP_SECRET": "secreto-inventado",
        "META_CONFIG_ID": "222",
        "META_VERIFY_TOKEN": "verificacion",
        "CREDENTIALS_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    }.items():
        monkeypatch.setattr(s, nombre, valor)


@pytest.fixture
def falso(client) -> MetaFalso:
    f = MetaFalso()
    client._transport.app.dependency_overrides[get_meta_client] = lambda: f
    return f


def _pedido(**cambios):
    return {"code": "codigo-corto", "waba_id": "WABA-1", "coexistence": False} | cambios


async def _conectar(client, cookies, **cambios):
    return await client.post(
        f"{CUENTA}/connect", json=_pedido(**cambios), cookies=cookies, headers=_k()
    )


async def _cuentas(db_session) -> list[WhatsappAccount]:
    filas = await db_session.scalars(select(WhatsappAccount).order_by(WhatsappAccount.created_at))
    return list(filas.all())


async def test_sin_conectar(client, cookies_a, falso):
    r = await client.get(CUENTA, cookies=cookies_a)
    assert r.json() == {"available": True, "app_id": "111", "config_id": "222", "account": None}


async def test_conectar_con_un_boton(client, cookies_a, db_session, falso):
    r = await _conectar(client, cookies_a)
    assert r.status_code == 200, r.text
    cuenta = r.json()["account"]
    assert cuenta["display_phone"] == NUMERO.display_phone
    assert cuenta["problem"] is None and cuenta["expires_at"] is not None
    assert [(t["kind"], t["status"]) for t in cuenta["templates"]] == [
        ("PREMIO", "PENDING"),
        ("TARJETA", "PENDING"),
    ]
    assert falso.nombres() == [
        "exchange_code",
        "phone_numbers",
        "subscribe",
        "register",
        "upload_sample",
        "create_template",
        "create_template",
        "templates",
    ]
    assert TOKEN not in r.text
    (fila,) = await _cuentas(db_session)
    assert fila.token_encrypted != TOKEN and unseal(fila.token_encrypted) == TOKEN
    pin = next(c[2] for c in falso.llamadas if c[0] == "register")
    assert len(pin) == 6 and pin.isdigit() and unseal(fila.pin_encrypted) == pin


async def test_en_coexistencia_sincroniza_en_vez_de_registrar(client, cookies_a, db_session, falso):
    r = await _conectar(client, cookies_a, coexistence=True)
    assert r.status_code == 200, r.text
    assert "sync_coexistence" in falso.nombres() and "register" not in falso.nombres()


async def test_un_numero_que_no_es_de_la_cuenta_se_rechaza(client, cookies_a, db_session, falso):
    r = await _conectar(client, cookies_a, phone_number_id="PNID-AJENO")
    assert r.status_code == 422, r.text
    assert await _cuentas(db_session) == []
    assert "subscribe" not in falso.nombres()


async def test_con_varios_numeros_hay_que_elegir(client, cookies_a, falso):
    falso.numeros = [NUMERO, meta.PhoneNumber("PNID-2", "+54 9 11 0000-0002", "Otro")]
    assert (await _conectar(client, cookies_a)).status_code == 422
    r = await _conectar(client, cookies_a, phone_number_id="PNID-2")
    assert r.json()["account"]["display_phone"] == "+54 9 11 0000-0002"


@pytest.mark.parametrize("cambios", [{}, {"waba_id": "WABA-2"}])
async def test_un_numero_de_otro_negocio(client, cookies_a, cookies_b, falso, cambios):
    assert (await _conectar(client, cookies_a)).status_code == 200
    r = await _conectar(client, cookies_b, **cambios)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "WHATSAPP_NUMBER_TAKEN", r.text


async def test_reconectar_el_mismo_numero_reusa_el_pin(client, cookies_a, db_session, falso):
    assert (await _conectar(client, cookies_a)).status_code == 200
    assert (await _conectar(client, cookies_a)).status_code == 200
    pines = [c[2] for c in falso.llamadas if c[0] == "register"]
    assert len(pines) == 2 and pines[0] == pines[1]
    viejas = [c for c in await _cuentas(db_session) if c.voided_at is not None]
    assert len(viejas) == 1


async def test_al_reconectar_en_coexistencia_no_importa_que_ya_este_sincronizado(
    client, cookies_a, falso
):
    assert (await _conectar(client, cookies_a, coexistence=True)).status_code == 200
    falso.fallas["sync_coexistence"] = meta.MetaRejected(100)
    assert (await _conectar(client, cookies_a, coexistence=True)).status_code == 200


async def test_si_fallan_las_plantillas_la_conexion_queda(client, cookies_a, falso):
    falso.fallas["create_template"] = meta.MetaRetryable(4)
    r = await _conectar(client, cookies_a)
    assert r.status_code == 200, r.text
    assert r.json()["account"]["problem"] == "TEMPLATES"
    falso.fallas.clear()
    r = await client.post(f"{CUENTA}/refresh", cookies=cookies_a, headers=_k())
    assert r.status_code == 200, r.text
    assert r.json()["account"]["problem"] is None
    assert len(r.json()["account"]["templates"]) == 2


async def test_actualizar_trae_el_estado_de_las_plantillas(client, cookies_a, falso):
    await _conectar(client, cookies_a)
    falso.plantillas = {
        n: meta.Template(n, "es_AR", "APPROVED", "MARKETING") for n in falso.plantillas
    }
    r = await client.post(f"{CUENTA}/refresh", cookies=cookies_a, headers=_k())
    assert {(t["status"], t["category"]) for t in r.json()["account"]["templates"]} == {
        ("APPROVED", "MARKETING")
    }


async def test_actualizar_con_el_token_vencido_pide_reconectar(client, cookies_a, falso):
    await _conectar(client, cookies_a)
    falso.fallas["templates"] = meta.MetaAuthError(190)
    r = await client.post(f"{CUENTA}/refresh", cookies=cookies_a, headers=_k())
    assert r.status_code == 200 and r.json()["account"]["problem"] == "RECONNECT", r.text


@pytest.mark.parametrize(
    ("falla", "status", "codigo"),
    [
        (meta.MetaRejected(100), 422, "WHATSAPP_REJECTED"),
        (meta.MetaRetryable(), 503, "WHATSAPP_UNAVAILABLE"),
    ],
)
async def test_si_meta_no_canjea_el_codigo(
    client, cookies_a, db_session, falso, falla, status, codigo
):
    falso.fallas["exchange_code"] = falla
    r = await _conectar(client, cookies_a)
    assert r.status_code == status and r.json()["detail"]["code"] == codigo, r.text
    assert await _cuentas(db_session) == []


async def test_sin_configurar_la_plataforma(client, cookies_a, falso, monkeypatch):
    monkeypatch.setattr(get_settings(), "META_APP_ID", "")
    assert (await client.get(CUENTA, cookies=cookies_a)).json() == {
        "available": False,
        "app_id": None,
        "config_id": None,
        "account": None,
    }
    r = await _conectar(client, cookies_a)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "WHATSAPP_UNAVAILABLE", r.text
    assert falso.llamadas == []


async def test_la_misma_clave_no_repite_llamadas(client, cookies_a, falso):
    clave = _k()
    for status in (200, 409):
        r = await client.post(f"{CUENTA}/connect", json=_pedido(), cookies=cookies_a, headers=clave)
        assert r.status_code == status, r.text
    assert falso.nombres().count("exchange_code") == 1


async def test_solo_el_dueno(client, db_session, tenant_a, falso):
    perfil = await make_profile(db_session, tenant_a, "Todo", set(Permission))
    staff = await make_user(db_session, tenant_a, Role.STAFF, "s@example.com", profile=perfil)
    cookies = session_cookies(staff)
    assert (await client.get(CUENTA, cookies=cookies)).status_code == 403
    for accion in ("connect", "disconnect", "refresh"):
        r = await client.post(f"{CUENTA}/{accion}", json=_pedido(), cookies=cookies, headers=_k())
        assert r.status_code == 403, accion
    assert falso.llamadas == []


async def test_desconectar_anula_y_cancela_lo_pendiente(
    client, cookies_a, db_session, tenant_a, owner, falso
):
    await _conectar(client, cookies_a)
    lav = await armar_catalogo(db_session, tenant_a.id, owner.id)
    aviso = Notification(
        tenant_id=tenant_a.id,
        customer_id=lav.cliente,
        kind=NotificationKind.PREMIO,
        reward_id=uuid.uuid4(),
    )
    db_session.add(aviso)
    await db_session.flush()

    r = await client.post(f"{CUENTA}/disconnect", cookies=cookies_a, headers=_k())
    assert r.status_code == 200 and r.json()["account"] is None, r.text
    assert "unsubscribe" in falso.nombres()
    await db_session.refresh(aviso)
    assert aviso.status == NotificationStatus.CANCELADO and aviso.last_error == "DESCONECTADO"
    r = await client.post(f"{CUENTA}/disconnect", cookies=cookies_a, headers=_k())
    assert r.status_code == 404


async def test_desconectar_anda_aunque_meta_no_conteste(client, cookies_a, falso):
    await _conectar(client, cookies_a)
    falso.fallas["unsubscribe"] = meta.MetaRetryable()
    r = await client.post(f"{CUENTA}/disconnect", cookies=cookies_a, headers=_k())
    assert r.status_code == 200 and r.json()["account"] is None


def test_las_plantillas_cumplen_las_reglas_de_meta():
    """Sin variable al principio ni al final, y con un ejemplo por variable."""
    for kind, plantilla in TEMPLATES.items():
        spec = template_spec(kind, "asa")
        cuerpo = next(c for c in spec["components"] if c["type"] == "BODY")
        assert not cuerpo["text"].startswith("{{") and not cuerpo["text"].endswith("}}")
        assert cuerpo["text"].endswith("Respondé BAJA para no recibir más avisos.")
        assert len(cuerpo["example"]["body_text"][0]) == cuerpo["text"].count("{{")
        assert spec["category"] == "UTILITY" and spec["language"] == "es_AR"
        cabeceras = [c for c in spec["components"] if c["type"] == "HEADER"]
        assert bool(cabeceras) == plantilla.image


def _pines(falso) -> list[str]:
    return [c[2] for c in falso.llamadas if c[0] == "register"]


async def test_el_reintento_de_una_conexion_cortada_usa_el_mismo_pin(client, cookies_a, falso):
    """Meta puede haber registrado el número aunque la respuesta se haya perdido."""
    falso.fallas["register"] = meta.MetaRetryable()
    assert (await _conectar(client, cookies_a)).status_code == 503
    falso.fallas.clear()
    assert (await _conectar(client, cookies_a)).status_code == 200
    primero, segundo = _pines(falso)
    assert primero == segundo and len(primero) == 6 and primero.isdigit()


async def test_reconectar_habiendo_perdido_la_clave_de_cifrado(
    client, cookies_a, falso, monkeypatch
):
    assert (await _conectar(client, cookies_a)).status_code == 200
    nueva = Fernet.generate_key().decode()
    monkeypatch.setattr(get_settings(), "CREDENTIALS_ENCRYPTION_KEY", nueva)
    r = await _conectar(client, cookies_a)
    assert r.status_code == 200, r.text
    assert len(set(_pines(falso))) == 1


async def test_coexistencia_ya_sincronizada_en_el_primer_intento(client, cookies_a, falso):
    """El primer intento sincronizó y se cortó después: Meta no deja repetir."""
    falso.fallas["sync_coexistence"] = meta.MetaRejected(100)
    r = await _conectar(client, cookies_a, coexistence=True)
    assert r.status_code == 200, r.text
