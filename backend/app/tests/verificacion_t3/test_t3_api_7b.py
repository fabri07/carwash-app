"""T3 independiente de la F7B — ataques por HTTP. Datos sintéticos."""
# ruff: noqa: C408, E501, B017

import uuid
from datetime import time

import pytest_asyncio

from app.domain.permissions import Permission
from app.tests.api.test_costos import HOY, _empleado, _gasto, _k, _snake
from app.tests.application._armado import Lavadero, armar_catalogo


@pytest_asyncio.fixture
async def lav(db_session, tenant_a, owner) -> Lavadero:
    lv = await armar_catalogo(db_session, tenant_a.id, owner.id)
    for dia in range(1, 8):
        await lv.catalogo.add_business_hours(dia, time(0, 0), time(23, 59))
    return lv


@pytest_asyncio.fixture
async def lav_b(db_session, tenant_b, owner_b) -> Lavadero:
    return await armar_catalogo(db_session, tenant_b.id, owner_b.id)


async def _empleado_a(client, cookies, nombre="Ana"):
    r = await client.post("/v1/employees", json={"name": nombre}, cookies=cookies)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _cuerpo_pago(emp, **kw):
    return {
        "employee_id": emp,
        "amount_cents": 1000,
        "period_from": HOY,
        "period_to": HOY,
        "modality": "POR_DIA",
    } | kw


async def test_staff_con_todos_los_permisos_sigue_403_en_lo_del_dueno(
    client, db_session, tenant_a, lav
):
    cookies = await _empleado(db_session, tenant_a, "Todo", set(Permission))
    uno = uuid.uuid4()
    for m, ruta, body in [
        (
            "POST",
            "/v1/withdrawals",
            {
                "withdrawal_date": HOY,
                "concept": "x",
                "amount_cents": 1,
                "payment_method_id": str(lav.efectivo),
            },
        ),
        ("GET", "/v1/withdrawals", None),
        ("POST", f"/v1/withdrawals/{uno}/void", {"reason": "x"}),
        ("POST", "/v1/employees", {"name": "Zed"}),
        ("GET", "/v1/employees", None),
        ("PATCH", f"/v1/employees/{uno}", {"name": "q"}),
        ("POST", f"/v1/employees/{uno}/deactivate", None),
        ("GET", "/v1/employee-payments", None),
        ("POST", "/v1/employee-payments", _cuerpo_pago(str(uno))),
        ("POST", f"/v1/employee-payments/{uno}/void", {"reason": "x"}),
        (
            "POST",
            f"/v1/employee-payments/{uno}/pay",
            {"payment_method_id": str(lav.efectivo), "paid_on": HOY},
        ),
    ]:
        r = await client.request(
            m,
            ruta,
            params={"from": HOY, "to": HOY} if m == "GET" else None,
            json=body,
            cookies=cookies,
            headers=_k(),
        )
        assert r.status_code == 403, (m, ruta, r.status_code)


async def test_sin_gastos_registrar_403_en_todo_gasto_y_sin_reportes_403_en_resultado(
    client, db_session, tenant_a, lav
):
    cookies = await _empleado(db_session, tenant_a, "Nada", {Permission.COBROS_REGISTRAR})
    uno = uuid.uuid4()
    pedidos = [
        ("GET", "/v1/expenses", None),
        ("GET", "/v1/expenses/categories", None),
        ("GET", "/v1/expenses/export.csv", None),
        ("POST", f"/v1/expenses/{uno}/void", {"reason": "x"}),
        ("POST", "/v1/expenses", _snake(_gasto(lav))),
        ("GET", "/v1/cash/result", None),
        ("GET", "/v1/cash/result/export.csv", None),
    ]
    for m, ruta, body in pedidos:
        r = await client.request(
            m, ruta, params={"from": HOY, "to": HOY}, json=body, cookies=cookies, headers=_k()
        )
        assert r.status_code == 403, (m, ruta, r.status_code)


async def test_reportes_ver_solo_no_da_gastos_y_viceversa(client, db_session, tenant_a, lav):
    c1 = await _empleado(db_session, tenant_a, "Rep", {Permission.REPORTES_VER})
    assert (
        await client.get("/v1/cash/result", params={"from": HOY, "to": HOY}, cookies=c1)
    ).status_code == 200
    assert (
        await client.get("/v1/expenses", params={"from": HOY, "to": HOY}, cookies=c1)
    ).status_code == 403
    c2 = await _empleado(db_session, tenant_a, "Gas", {Permission.GASTOS_REGISTRAR})
    assert (
        await client.get("/v1/cash/result", params={"from": HOY, "to": HOY}, cookies=c2)
    ).status_code == 403


async def test_aislamiento_ids_cruzados(client, cookies_a, cookies_b, lav, lav_b):
    # recursos del tenant A
    g = (
        await client.post("/v1/expenses", json=_snake(_gasto(lav)), cookies=cookies_a, headers=_k())
    ).json()["id"]
    emp = await _empleado_a(client, cookies_a)
    pago = (
        await client.post(
            "/v1/employee-payments", json=_cuerpo_pago(emp), cookies=cookies_a, headers=_k()
        )
    ).json()["id"]
    ret = (
        await client.post(
            "/v1/withdrawals",
            json={
                "withdrawal_date": HOY,
                "concept": "r",
                "amount_cents": 5,
                "payment_method_id": str(lav.efectivo),
            },
            cookies=cookies_a,
            headers=_k(),
        )
    ).json()["id"]
    # B ataca con ids de A
    chequeos = [
        ("POST", f"/v1/expenses/{g}/void", {"reason": "x"}),
        ("POST", f"/v1/withdrawals/{ret}/void", {"reason": "x"}),
        ("PATCH", f"/v1/employees/{emp}", {"name": "hack"}),
        ("POST", f"/v1/employees/{emp}/deactivate", None),
        ("POST", f"/v1/employee-payments/{pago}/void", {"reason": "x"}),
        (
            "POST",
            f"/v1/employee-payments/{pago}/pay",
            {"payment_method_id": str(lav_b.efectivo), "paid_on": HOY},
        ),
        # medio de A usado por B
        ("POST", "/v1/expenses", _snake(_gasto(lav_b, paymentMethodId=str(lav.efectivo)))),
        (
            "POST",
            "/v1/withdrawals",
            {
                "withdrawal_date": HOY,
                "concept": "r",
                "amount_cents": 5,
                "payment_method_id": str(lav.efectivo),
            },
        ),
        # empleado de A en pago de B
        ("POST", "/v1/employee-payments", _cuerpo_pago(emp)),
    ]
    for m, ruta, body in chequeos:
        r = await client.request(m, ruta, json=body, cookies=cookies_b, headers=_k())
        assert r.status_code == 404, (m, ruta, r.status_code, r.text)
        assert emp not in r.text and g not in r.text
    # pago de B con medio de A en pay sobre pago de B
    emp_b = await _empleado_a(client, cookies_b, "Beto")
    pago_b = (
        await client.post(
            "/v1/employee-payments", json=_cuerpo_pago(emp_b), cookies=cookies_b, headers=_k()
        )
    ).json()["id"]
    r = await client.post(
        f"/v1/employee-payments/{pago_b}/pay",
        json={"payment_method_id": str(lav.efectivo), "paid_on": HOY},
        cookies=cookies_b,
        headers=_k(),
    )
    assert r.status_code == 404, r.text
    # user_id de otro tenant al vincular
    r = await client.post(
        "/v1/employees", json={"name": "Link", "user_id": str(uuid.uuid4())}, cookies=cookies_b
    )
    assert r.status_code == 404
    # listas de B vacías de A
    for ruta in ("/v1/expenses", "/v1/withdrawals"):
        r = await client.get(ruta, params={"from": HOY, "to": HOY}, cookies=cookies_b)
        assert r.json()["items"] == [], ruta
    assert (await client.get("/v1/employees", cookies=cookies_b)).json()["items"][0][
        "name"
    ] == "Beto"
    res = (
        await client.get("/v1/cash/result", params={"from": HOY, "to": HOY}, cookies=cookies_b)
    ).json()
    assert res["expenses_cents"] == 0 and res["withdrawals_cents"] == 0


async def test_csv_formulas_neutralizadas(client, cookies_a, lav):
    for txt in ("=1+1", "+cmd", "-2", "@SUM(A1)", "\t=x", "\r=x"):
        r = await client.post(
            "/v1/expenses",
            json=_snake(_gasto(lav, category=f"{txt}", description=txt)),
            cookies=cookies_a,
            headers=_k(),
        )
        assert r.status_code == 201, (txt, r.text)
    csv = (
        await client.get(
            "/v1/expenses/export.csv", params={"from": HOY, "to": HOY}, cookies=cookies_a
        )
    ).text
    for linea in csv.splitlines()[1:]:
        for celda in linea.split(",")[1:3]:
            assert not celda.startswith(("=", "+", "-", "@")), linea
    # y por categoría en el CSV del resultado
    res = (
        await client.get(
            "/v1/cash/result/export.csv", params={"from": HOY, "to": HOY}, cookies=cookies_a
        )
    ).text
    for linea in res.splitlines():
        if linea.startswith("gasto:"):
            assert not linea[6:].startswith(("=", "+", "-", "@")), linea


async def test_rangos_y_paginacion_http(client, cookies_a, lav):
    p = {"from": "2026-01-01", "to": "2026-04-03"}  # 93 días
    assert (await client.get("/v1/expenses", params=p, cookies=cookies_a)).status_code == 200
    p = {"from": "2026-01-01", "to": "2026-04-04"}  # 94
    assert (await client.get("/v1/expenses", params=p, cookies=cookies_a)).status_code == 422
    assert (await client.get("/v1/withdrawals", params=p, cookies=cookies_a)).status_code == 422
    assert (
        await client.get("/v1/expenses/export.csv", params=p, cookies=cookies_a)
    ).status_code == 422
    inv = {"from": "2026-02-02", "to": "2026-02-01"}
    for ruta in ("/v1/expenses", "/v1/cash/result", "/v1/withdrawals"):
        assert (await client.get(ruta, params=inv, cookies=cookies_a)).status_code == 422, ruta
    ok = {"from": "2026-01-01", "to": "2026-12-31"}  # 365 días
    assert (await client.get("/v1/cash/result", params=ok, cookies=cookies_a)).status_code == 200
    mal = {"from": "2026-01-01", "to": "2027-01-02"}  # 367
    assert (await client.get("/v1/cash/result", params=mal, cookies=cookies_a)).status_code == 422
    for q in ({"limit": 0}, {"limit": -1}, {"offset": -1}, {"limit": 100000}):
        r = await client.get("/v1/employees", params=q, cookies=cookies_a)
        assert r.status_code in (200, 422) and r.status_code != 500, q
    for _ in range(3):
        await client.post("/v1/expenses", json=_snake(_gasto(lav)), cookies=cookies_a, headers=_k())
    r = await client.get(
        "/v1/expenses", params={"from": HOY, "to": HOY, "limit": 2, "offset": 2}, cookies=cookies_a
    )
    assert r.json()["total"] == 3 and len(r.json()["items"]) == 1


async def test_http_idempotencia_alta_empleado_pago_y_cuerpo_distinto(client, cookies_a, lav):
    emp = await _empleado_a(client, cookies_a)
    k = {"Idempotency-Key": f"k-{uuid.uuid4()}"}
    a = await client.post(
        "/v1/employee-payments", json=_cuerpo_pago(emp), cookies=cookies_a, headers=k
    )
    b = await client.post(
        "/v1/employee-payments", json=_cuerpo_pago(emp), cookies=cookies_a, headers=k
    )
    assert a.json()["id"] == b.json()["id"]
    c = await client.post(
        "/v1/employee-payments",
        json=_cuerpo_pago(emp, amount_cents=2),
        cookies=cookies_a,
        headers=k,
    )
    assert c.status_code == 409
    # misma clave entre gasto y retiro (libro compartido)
    kk = {"Idempotency-Key": f"k-{uuid.uuid4()}"}
    g = await client.post("/v1/expenses", json=_snake(_gasto(lav)), cookies=cookies_a, headers=kk)
    w = await client.post(
        "/v1/withdrawals",
        json={
            "withdrawal_date": HOY,
            "concept": "r",
            "amount_cents": 5,
            "payment_method_id": str(lav.efectivo),
        },
        cookies=cookies_a,
        headers=kk,
    )
    assert g.status_code == 201 and w.status_code in (409, 500) and w.status_code != 500, w.text


async def test_void_con_mas_de_200_filas_no_da_500(client, cookies_a, lav):
    """`_payment_row` lista 200 del empleado: anular el pago viejo (nro 201) no debe dar 500."""
    from datetime import date, timedelta

    from app.domain.enums import StaffPaymentModality

    p = await lav.personal.create(name="Mucho", user_id=None, notes=None)
    ids = []
    for i in range(201):
        d = date(2026, 1, 1) + timedelta(days=i)
        pg = await lav.pagos_personal.create(
            employee_id=p.id,
            amount_cents=100 + i,
            period_from=d,
            period_to=d,
            modality=StaffPaymentModality.POR_DIA,
            is_tip_share=False,
            notes=None,
            idempotency_key=_k()["Idempotency-Key"],
        )
        ids.append(pg.id)
    r = await client.post(
        f"/v1/employee-payments/{ids[0]}/void", json={"reason": "x"}, cookies=cookies_a
    )
    assert r.status_code == 200, r.status_code
