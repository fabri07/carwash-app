"""Costos de la F7B por HTTP (PR 7B.1): permisos (403), códigos de error, forma de las respuestas,
idempotencia, CSV y el 404 uniforme — FASE-7B-CONTRATO §2 y D7B-8. Datos sintéticos.

Las cuentas finas (resultado, R1 a R8) las prueba `tests/application/test_costos_service.py`.
"""

import uuid
from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

import pytest_asyncio

from app.domain.permissions import Permission
from app.domain.roles import Role
from app.tests.application._armado import Lavadero, armar_catalogo
from app.tests.conftest import make_profile, make_user, session_cookies

HOY = datetime.now(UTC).astimezone(ZoneInfo("America/Argentina/Cordoba")).date().isoformat()


def _k() -> dict[str, str]:
    return {"Idempotency-Key": f"k-{uuid.uuid4()}"}


@pytest_asyncio.fixture
async def lav(db_session, tenant_a, owner) -> Lavadero:
    lv = await armar_catalogo(db_session, tenant_a.id, owner.id)
    for dia in range(1, 8):
        await lv.catalogo.add_business_hours(dia, time(0, 0), time(23, 59))
    return lv


async def _empleado(db_session, tenant, nombre: str, permisos: set[Permission]):
    perfil = await make_profile(db_session, tenant, nombre, permisos)
    user = await make_user(
        db_session, tenant, Role.STAFF, f"{nombre.lower()}@example.com", profile=perfil
    )
    return session_cookies(user)


def _gasto(lav: Lavadero, **pisar) -> dict:
    return {
        "expenseDate": HOY,
        "category": "Insumos",
        "description": "Shampoo",
        "amountCents": 300_000,
        "paymentMethodId": str(lav.efectivo),
    } | pisar


def _snake(cuerpo: dict) -> dict:
    return {
        "expense_date": cuerpo["expenseDate"],
        "category": cuerpo["category"],
        "description": cuerpo["description"],
        "amount_cents": cuerpo["amountCents"],
        "payment_method_id": cuerpo["paymentMethodId"],
    }


async def test_el_dueno_carga_un_gasto_y_lo_ve_en_la_lista_y_en_el_libro(client, cookies_a, lav):
    r = await client.post("/v1/expenses", json=_snake(_gasto(lav)), cookies=cookies_a, headers=_k())
    assert r.status_code == 201, r.text
    gasto = r.json()
    assert gasto["amount_cents"] == 300_000 and gasto["payment_method_label"] == "Efectivo"
    lista = await client.get("/v1/expenses", params={"from": HOY, "to": HOY}, cookies=cookies_a)
    assert lista.status_code == 200
    assert [g["id"] for g in lista.json()["items"]] == [gasto["id"]]
    assert lista.json()["total"] == 1
    libro = await client.get(
        "/v1/cash/movements", params={"from": HOY, "to": HOY}, cookies=cookies_a
    )
    (mov,) = libro.json()["items"]
    assert (mov["kind"], mov["direction"], mov["amount_cents"]) == ("GASTO", "SALIDA", 300_000)


async def test_reenviar_el_mismo_gasto_devuelve_lo_guardado_y_otro_cuerpo_es_409(
    client, cookies_a, lav
):
    clave = {"Idempotency-Key": f"k-{uuid.uuid4()}"}
    cuerpo = _snake(_gasto(lav))
    uno = await client.post("/v1/expenses", json=cuerpo, cookies=cookies_a, headers=clave)
    dos = await client.post("/v1/expenses", json=cuerpo, cookies=cookies_a, headers=clave)
    assert dos.status_code in (200, 201) and dos.json()["id"] == uno.json()["id"]
    otro = await client.post(
        "/v1/expenses", json={**cuerpo, "amount_cents": 1}, cookies=cookies_a, headers=clave
    )
    assert otro.status_code == 409 and otro.json()["detail"]["code"] == "CONFLICT"


async def test_un_medio_sin_egresos_es_422_con_su_codigo(client, cookies_a, lav):
    cuerpo = _snake(_gasto(lav, paymentMethodId=str(lav.credito)))
    r = await client.post("/v1/expenses", json=cuerpo, cookies=cookies_a, headers=_k())
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "PAYMENT_METHOD_NOT_FOR_EXPENSE"


async def test_sin_clave_de_idempotencia_es_422(client, cookies_a, lav):
    r = await client.post("/v1/expenses", json=_snake(_gasto(lav)), cookies=cookies_a)
    assert r.status_code == 422


async def test_importe_cero_o_negativo_es_422(client, cookies_a, lav):
    for centavos in (0, -1):
        cuerpo = _snake(_gasto(lav, amountCents=centavos))
        r = await client.post("/v1/expenses", json=cuerpo, cookies=cookies_a, headers=_k())
        assert r.status_code == 422, centavos


async def test_un_empleado_sin_permiso_recibe_403_en_gastos_y_en_todo_lo_del_dueno(
    client, db_session, tenant_a, lav
):
    cookies = await _empleado(db_session, tenant_a, "Sinpermiso", {Permission.COBROS_REGISTRAR})
    uno = uuid.uuid4()
    pedidos = [
        ("GET", "/v1/expenses", {"from": HOY, "to": HOY}),
        ("GET", "/v1/withdrawals", {"from": HOY, "to": HOY}),
        ("GET", "/v1/employees", {}),
        ("GET", "/v1/employee-payments", {}),
        ("GET", "/v1/cash/result", {"from": HOY, "to": HOY}),
        ("POST", f"/v1/employee-payments/{uno}/pay", {}),
    ]
    for metodo, ruta, params in pedidos:
        r = await client.request(
            metodo, ruta, params=params, cookies=cookies, headers=_k(), json=None
        )
        assert r.status_code == 403, (metodo, ruta, r.status_code)


async def test_con_gastos_registrar_ve_gastos_pero_no_retiros_ni_personal(
    client, db_session, tenant_a, lav
):
    cookies = await _empleado(db_session, tenant_a, "Gastos", {Permission.GASTOS_REGISTRAR})
    ok = await client.get("/v1/expenses", params={"from": HOY, "to": HOY}, cookies=cookies)
    assert ok.status_code == 200
    for ruta in ("/v1/withdrawals", "/v1/employees"):
        r = await client.get(ruta, params={"from": HOY, "to": HOY}, cookies=cookies)
        assert r.status_code == 403, ruta


async def test_un_gasto_de_otro_negocio_es_404_uniforme(client, cookies_a, cookies_b, lav):
    r = await client.post("/v1/expenses", json=_snake(_gasto(lav)), cookies=cookies_a, headers=_k())
    ajeno = r.json()["id"]
    anular = await client.post(
        f"/v1/expenses/{ajeno}/void", json={"reason": "Error"}, cookies=cookies_b
    )
    inexistente = await client.post(
        f"/v1/expenses/{uuid.uuid4()}/void", json={"reason": "Error"}, cookies=cookies_b
    )
    assert anular.status_code == inexistente.status_code == 404


async def test_anular_un_gasto_lo_marca_y_baja_el_libro(client, cookies_a, lav):
    r = await client.post("/v1/expenses", json=_snake(_gasto(lav)), cookies=cookies_a, headers=_k())
    gasto = r.json()
    anulado = await client.post(
        f"/v1/expenses/{gasto['id']}/void", json={"reason": "Cargado dos veces"}, cookies=cookies_a
    )
    assert anulado.status_code == 200 and anulado.json()["voided"] is True
    libro = await client.get(
        "/v1/cash/movements", params={"from": HOY, "to": HOY}, cookies=cookies_a
    )
    assert libro.json()["items"] == []


async def test_el_flujo_del_personal_pendiente_pagado_y_no_se_paga_dos_veces(
    client, cookies_a, lav
):
    ana = await client.post("/v1/employees", json={"name": "Ana"}, cookies=cookies_a)
    assert ana.status_code == 201 and ana.json()["active"] is True
    repetida = await client.post("/v1/employees", json={"name": "ana"}, cookies=cookies_a)
    assert repetida.status_code == 409 and repetida.json()["detail"]["code"] == "CONFLICT"
    pago = await client.post(
        "/v1/employee-payments",
        json={
            "employee_id": ana.json()["id"],
            "amount_cents": 400_000,
            "period_from": HOY,
            "period_to": HOY,
            "modality": "POR_DIA",
        },
        cookies=cookies_a,
        headers=_k(),
    )
    assert pago.status_code == 201 and pago.json()["status"] == "PENDIENTE"
    cuerpo = {"payment_method_id": str(lav.efectivo), "paid_on": HOY}
    ruta = f"/v1/employee-payments/{pago.json()['id']}/pay"
    pagado = await client.post(ruta, json=cuerpo, cookies=cookies_a, headers=_k())
    assert pagado.status_code == 200 and pagado.json()["status"] == "PAGADO"
    otra = await client.post(ruta, json=cuerpo, cookies=cookies_a, headers=_k())
    assert otra.status_code == 409 and otra.json()["detail"]["code"] == "CONFLICT"
    resultado = await client.get(
        "/v1/cash/result", params={"from": HOY, "to": HOY}, cookies=cookies_a
    )
    assert resultado.json()["staff_paid_cents"] == 400_000


async def test_el_resultado_y_su_csv_por_http(client, cookies_a, lav):
    await client.post("/v1/expenses", json=_snake(_gasto(lav)), cookies=cookies_a, headers=_k())
    params = {"from": HOY, "to": HOY}
    r = await client.get("/v1/cash/result", params=params, cookies=cookies_a)
    assert r.status_code == 200
    cuenta = r.json()
    assert cuenta["expenses_cents"] == 300_000 and cuenta["operating_result_cents"] == -300_000
    assert cuenta["expenses_by_category"][0]["category"] == "Insumos"
    csv = await client.get("/v1/cash/result/export.csv", params=params, cookies=cookies_a)
    assert csv.status_code == 200 and csv.headers["content-type"].startswith("text/csv")
    assert "gastos,300000,3000,00" not in csv.text  # la coma decimal va entre comillas
    assert '"3000,00"' in csv.text
    largo = await client.get(
        "/v1/cash/result",
        params={"from": "2020-01-01", "to": "2022-01-01"},
        cookies=cookies_a,
    )
    assert largo.status_code == 422


async def test_quien_ve_el_resultado_sin_ser_dueno_no_ve_retiros_ni_disponible(
    client, cookies_a, db_session, tenant_a, lav
):
    encargado = await _empleado(db_session, tenant_a, "Encargado", {Permission.REPORTES_VER})
    await client.post(
        "/v1/withdrawals",
        json={
            "withdrawal_date": HOY,
            "concept": "Retiro",
            "amount_cents": 100_000,
            "payment_method_id": str(lav.efectivo),
        },
        cookies=cookies_a,
        headers=_k(),
    )
    params = {"from": HOY, "to": HOY}
    dueno = (await client.get("/v1/cash/result", params=params, cookies=cookies_a)).json()
    assert dueno["withdrawals_cents"] == 100_000 and dueno["available_cents"] == -100_000
    visto = (await client.get("/v1/cash/result", params=params, cookies=encargado)).json()
    assert visto["withdrawals_cents"] is None and visto["available_cents"] is None
    assert visto["operating_result_cents"] == dueno["operating_result_cents"]
    csv = await client.get("/v1/cash/result/export.csv", params=params, cookies=encargado)
    assert "retiros_del_dueno" not in csv.text and "dinero_disponible" not in csv.text
    csv_dueno = await client.get("/v1/cash/result/export.csv", params=params, cookies=cookies_a)
    assert "retiros_del_dueno" in csv_dueno.text


async def test_un_reparto_que_pasa_la_bolsa_es_422_con_su_codigo_y_lo_que_queda(
    client, cookies_a, lav
):
    persona = await client.post(
        "/v1/employees", json={"name": "Persona Prueba"}, cookies=cookies_a, headers=_k()
    )
    r = await client.post(
        "/v1/employee-payments",
        json={
            "employee_id": persona.json()["id"],
            "amount_cents": 500_000,
            "period_from": HOY,
            "period_to": HOY,
            "modality": "POR_DIA",
            "is_tip_share": True,
        },
        cookies=cookies_a,
        headers=_k(),
    )
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["code"] == "TIP_POOL_EXCEEDED"
    assert r.json()["detail"]["available_cents"] == 0
