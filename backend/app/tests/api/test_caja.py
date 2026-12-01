"""Caja de la F7 por HTTP (PR 7.1): propinas, "cobrar y entregar", resumen, libro, CSV, bolsa,
deuda y cierres — FASE-7-CONTRATO §1, §3 y A1 a A8, A12. Datos sintéticos.

Las cuentas finas (M3, M5, M7, M8) las prueba `tests/application/test_caja_service.py`; acá se
prueba la capa HTTP: permisos, códigos de error, cabeceras, forma de las respuestas y el 404
uniforme.
"""

import uuid
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest_asyncio

from app.domain.permissions import Permission
from app.domain.roles import Role
from app.tests.application._armado import PRECIO_FIJO, Lavadero, armar_catalogo
from app.tests.conftest import make_profile, make_user, session_cookies

HOY = datetime.now(UTC)
ZONA = ZoneInfo("America/Argentina/Cordoba")


def _clave() -> dict[str, str]:
    return {"Idempotency-Key": f"k-{uuid.uuid4()}"}


def _iso(instante: datetime) -> str:
    return instante.astimezone(UTC).isoformat()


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


async def _terminado(lav: Lavadero) -> uuid.UUID:
    """Un trabajo terminado **hoy** (la agenda y la caja miran el día del negocio)."""
    job = await lav.walk_in(llegada=HOY)
    await lav.jobs.start(job.id, idempotency_key=f"ini-{uuid.uuid4()}", occurred_at=HOY)
    await lav.jobs.finish(job.id, idempotency_key=f"fin-{uuid.uuid4()}", occurred_at=HOY)
    return job.id


def _hoy_local() -> date:
    return HOY.astimezone(ZONA).date()


async def _post(client, cookies, ruta: str, cuerpo: dict, *, clave: str | None = None):
    headers = {"Idempotency-Key": clave} if clave else _clave()
    return await client.post(ruta, json=cuerpo, cookies=cookies, headers=headers)


# ── Propina y "cobrar y entregar" ────────────────────────────────────────────


async def test_la_propina_por_http_no_cambia_el_saldo_ni_el_estado(client, cookies_a, lav):
    job_id = await _terminado(lav)
    await _post(
        client,
        cookies_a,
        f"/v1/jobs/{job_id}/payments",
        {"occurred_at": _iso(HOY), "payment_method_id": str(lav.efectivo)},
    )
    r = await _post(
        client,
        cookies_a,
        f"/v1/jobs/{job_id}/tips",
        {"occurred_at": _iso(HOY), "amount_cents": 100_000, "payment_method_id": str(lav.credito)},
    )
    assert r.status_code == 200, r.text
    job = r.json()
    assert job["status"] == "COBRADO"
    assert (job["total_cents"], job["paid_cents"], job["balance_due_cents"]) == (
        PRECIO_FIJO,
        PRECIO_FIJO,
        0,
    )
    assert [p["kind"] for p in job["payments"]] == ["SALDO"]
    assert [(t["kind"], t["amount_cents"]) for t in job["tips"]] == [("PROPINA", 100_000)]


async def test_la_propina_reenviada_con_la_misma_clave_no_se_duplica(client, cookies_a, lav):
    job_id = await _terminado(lav)
    cuerpo = {
        "occurred_at": _iso(HOY),
        "amount_cents": 5_000,
        "payment_method_id": str(lav.efectivo),
    }
    clave = f"k-{uuid.uuid4()}"
    uno = await _post(client, cookies_a, f"/v1/jobs/{job_id}/tips", cuerpo, clave=clave)
    dos = await _post(client, cookies_a, f"/v1/jobs/{job_id}/tips", cuerpo, clave=clave)
    assert uno.status_code == dos.status_code == 200
    assert len(dos.json()["tips"]) == 1


async def test_una_propina_con_el_trabajo_sin_terminar_es_422_y_sin_importe_valido_tambien(
    client, cookies_a, lav
):
    presente = (await lav.walk_in()).id
    cuerpo = {
        "occurred_at": _iso(HOY),
        "amount_cents": 5_000,
        "payment_method_id": str(lav.efectivo),
    }
    r = await _post(client, cookies_a, f"/v1/jobs/{presente}/tips", cuerpo)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "VALIDATION_ERROR"
    terminado = await _terminado(lav)
    for monto in (0, -1, 10**13):
        r = await _post(
            client, cookies_a, f"/v1/jobs/{terminado}/tips", {**cuerpo, "amount_cents": monto}
        )
        assert r.status_code == 422, monto


async def test_cobrar_y_entregar_por_http_cobra_la_propina_y_retira(client, cookies_a, lav):
    job_id = await _terminado(lav)
    r = await _post(
        client,
        cookies_a,
        f"/v1/jobs/{job_id}/charge-and-deliver",
        {
            "occurred_at": _iso(HOY),
            "payment_method_id": str(lav.efectivo),
            "tip": {"amount_cents": 50_000, "payment_method_id": str(lav.credito)},
        },
    )
    assert r.status_code == 200, r.text
    job = r.json()
    assert job["status"] == "RETIRADO" and job["picked_up_at"] is not None
    assert (job["paid_cents"], job["balance_due_cents"]) == (PRECIO_FIJO, 0)
    assert [t["amount_cents"] for t in job["tips"]] == [50_000]


async def test_cobrar_y_entregar_un_importe_distinto_del_saldo_es_422_y_un_estado_superado_409(
    client, cookies_a, lav
):
    job_id = await _terminado(lav)
    cuerpo = {"occurred_at": _iso(HOY), "payment_method_id": str(lav.efectivo)}
    r = await _post(
        client,
        cookies_a,
        f"/v1/jobs/{job_id}/charge-and-deliver",
        {**cuerpo, "amount_cents": 1_000},
    )
    assert r.status_code == 422
    ok = await _post(client, cookies_a, f"/v1/jobs/{job_id}/charge-and-deliver", cuerpo)
    assert ok.status_code == 200
    otra = await _post(client, cookies_a, f"/v1/jobs/{job_id}/charge-and-deliver", cuerpo)
    assert otra.status_code == 409 and otra.json()["detail"]["code"] == "INVALID_TRANSITION"


async def test_anular_una_propina_por_http_la_saca_de_la_caja(client, cookies_a, lav):
    job_id = await _terminado(lav)
    await _post(
        client,
        cookies_a,
        f"/v1/jobs/{job_id}/payments",
        {"occurred_at": _iso(HOY), "payment_method_id": str(lav.efectivo)},
    )
    r = await _post(
        client,
        cookies_a,
        f"/v1/jobs/{job_id}/tips",
        {"occurred_at": _iso(HOY), "amount_cents": 20_000, "payment_method_id": str(lav.efectivo)},
    )
    tip_id = r.json()["tips"][0]["id"]
    anulada = await _post(
        client,
        cookies_a,
        f"/v1/jobs/{job_id}/payments/{tip_id}/void",
        {"occurred_at": _iso(HOY), "reason": "Error de carga"},
    )
    assert anulada.status_code == 200, anulada.text
    assert anulada.json()["status"] == "COBRADO" and anulada.json()["tips"][0]["voided"] is True
    dia = await client.get(
        "/v1/cash/day", params={"date": _hoy_local().isoformat()}, cookies=cookies_a
    )
    assert dia.json()["tips_cents"] == 0 and dia.json()["cash_cents"] == PRECIO_FIJO


# ── Resumen, libro, CSV, bolsa y deuda ───────────────────────────────────────


async def _dia_con_plata(client, cookies, lav):
    cobrado = await _terminado(lav)
    await _post(
        client,
        cookies,
        f"/v1/jobs/{cobrado}/payments",
        {"occurred_at": _iso(HOY), "payment_method_id": str(lav.credito)},
    )
    await _post(
        client,
        cookies,
        f"/v1/jobs/{cobrado}/tips",
        {"occurred_at": _iso(HOY), "amount_cents": 100_000, "payment_method_id": str(lav.efectivo)},
    )
    await _terminado(lav)  # queda debiendo
    return cobrado


async def test_el_resumen_del_dia_por_http(client, cookies_a, lav):
    await _dia_con_plata(client, cookies_a, lav)
    r = await client.get(
        "/v1/cash/day", params={"date": _hoy_local().isoformat()}, cookies=cookies_a
    )
    assert r.status_code == 200, r.text
    dia = r.json()
    assert dia["timezone"] == "America/Argentina/Cordoba"
    assert dia["invoiced_cents"] == 2 * PRECIO_FIJO and dia["collected_cents"] == PRECIO_FIJO
    assert dia["tips_cents"] == 100_000 and dia["cash_cents"] == PRECIO_FIJO + 100_000
    assert dia["commissions_cents"] == 100_000  # 5 % del crédito; la propina fue en efectivo
    assert dia["net_cents"] == dia["cash_cents"] - dia["commissions_cents"]
    assert dia["pending_cents"] == PRECIO_FIJO and dia["debtors"] == 1
    # El que debe sigue en el mostrador (FINALIZADO): todavía no es mora.
    assert dia["arrears_cents"] == 0 and dia["arrears_debtors"] == 0
    assert {m["label"] for m in dia["methods"]} == {"Efectivo", "Crédito"}
    assert all(isinstance(v, int) for v in (dia["cash_cents"], dia["net_cents"]))  # M9


async def test_el_libro_se_pagina_y_filtra(client, cookies_a, lav):
    await _dia_con_plata(client, cookies_a, lav)
    hoy = _hoy_local().isoformat()
    r = await client.get(
        "/v1/cash/movements", params={"from": hoy, "to": hoy, "limit": 1}, cookies=cookies_a
    )
    assert r.status_code == 200, r.text
    pagina = r.json()
    assert pagina["total"] == 2 and len(pagina["items"]) == 1 and pagina["has_more"] is True
    propinas = await client.get(
        "/v1/cash/movements",
        params={"from": hoy, "to": hoy, "kind": "PROPINA"},
        cookies=cookies_a,
    )
    (mov,) = propinas.json()["items"]
    assert mov["amount_cents"] == 100_000 and mov["payment_kind"] == "PROPINA"
    assert mov["direction"] == "ENTRADA" and mov["job_id"] is not None
    por_medio = await client.get(
        "/v1/cash/movements",
        params={"from": hoy, "to": hoy, "payment_method_id": str(lav.credito)},
        cookies=cookies_a,
    )
    assert por_medio.json()["total"] == 1


async def test_el_libro_valida_el_rango_y_los_parametros(client, cookies_a):
    hoy = _hoy_local()
    ancho = await client.get(
        "/v1/cash/movements",
        params={"from": hoy.isoformat(), "to": (hoy + timedelta(days=93)).isoformat()},
        cookies=cookies_a,
    )
    assert ancho.status_code == 422 and ancho.json()["detail"]["code"] == "VALIDATION_ERROR"
    al_reves = await client.get(
        "/v1/cash/movements",
        params={"from": hoy.isoformat(), "to": (hoy - timedelta(days=1)).isoformat()},
        cookies=cookies_a,
    )
    assert al_reves.status_code == 422
    sin_fechas = await client.get("/v1/cash/movements", cookies=cookies_a)
    assert sin_fechas.status_code == 422
    fecha_mala = await client.get("/v1/cash/day", params={"date": "no-es-fecha"}, cookies=cookies_a)
    assert fecha_mala.status_code == 422
    fuera = await client.get("/v1/cash/day", params={"date": "1900-01-01"}, cookies=cookies_a)
    assert fuera.status_code == 422


async def test_el_csv_lleva_centavos_y_pesos_con_coma_y_la_cabecera_del_contrato(
    client, cookies_a, lav
):
    await _dia_con_plata(client, cookies_a, lav)
    hoy = _hoy_local().isoformat()
    r = await client.get(
        "/v1/cash/movements/export.csv", params={"from": hoy, "to": hoy}, cookies=cookies_a
    )
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/csv")
    assert r.headers["x-truncated"] == "false"
    assert "attachment" in r.headers["content-disposition"]
    assert r.text.startswith("\ufeff")  # BOM para que Excel lea bien las tildes
    lineas = r.text.lstrip("\ufeff").strip().split("\r\n")
    assert lineas[0] == (
        "fecha_hora_local,medio,tipo,direccion,importe_centavos,importe_pesos,"
        "comision_centavos,job_id"
    )
    assert len(lineas) == 3  # cabecera + 2 movimientos
    propina = next(x for x in lineas if ",PROPINA," in x)
    # el importe en pesos lleva coma decimal, así que va entre comillas
    assert ',ENTRADA,100000,"1000,00",0,' in propina
    cobro = next(x for x in lineas if ",COBRO," in x)
    assert f',ENTRADA,{PRECIO_FIJO},"20000,00",100000,' in cobro


async def test_el_csv_escapa_una_celda_que_arranca_como_formula(client, cookies_a, lav):
    peligro = await lav.catalogo.create_payment_method("PELIGRO", "=2+2")
    job_id = await _terminado(lav)
    r = await _post(
        client,
        cookies_a,
        f"/v1/jobs/{job_id}/payments",
        {"occurred_at": _iso(HOY), "payment_method_id": str(peligro.id), "amount_cents": 100_000},
    )
    assert r.status_code == 200, r.text
    hoy = _hoy_local().isoformat()
    csv = await client.get(
        "/v1/cash/movements/export.csv", params={"from": hoy, "to": hoy}, cookies=cookies_a
    )
    assert "'=2+2" in csv.text and ",=2+2," not in csv.text


async def test_la_bolsa_de_propinas_y_la_deuda_por_http(client, cookies_a, lav):
    await _dia_con_plata(client, cookies_a, lav)
    hoy = _hoy_local().isoformat()
    bolsa = await client.get("/v1/cash/tips", params={"from": hoy, "to": hoy}, cookies=cookies_a)
    assert bolsa.status_code == 200, bolsa.text
    cuerpo = bolsa.json()
    assert (cuerpo["gross_cents"], cuerpo["commission_cents"], cuerpo["net_cents"]) == (
        100_000,
        0,
        100_000,
    )
    (linea,) = cuerpo["lines"]
    assert linea["plate_masked"] == "•••3CD" and "AB" not in linea["plate_masked"]
    deudas = await client.get("/v1/cash/debts", cookies=cookies_a)
    assert deudas.status_code == 200
    pagina = deudas.json()
    assert pagina["total"] == 1 and pagina["items"][0]["balance_cents"] == PRECIO_FIJO
    assert pagina["items"][0]["status"] == "FINALIZADO"
    assert pagina["items"][0]["total_cents"] == PRECIO_FIJO and pagina["has_more"] is False


# ── Cierres ──────────────────────────────────────────────────────────────────


def _cierre(lav: Lavadero, **extra) -> dict:
    return {
        "business_date": _hoy_local().isoformat(),
        "payment_method_id": str(lav.efectivo),
        "opening_cents": 0,
        "counted_cents": 0,
        **extra,
    }


async def test_cerrar_la_caja_guarda_lo_esperado_y_un_segundo_cierre_es_409(client, cookies_a, lav):
    await _dia_con_plata(client, cookies_a, lav)  # entra 100_000 de propina en efectivo
    r = await _post(client, cookies_a, "/v1/cash/closings", _cierre(lav, counted_cents=90_000))
    assert r.status_code == 201, r.text
    cierre = r.json()
    assert cierre["expected_cents"] == 100_000 and cierre["difference_cents"] == -10_000
    otra = await _post(client, cookies_a, "/v1/cash/closings", _cierre(lav))
    assert otra.status_code == 409 and otra.json()["detail"]["code"] == "CLOSING_EXISTS"
    anulado = await _post(
        client,
        cookies_a,
        f"/v1/cash/closings/{cierre['id']}/void",
        {"reason": "Conté mal"},
    )
    assert anulado.status_code == 200 and anulado.json()["voided"] is True
    nuevo = await _post(client, cookies_a, "/v1/cash/closings", _cierre(lav, counted_cents=100_000))
    assert nuevo.status_code == 201 and nuevo.json()["difference_cents"] == 0
    dia = await client.get(
        "/v1/cash/day", params={"date": _hoy_local().isoformat()}, cookies=cookies_a
    )
    assert dia.json()["uses_closings"] is True


async def test_el_cierre_exige_la_clave_y_valida_los_importes(client, cookies_a, lav):
    sin_clave = await client.post("/v1/cash/closings", json=_cierre(lav), cookies=cookies_a)
    assert sin_clave.status_code == 422
    for campo in ("opening_cents", "counted_cents"):
        r = await _post(client, cookies_a, "/v1/cash/closings", _cierre(lav, **{campo: -1}))
        assert r.status_code == 422, campo
    ajeno = await _post(
        client, cookies_a, "/v1/cash/closings", _cierre(lav, payment_method_id=str(uuid.uuid4()))
    )
    assert ajeno.status_code == 404


# ── Permisos y aislamiento (A12) ─────────────────────────────────────────────


async def test_cada_ruta_de_la_caja_exige_su_permiso(client, db_session, tenant_a, lav):
    sin_permisos = await _empleado(db_session, tenant_a, "Sin permisos", {Permission.AGENDA_VER})
    solo_caja = await _empleado(db_session, tenant_a, "Solo caja", {Permission.CAJA_VER})
    cajero = await _empleado(
        db_session, tenant_a, "Cajero caja", {Permission.CAJA_VER, Permission.COBROS_REGISTRAR}
    )
    hoy = _hoy_local().isoformat()
    lecturas = [
        ("/v1/cash/day", {"date": hoy}),
        ("/v1/cash/movements", {"from": hoy, "to": hoy}),
        ("/v1/cash/movements/export.csv", {"from": hoy, "to": hoy}),
        ("/v1/cash/tips", {"from": hoy, "to": hoy}),
        ("/v1/cash/debts", {}),
    ]
    for ruta, params in lecturas:
        assert (await client.get(ruta, params=params, cookies=sin_permisos)).status_code == 403
        assert (await client.get(ruta, params=params, cookies=solo_caja)).status_code == 200, ruta
    # Cerrar suma COBROS_REGISTRAR: ver la caja no alcanza.
    assert (await _post(client, solo_caja, "/v1/cash/closings", _cierre(lav))).status_code == 403
    assert (await _post(client, cajero, "/v1/cash/closings", _cierre(lav))).status_code == 201
    # Propina y cobrar y entregar son cobros.
    job_id = await _terminado(lav)
    tip = {"occurred_at": _iso(HOY), "amount_cents": 1_000, "payment_method_id": str(lav.efectivo)}
    assert (await _post(client, solo_caja, f"/v1/jobs/{job_id}/tips", tip)).status_code == 403
    assert (await _post(client, cajero, f"/v1/jobs/{job_id}/tips", tip)).status_code == 200


async def test_sin_sesion_la_caja_es_401(client):
    assert (await client.get("/v1/cash/day", params={"date": "2026-09-21"})).status_code == 401
    assert (await client.get("/v1/cash/debts")).status_code == 401


async def test_b_no_ve_ni_toca_la_plata_de_a_y_el_404_es_identico(
    client, cookies_a, cookies_b, lav, owner_b, db_session, tenant_b
):
    cobrado = await _dia_con_plata(client, cookies_a, lav)
    hoy = _hoy_local().isoformat()
    # B ve su caja vacía, no la de A.
    dia = await client.get("/v1/cash/day", params={"date": hoy}, cookies=cookies_b)
    assert dia.json()["cash_cents"] == 0 and dia.json()["methods"] == []
    assert (await client.get("/v1/cash/debts", cookies=cookies_b)).json()["total"] == 0
    libro = await client.get(
        "/v1/cash/movements", params={"from": hoy, "to": hoy}, cookies=cookies_b
    )
    assert libro.json()["total"] == 0
    # B no puede dejar una propina ni cobrar y entregar sobre un job de A: el mismo 404.
    inexistente = uuid.uuid4()
    tip = {"occurred_at": _iso(HOY), "amount_cents": 1_000, "payment_method_id": str(lav.efectivo)}
    ajeno = await _post(client, cookies_b, f"/v1/jobs/{cobrado}/tips", tip)
    nada = await _post(client, cookies_b, f"/v1/jobs/{inexistente}/tips", tip)
    assert ajeno.status_code == nada.status_code == 404
    assert ajeno.json() == nada.json()
    cyd = {"occurred_at": _iso(HOY), "payment_method_id": str(lav.efectivo)}
    a2 = await _post(client, cookies_b, f"/v1/jobs/{cobrado}/charge-and-deliver", cyd)
    assert a2.status_code == 404
    # ni anular un cierre de A.
    cierre = (await _post(client, cookies_a, "/v1/cash/closings", _cierre(lav))).json()
    assert (
        await _post(client, cookies_b, f"/v1/cash/closings/{cierre['id']}/void", {"reason": "x"})
    ).status_code == 404
