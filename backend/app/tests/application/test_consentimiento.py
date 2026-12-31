"""Permiso para avisar por WhatsApp (FASE-7C-CONTRATO §5, enmienda 7C.4)."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.application.services.consent_service import ConsentService
from app.application.services.customer_service import CustomerService
from app.domain.enums import ConsentSource
from app.domain.exceptions import GuardFailedError
from app.domain.permissions import Permission
from app.domain.roles import Role
from app.persistence.models.customer import Customer
from app.persistence.models.whatsapp import CustomerConsent
from app.tests.api.test_turnero_publico import _abrir, _reservar
from app.tests.application._armado import Lavadero, armar_catalogo
from app.tests.conftest import make_profile, make_user, session_cookies

TEL = "+54 9 351 000-0303"


@pytest_asyncio.fixture
async def lav(db_session, tenant_a, owner) -> Lavadero:
    lv = await armar_catalogo(db_session, tenant_a.id, owner.id)
    await _abrir(db_session, lv, slug="lavadero-avisos")
    return lv


def _k() -> dict[str, str]:
    return {"Idempotency-Key": f"k-{uuid.uuid4()}"}


async def _cliente(db_session, lav) -> Customer:
    return await db_session.get(Customer, lav.cliente)


def _servicio(db_session, lav, owner) -> ConsentService:
    return ConsentService(db_session, lav.tenant_id, owner.id)


async def _registros(db_session) -> list[tuple[bool, ConsentSource]]:
    filas = await db_session.scalars(
        select(CustomerConsent).order_by(CustomerConsent.created_at, CustomerConsent.id)
    )
    return [(f.granted, f.source) for f in filas.all()]


async def test_manda_el_ultimo_registro(db_session, lav, owner):
    s, cliente = _servicio(db_session, lav, owner), await _cliente(db_session, lav)
    assert not await s.current(cliente)
    await s.record(cliente, True, ConsentSource.RECEPCION)
    assert await s.current(cliente)
    await s.record(cliente, False, ConsentSource.FICHA)
    assert not await s.current(cliente)


@pytest.mark.parametrize("origen", [ConsentSource.TURNERO, ConsentSource.RECEPCION])
async def test_la_casilla_sin_tildar_no_registra_nada(db_session, lav, owner, origen):
    s, cliente = _servicio(db_session, lav, owner), await _cliente(db_session, lav)
    await s.record(cliente, False, origen)
    assert await _registros(db_session) == []


async def test_repetir_el_mismo_permiso_no_suma_registros(db_session, lav, owner):
    s, cliente = _servicio(db_session, lav, owner), await _cliente(db_session, lav)
    for _ in range(3):
        await s.record(cliente, True, ConsentSource.RECEPCION)
    assert len(await _registros(db_session)) == 1


@pytest.mark.parametrize("entre_medio", [False, True])
async def test_una_baja_solo_la_revierte_la_ficha(db_session, lav, owner, entre_medio):
    s, cliente = _servicio(db_session, lav, owner), await _cliente(db_session, lav)
    await s.record(cliente, True, ConsentSource.RECEPCION)
    await s.record(cliente, False, ConsentSource.BAJA)
    if entre_medio:  # destildarlo en la ficha no tapa la baja
        await s.record(cliente, False, ConsentSource.FICHA)
    for origen in (ConsentSource.TURNERO, ConsentSource.RECEPCION):
        await s.record(cliente, True, origen)
        assert not await s.current(cliente)
    await s.record(cliente, True, ConsentSource.FICHA)
    assert await s.current(cliente)


async def test_si_cambia_el_telefono_el_permiso_no_vale(db_session, lav, owner):
    s, cliente = _servicio(db_session, lav, owner), await _cliente(db_session, lav)
    await s.record(cliente, True, ConsentSource.FICHA)
    clientes = CustomerService(db_session, lav.tenant_id, owner.id)
    nuevo = await clientes.resolve_by_phone(TEL, name="Otro")
    telefono_nuevo = nuevo.customer.phone_e164
    nuevo.customer.phone_e164 = None
    await db_session.flush()
    cliente.phone_e164 = telefono_nuevo
    await db_session.flush()
    assert not await s.current(cliente)


async def test_sin_telefono_no_hay_permiso_posible(db_session, lav, owner):
    s = _servicio(db_session, lav, owner)
    clientes = CustomerService(db_session, lav.tenant_id, owner.id)
    sin = (await clientes.resolve_by_phone(None, name="Sin teléfono")).customer
    await s.record(sin, True, ConsentSource.RECEPCION)
    assert await _registros(db_session) == []
    with pytest.raises(GuardFailedError):
        await s.record(sin, True, ConsentSource.FICHA)


# ── Por donde entra ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(("casilla", "esperado"), [({"whatsapp_consent": True}, 1), ({}, 0)])
async def test_el_turnero_publico(client, db_session, lav, casilla, esperado):
    r = await _reservar(client, lav, "lavadero-avisos", phone=TEL, **casilla)
    assert r.status_code == 201, r.text
    assert await _registros(db_session) == [(True, ConsentSource.TURNERO)] * esperado


def _ingreso(lav, **extra):
    return {
        "vehicle_size_id": str(lav.auto),
        "service_ids": [str(lav.lavado)],
        "customer_name": "Cliente Mostrador",
        "customer_phone": TEL,
        **extra,
    }


def _rutas(lav):
    ahora = datetime.now(UTC)
    return {
        "/v1/jobs": _ingreso(lav, occurred_at=ahora.isoformat()),
        "/v1/bookings/manual": _ingreso(
            lav,
            start_at=(ahora + timedelta(days=2)).isoformat(),
            resource_id=str(lav.puesto),
        ),
        "/v1/jobs/retrospective": _ingreso(
            lav,
            started_at=(ahora - timedelta(hours=2)).isoformat(),
            finished_at=(ahora - timedelta(hours=1)).isoformat(),
        ),
    }


@pytest.mark.parametrize("ruta", ["/v1/jobs", "/v1/bookings/manual", "/v1/jobs/retrospective"])
@pytest.mark.parametrize("casilla", [{"whatsapp_consent": True}, {}])
async def test_los_tres_ingresos(client, cookies_a, db_session, lav, ruta, casilla):
    """Sin el campo (lo encolado sin señal antes del deploy) se sigue aceptando."""
    cuerpo = _rutas(lav)[ruta] | casilla
    r = await client.post(ruta, json=cuerpo, cookies=cookies_a, headers=_k())
    assert r.status_code == 201, r.text
    assert await _registros(db_session) == [(True, ConsentSource.RECEPCION)] * len(casilla)


async def test_ingreso_de_un_cliente_ya_elegido(client, cookies_a, db_session, lav):
    cuerpo = _ingreso(
        lav,
        occurred_at=datetime.now(UTC).isoformat(),
        customer_id=str(lav.cliente),
        whatsapp_consent=True,
    )
    r = await client.post("/v1/jobs", json=cuerpo, cookies=cookies_a, headers=_k())
    assert r.status_code == 201, r.text
    assert await _registros(db_session) == [(True, ConsentSource.RECEPCION)]


async def test_al_asignar_cliente(client, cookies_a, db_session, lav):
    ahora = datetime.now(UTC).isoformat()
    sin = _ingreso(lav, occurred_at=ahora)
    del sin["customer_name"], sin["customer_phone"]
    job = (await client.post("/v1/jobs", json=sin, cookies=cookies_a, headers=_k())).json()
    r = await client.post(
        f"/v1/jobs/{job['id']}/customer",
        json={"occurred_at": ahora, "phone": TEL, "name": "Ana", "whatsapp_consent": True},
        cookies=cookies_a,
        headers=_k(),
    )
    assert r.status_code == 200, r.text
    assert await _registros(db_session) == [(True, ConsentSource.RECEPCION)]


async def test_la_ficha(client, cookies_a, cookies_b, db_session, tenant_a, lav):
    url = f"/v1/customers/{lav.cliente}/consent"
    vacio = {"granted": False, "source": None, "recorded_at": None}
    assert (await client.get(url, cookies=cookies_a)).json() == vacio
    r = await client.put(url, json={"granted": True}, cookies=cookies_a)
    assert r.status_code == 200, r.text
    assert r.json()["granted"] is True and r.json()["source"] == "FICHA"
    assert r.json()["recorded_at"] is not None
    r = await client.put(url, json={"granted": False}, cookies=cookies_a)
    assert r.json()["granted"] is False

    assert (await client.get(url, cookies=cookies_b)).status_code == 404
    r = await client.put(url, json={"granted": True}, cookies=cookies_b)
    assert r.status_code == 404
    perfil = await make_profile(db_session, tenant_a, "Solo ver", {Permission.CLIENTES_VER})
    ver = await make_user(db_session, tenant_a, Role.STAFF, "ver@example.com", profile=perfil)
    cookies = session_cookies(ver)
    assert (await client.get(url, cookies=cookies)).status_code == 200
    r = await client.put(url, json={"granted": True}, cookies=cookies)
    assert r.status_code == 403


async def test_el_ingreso_con_turno_guarda_el_permiso(client, cookies_a, db_session, lav):
    turno = await lav.turno()
    cuerpo = {
        "booking_id": str(turno.id),
        "occurred_at": datetime.now(UTC).isoformat(),
        "whatsapp_consent": True,
    }
    r = await client.post("/v1/jobs", json=cuerpo, cookies=cookies_a, headers=_k())
    assert r.status_code == 201, r.text
    assert await _registros(db_session) == [(True, ConsentSource.RECEPCION)]


async def test_la_baja_sigue_al_numero_aunque_cambie_de_ficha(db_session, lav, owner):
    s, cliente = _servicio(db_session, lav, owner), await _cliente(db_session, lav)
    await s.record(cliente, False, ConsentSource.BAJA)
    numero, cliente.phone_e164 = cliente.phone_e164, None
    await db_session.flush()
    clientes = CustomerService(db_session, lav.tenant_id, owner.id)
    otro = (await clientes.resolve_by_phone(numero, name="Otra ficha")).customer
    assert otro.id != cliente.id
    await s.record(otro, True, ConsentSource.TURNERO)
    assert not await s.current(otro)


async def test_sacar_el_permiso_en_la_ficha_no_lo_revierte_una_casilla(db_session, lav, owner):
    s, cliente = _servicio(db_session, lav, owner), await _cliente(db_session, lav)
    await s.record(cliente, False, ConsentSource.FICHA)
    await s.record(cliente, True, ConsentSource.TURNERO)
    assert not await s.current(cliente)
    await s.record(cliente, True, ConsentSource.FICHA)
    assert await s.current(cliente)
