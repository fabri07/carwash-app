"""Clientes y vehículos por HTTP (PR 7.2): búsqueda, ficha, historial, alta, edición, vínculos,
corrección de vehículos y CSV — FASE-7-CONTRATO §1, §3.3 y A9 a A12. Datos sintéticos.

Las cuentas finas (estadísticas, búsqueda tolerante, validaciones) las prueba
`tests/application/test_crm_service.py`; acá se prueba la capa HTTP: permisos, códigos de error,
cabeceras, forma de las respuestas y el 404 uniforme.
"""

import uuid
from datetime import UTC, datetime, time

import pytest_asyncio

from app.application.services.customer_service import CustomerService, VehicleService
from app.domain.enums import Channel
from app.domain.permissions import Permission
from app.domain.roles import Role
from app.tests.application._armado import PRECIO_FIJO, Lavadero, T, armar_catalogo
from app.tests.conftest import make_profile, make_user, session_cookies


@pytest_asyncio.fixture
async def lav(db_session, tenant_a, owner) -> Lavadero:
    lv = await armar_catalogo(db_session, tenant_a.id, owner.id)
    for dia in range(1, 8):
        await lv.catalogo.add_business_hours(dia, time(0, 0), time(23, 59))
    return lv


async def _empleado(db_session, tenant, nombre: str, permisos: set[Permission]):
    perfil = await make_profile(db_session, tenant, nombre, permisos)
    user = await make_user(
        db_session,
        tenant,
        Role.STAFF,
        f"{nombre.lower().replace(' ', '')}@example.com",
        profile=perfil,
    )
    return session_cookies(user)


async def _cliente(lav: Lavadero, nombre: str, telefono: str | None):
    r = await CustomerService(lav.session, lav.tenant_id, lav.owner_id).resolve_by_phone(
        telefono, name=nombre, channel=Channel.CALLE
    )
    return r.customer


async def _auto(lav: Lavadero, patente: str, dueno=None):
    v = VehicleService(lav.session, lav.tenant_id, lav.owner_id)
    auto = (await v.resolve_by_plate(patente, vehicle_size_id=lav.auto)).vehicle
    if dueno is not None:
        await v.link_customer(dueno.id, auto.id)
    return auto


async def _cobrado(lav: Lavadero, cliente) -> uuid.UUID:
    job = await lav.walk_in(cliente=cliente.id)
    await lav.jobs.start(job.id, idempotency_key=f"i-{uuid.uuid4()}", occurred_at=T)
    await lav.jobs.finish(job.id, idempotency_key=f"f-{uuid.uuid4()}", occurred_at=T)
    await lav.jobs.record_payment(job.id, lav.pago(PRECIO_FIJO))
    return job.id


def _codigo(r) -> str:
    return r.json()["detail"]["code"]


# ── Búsqueda y ficha ─────────────────────────────────────────────────────────


async def test_buscar_por_patente_y_telefono_devuelve_la_ficha_con_sus_estadisticas(
    client, cookies_a, lav
):
    cliente = await _cliente(lav, "Marta Ríos", "11 5555-0001")
    await _auto(lav, "AB 123 CD", dueno=cliente)
    await _cobrado(lav, cliente)
    for texto in ("ab123cd", "AB 1", "+54 9 11 5555-0001", "5555-0001", "marta", "rios"):
        r = await client.get("/v1/customers", params={"q": texto}, cookies=cookies_a)
        assert r.status_code == 200, (texto, r.text)
        cuerpo = r.json()
        assert cuerpo["total"] == 1 and cuerpo["has_more"] is False, texto
        ficha = cuerpo["items"][0]
        assert ficha["name"] == "Marta Ríos" and ficha["phone_e164"] == "+5491155550001"
        assert [v["plate"] for v in ficha["vehicles"]] == ["AB123CD"]
        assert ficha["stats"]["washes"] == 1 and ficha["stats"]["invoiced_cents"] == PRECIO_FIJO
        assert ficha["stats"]["debt_cents"] == 0 and ficha["stats"]["last_visit_at"] is not None


async def test_un_comodin_no_devuelve_a_todos_y_sin_texto_lista_paginado(client, cookies_a, lav):
    for i in range(3):
        await _cliente(lav, f"Cliente {i}", f"11 5555-010{i}")
    comodin = await client.get("/v1/customers", params={"q": "%"}, cookies=cookies_a)
    assert comodin.status_code == 200 and comodin.json()["total"] == 0
    todos = await client.get("/v1/customers", params={"limit": 2}, cookies=cookies_a)
    cuerpo = todos.json()
    assert cuerpo["total"] == 4 and len(cuerpo["items"]) == 2 and cuerpo["has_more"] is True
    largo = await client.get("/v1/customers", params={"q": "x" * 81}, cookies=cookies_a)
    assert largo.status_code == 422
    sin_limite = await client.get("/v1/customers", params={"limit": 100000}, cookies=cookies_a)
    assert sin_limite.status_code == 422


async def test_la_ficha_y_el_historial_por_http(client, cookies_a, lav):
    cliente = await _cliente(lav, "Dora Ferro", "11 5555-0002")
    job_id = await _cobrado(lav, cliente)
    ficha = await client.get(f"/v1/customers/{cliente.id}", cookies=cookies_a)
    assert ficha.status_code == 200 and ficha.json()["stats"]["washes"] == 1
    historial = await client.get(f"/v1/customers/{cliente.id}/jobs", cookies=cookies_a)
    assert historial.status_code == 200
    (linea,) = historial.json()["items"]
    assert linea["job_id"] == str(job_id) and linea["services"] == ["Lavado completo"]
    assert (linea["total_cents"], linea["paid_cents"], linea["balance_cents"]) == (
        PRECIO_FIJO,
        PRECIO_FIJO,
        0,
    )
    assert linea["status"] == "COBRADO" and linea["vehicle_plate"].replace(" ", "") == "AB123CD"


async def test_un_cliente_sin_trabajos_devuelve_ceros_no_error(client, cookies_a, lav):
    cliente = await _cliente(lav, "Sin Historia", "11 5555-0003")
    ficha = (await client.get(f"/v1/customers/{cliente.id}", cookies=cookies_a)).json()
    assert ficha["stats"] == {
        "washes": 0,
        "invoiced_cents": 0,
        "last_visit_at": None,
        "debt_cents": 0,
    }
    historial = await client.get(f"/v1/customers/{cliente.id}/jobs", cookies=cookies_a)
    assert historial.json()["items"] == [] and historial.json()["total"] == 0


# ── Alta y edición ───────────────────────────────────────────────────────────


async def test_alta_manual_y_los_codigos_de_error(client, cookies_a, lav):
    r = await client.post(
        "/v1/customers",
        json={"name": "Beto Rey", "phone": "0351 123-4567", "email": "beto@example.com"},
        cookies=cookies_a,
    )
    assert r.status_code == 201, r.text
    assert r.json()["phone_e164"] == "+5493511234567" and r.json()["stats"]["washes"] == 0
    repetido = await client.post(
        "/v1/customers", json={"name": "Otro", "phone": "+54 9 351 123-4567"}, cookies=cookies_a
    )
    assert repetido.status_code == 409 and _codigo(repetido) == "PHONE_TAKEN"
    malo = await client.post(
        "/v1/customers", json={"name": "Mal", "phone": "12345"}, cookies=cookies_a
    )
    assert malo.status_code == 422 and _codigo(malo) == "INVALID_PHONE"
    sin_nombre = await client.post("/v1/customers", json={"name": ""}, cookies=cookies_a)
    assert sin_nombre.status_code == 422
    solo_nombre = await client.post(
        "/v1/customers", json={"name": "Solo Nombre"}, cookies=cookies_a
    )
    assert solo_nombre.status_code == 201 and solo_nombre.json()["phone_e164"] is None


async def test_el_patch_cambia_lo_que_viene_null_limpia_y_un_telefono_repetido_es_409(
    client, cookies_a, lav
):
    uno = (
        await client.post(
            "/v1/customers",
            json={"name": "Uno", "phone": "+54 9 351 000-0001", "notes": "nota"},
            cookies=cookies_a,
        )
    ).json()
    dos = (
        await client.post(
            "/v1/customers", json={"name": "Dos", "phone": "+54 9 351 000-0002"}, cookies=cookies_a
        )
    ).json()
    solo_nombre = await client.patch(
        f"/v1/customers/{uno['id']}", json={"name": "Uno Corregido"}, cookies=cookies_a
    )
    assert solo_nombre.status_code == 200 and solo_nombre.json()["notes"] == "nota"
    assert solo_nombre.json()["phone_e164"] == "+5493510000001"
    limpio = await client.patch(
        f"/v1/customers/{uno['id']}", json={"phone": None, "notes": None}, cookies=cookies_a
    )
    assert limpio.json()["phone_e164"] is None and limpio.json()["notes"] is None
    choque = await client.patch(
        f"/v1/customers/{dos['id']}", json={"phone": "+54 9 351 000-0001"}, cookies=cookies_a
    )
    assert choque.status_code == 200  # el primero ya liberó su teléfono
    choque = await client.patch(
        f"/v1/customers/{uno['id']}", json={"phone": "+54 9 351 000-0001"}, cookies=cookies_a
    )
    assert choque.status_code == 409 and _codigo(choque) == "PHONE_TAKEN"
    vacio = await client.patch(f"/v1/customers/{uno['id']}", json={"name": ""}, cookies=cookies_a)
    assert vacio.status_code == 422


# ── Vehículos y vínculos ─────────────────────────────────────────────────────


async def test_la_busqueda_del_operario_por_patente(client, cookies_a, lav):
    cliente = await _cliente(lav, "Elena Paz", "11 5555-0004")
    auto = await _auto(lav, "CD 456 EF", dueno=cliente)
    r = await client.get("/v1/vehicles/lookup", params={"plate": "cd-456-ef"}, cookies=cookies_a)
    assert r.status_code == 200, r.text
    cuerpo = r.json()
    assert cuerpo["vehicle"]["id"] == str(auto.id) and cuerpo["last_job"] is None
    assert [c["name"] for c in cuerpo["customers"]] == ["Elena Paz"]
    for patente in ("ZZ 000 ZZ", "SIN000"):
        nada = await client.get("/v1/vehicles/lookup", params={"plate": patente}, cookies=cookies_a)
        assert nada.status_code == 404
    larga = await client.get("/v1/vehicles/lookup", params={"plate": "A" * 11}, cookies=cookies_a)
    assert larga.status_code == 404  # más de 10 caracteres: no es una patente
    demasiado = await client.get(
        "/v1/vehicles/lookup", params={"plate": "A" * 21}, cookies=cookies_a
    )
    assert demasiado.status_code == 422
    sin_patente = await client.get("/v1/vehicles/lookup", cookies=cookies_a)
    assert sin_patente.status_code == 422


async def test_corregir_la_patente_y_el_conflicto(client, cookies_a, lav):
    uno, dos = await _auto(lav, "PQ 111 RS"), await _auto(lav, "TU 222 VW")
    ok = await client.patch(
        f"/v1/vehicles/{uno.id}", json={"plate": "pq 111 rt", "color": "Gris"}, cookies=cookies_a
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["id"] == str(uno.id) and ok.json()["plate"] == "PQ111RT"
    assert ok.json()["color"] == "Gris" and ok.json()["plate_format"] == "MERCOSUR"
    choque = await client.patch(
        f"/v1/vehicles/{dos.id}", json={"plate": "PQ111RT"}, cookies=cookies_a
    )
    assert choque.status_code == 409 and _codigo(choque) == "PLATE_TAKEN"
    inexistente = await client.patch(
        f"/v1/vehicles/{uuid.uuid4()}", json={"color": "Rojo"}, cookies=cookies_a
    )
    assert inexistente.status_code == 404
    larga = await client.patch(
        f"/v1/vehicles/{dos.id}", json={"plate": "A" * 11}, cookies=cookies_a
    )
    assert larga.status_code == 422


async def test_vincular_y_desvincular_un_auto(client, cookies_a, lav):
    cliente = await _cliente(lav, "Hugo Arce", "11 5555-0005")
    uno, dos = await _auto(lav, "AA 111 AA"), await _auto(lav, "BB 222 BB")
    r = await client.post(
        f"/v1/customers/{cliente.id}/vehicles",
        json={"vehicle_id": str(uno.id), "is_primary": True},
        cookies=cookies_a,
    )
    assert r.status_code == 200 and [v["is_primary"] for v in r.json()["vehicles"]] == [True]
    r = await client.post(
        f"/v1/customers/{cliente.id}/vehicles", json={"vehicle_id": str(dos.id)}, cookies=cookies_a
    )
    assert [v["plate"] for v in r.json()["vehicles"]] == ["AA111AA", "BB222BB"]
    baja = await client.delete(f"/v1/customers/{cliente.id}/vehicles/{uno.id}", cookies=cookies_a)
    assert baja.status_code == 204 and baja.content == b""
    ficha = (await client.get(f"/v1/customers/{cliente.id}", cookies=cookies_a)).json()
    assert [v["plate"] for v in ficha["vehicles"]] == ["BB222BB"]
    otra_vez = await client.delete(
        f"/v1/customers/{cliente.id}/vehicles/{uno.id}", cookies=cookies_a
    )
    assert otra_vez.status_code == 404  # ya no hay vínculo vigente
    ajeno = await client.post(
        f"/v1/customers/{cliente.id}/vehicles",
        json={"vehicle_id": str(uuid.uuid4())},
        cookies=cookies_a,
    )
    assert ajeno.status_code == 404


async def test_alta_de_un_auto_nuevo_desde_la_ficha(client, cookies_a, lav):
    cliente = await _cliente(lav, "Julia Soria", "11 5555-0020")
    ajeno = await _auto(lav, "DD 444 DD")
    ok = await client.post(
        f"/v1/customers/{cliente.id}/vehicles/new",
        json={"plate": "ab 987 yz", "brand_model": "Fiat Cronos", "is_primary": True},
        cookies=cookies_a,
    )
    assert ok.status_code == 201, ok.text
    (auto,) = ok.json()["vehicles"]
    assert auto["plate"] == "AB987YZ" and auto["is_primary"] is True
    assert auto["brand_model"] == "Fiat Cronos"
    repetida = await client.post(
        f"/v1/customers/{cliente.id}/vehicles/new", json={"plate": "DD444DD"}, cookies=cookies_a
    )
    assert repetida.status_code == 409 and _codigo(repetida) == "PLATE_TAKEN"
    for cuerpo in ({}, {"plate": ""}, {"plate": "A" * 21}, {"plate": "A" * 11}):
        r = await client.post(
            f"/v1/customers/{cliente.id}/vehicles/new", json=cuerpo, cookies=cookies_a
        )
        assert r.status_code == 422, cuerpo
    inexistente = await client.post(
        f"/v1/customers/{uuid.uuid4()}/vehicles/new", json={"plate": "EE 555 EE"}, cookies=cookies_a
    )
    assert inexistente.status_code == 404
    ficha = (await client.get(f"/v1/customers/{cliente.id}", cookies=cookies_a)).json()
    assert len(ficha["vehicles"]) == 1 and ajeno.plate_normalized == "DD444DD"


# ── CSV ──────────────────────────────────────────────────────────────────────


async def test_el_csv_de_clientes_lleva_estadisticas_y_neutraliza_formulas(client, cookies_a, lav):
    cliente = await _cliente(lav, "=HYPERLINK(1)", "11 5555-0006")
    await _auto(lav, "EF 789 GH", dueno=cliente)
    await _cobrado(lav, cliente)
    r = await client.get("/v1/customers/export.csv", cookies=cookies_a)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/csv") and r.headers["x-truncated"] == "false"
    assert "clientes.csv" in r.headers["content-disposition"]
    lineas = r.text.lstrip("﻿").strip().split("\r\n")
    assert lineas[0] == (
        "nombre,telefono,email,patentes,lavados,facturado_centavos,facturado_pesos,"
        "ultima_visita,deuda_centavos"
    )
    assert len(lineas) == 3  # cabecera + "Cliente Uno" + el nuevo
    propio = next(x for x in lineas if "HYPERLINK" in x)
    assert propio.startswith('\'=HYPERLINK(1),+5491155550006,,EF789GH,1,2000000,"20000,00"')
    assert propio.endswith(",0")


# ── Permisos y aislamiento (A12) ─────────────────────────────────────────────


async def test_cada_ruta_de_clientes_exige_su_permiso(client, db_session, tenant_a, lav):
    sin_permisos = await _empleado(db_session, tenant_a, "Sin permisos", {Permission.AGENDA_VER})
    lector = await _empleado(db_session, tenant_a, "Lavador lector", {Permission.CLIENTES_VER})
    editor = await _empleado(
        db_session, tenant_a, "Cajero editor", {Permission.CLIENTES_VER, Permission.CLIENTES_EDITAR}
    )
    cliente = await _cliente(lav, "Ana Pérez", "11 5555-0007")
    auto = await _auto(lav, "IJ 100 KL")
    lecturas = [
        ("/v1/customers", {}),
        (f"/v1/customers/{cliente.id}", {}),
        (f"/v1/customers/{cliente.id}/jobs", {}),
        ("/v1/vehicles/lookup", {"plate": "IJ100KL"}),
    ]
    for ruta, params in lecturas:
        assert (await client.get(ruta, params=params, cookies=sin_permisos)).status_code == 403
        assert (await client.get(ruta, params=params, cookies=lector)).status_code == 200, ruta
    # Escribir pide CLIENTES_EDITAR: ver no alcanza.
    escrituras = [
        ("post", "/v1/customers", {"name": "Nuevo"}),
        ("patch", f"/v1/customers/{cliente.id}", {"name": "Otro"}),
        ("patch", f"/v1/vehicles/{auto.id}", {"color": "Rojo"}),
        ("post", f"/v1/customers/{cliente.id}/vehicles", {"vehicle_id": str(auto.id)}),
        ("post", f"/v1/customers/{cliente.id}/vehicles/new", {"plate": "NU 123 EV"}),
    ]
    for metodo, ruta, cuerpo in escrituras:
        assert (await getattr(client, metodo)(ruta, json=cuerpo, cookies=lector)).status_code == 403
        assert (await getattr(client, metodo)(ruta, json=cuerpo, cookies=editor)).status_code < 300
    assert (
        await client.delete(f"/v1/customers/{cliente.id}/vehicles/{auto.id}", cookies=lector)
    ).status_code == 403
    # El CSV lleva PII: ni el editor lo exporta; solo `REPORTES_VER` (o el dueño).
    assert (await client.get("/v1/customers/export.csv", cookies=editor)).status_code == 403
    reportes = await _empleado(db_session, tenant_a, "Con reportes", {Permission.REPORTES_VER})
    assert (await client.get("/v1/customers/export.csv", cookies=reportes)).status_code == 200


async def test_sin_sesion_clientes_es_401(client):
    assert (await client.get("/v1/customers")).status_code == 401
    assert (await client.get("/v1/vehicles/lookup", params={"plate": "AB123CD"})).status_code == 401


async def test_b_no_ve_ni_toca_los_clientes_de_a_y_el_404_es_identico(
    client, cookies_a, cookies_b, lav, owner_b, db_session, tenant_b
):
    cliente = await _cliente(lav, "Marta Ríos", "11 5555-0008")
    auto = await _auto(lav, "AB 123 CD", dueno=cliente)
    # B busca y no encuentra nada de A, por nombre, teléfono ni patente.
    for texto in ("marta", "5555-0008", "AB123CD"):
        r = await client.get("/v1/customers", params={"q": texto}, cookies=cookies_b)
        assert r.json()["total"] == 0, texto
    assert (await client.get("/v1/customers/export.csv", cookies=cookies_b)).text.count("\r\n") == 1
    perdido = await client.get(
        "/v1/vehicles/lookup", params={"plate": "AB123CD"}, cookies=cookies_b
    )
    assert perdido.status_code == 404
    # Un id de A y un id inexistente dan exactamente la misma respuesta.
    inexistente = uuid.uuid4()
    for metodo, ruta, cuerpo in (
        ("get", "/v1/customers/{}", None),
        ("get", "/v1/customers/{}/jobs", None),
        ("patch", "/v1/customers/{}", {"name": "X"}),
        ("patch", "/v1/vehicles/{}", {"color": "Rojo"}),
    ):
        pedir = getattr(client, metodo)
        kw = {"json": cuerpo} if cuerpo is not None else {}
        id_a = auto.id if "vehicles" in ruta else cliente.id
        ajeno = await pedir(ruta.format(id_a), cookies=cookies_b, **kw)
        nada = await pedir(ruta.format(inexistente), cookies=cookies_b, **kw)
        assert ajeno.status_code == nada.status_code == 404, ruta
        assert ajeno.json() == nada.json()
    # B tampoco puede vincular un auto de A a un cliente de B.
    propio = (await client.post("/v1/customers", json={"name": "De B"}, cookies=cookies_b)).json()
    cruce = await client.post(
        f"/v1/customers/{propio['id']}/vehicles",
        json={"vehicle_id": str(auto.id)},
        cookies=cookies_b,
    )
    assert cruce.status_code == 404
    assert datetime.now(UTC) > T


async def test_el_csv_neutraliza_una_patente_que_arranca_como_formula(client, cookies_a, lav):
    cliente = await _cliente(lav, "Con Patente Rara", "11 5555-0020")
    auto = await _auto(lav, "AB 999 CD", dueno=cliente)
    r = await client.patch(
        f"/v1/vehicles/{auto.id}", json={"plate": "=HYPERLINK(1)"}, cookies=cookies_a
    )
    assert (
        r.status_code == 200 and r.json()["plate"] == "HYPERLINK1"
    )  # canónica: ya no puede arrancar con «=»
    csv = await client.get("/v1/customers/export.csv", cookies=cookies_a)
    # La patente guardada ya no puede arrancar con «=»: nada que neutralizar.
    assert ",HYPERLINK1," in csv.text and ",=HYPERLINK(1)," not in csv.text


async def test_el_tamano_habitual_se_limpia_con_null_por_http(client, cookies_a, lav):
    auto = await _auto(lav, "CD 777 EF")
    r = await client.patch(
        f"/v1/vehicles/{auto.id}", json={"vehicle_size_id": None}, cookies=cookies_a
    )
    assert r.status_code == 200 and r.json()["vehicle_size_id"] is None
