"""FASE-7B-CONTRATO §2 y D7B-8 (PR 7B.1): los costos tienen la autorización del contrato.

Gastos: `GASTOS_REGISTRAR`. Retiros, personal y pagos al personal: **solo el dueño**. El resultado
(`/v1/cash/result`) está en `test_permisos_caja.py`. Sin permisos nuevos. Estático: sin base.
"""

from fastapi.routing import APIRoute

from app.domain.permissions import Permission
from app.main import create_app
from app.tests.meta.test_permisos import _autorizaciones

GASTOS = ("permission", frozenset({Permission.GASTOS_REGISTRAR}))
DUENO = ("role", frozenset({"OWNER"}))

ESPERADO = {
    ("POST", "/v1/expenses"): GASTOS,
    ("GET", "/v1/expenses"): GASTOS,
    ("GET", "/v1/expenses/categories"): GASTOS,
    ("GET", "/v1/expenses/export.csv"): GASTOS,
    ("POST", "/v1/expenses/{id}/void"): GASTOS,
    ("POST", "/v1/withdrawals"): DUENO,
    ("GET", "/v1/withdrawals"): DUENO,
    ("POST", "/v1/withdrawals/{id}/void"): DUENO,
    ("POST", "/v1/employees"): DUENO,
    ("GET", "/v1/employees"): DUENO,
    ("PATCH", "/v1/employees/{id}"): DUENO,
    ("POST", "/v1/employees/{id}/deactivate"): DUENO,
    ("POST", "/v1/employee-payments"): DUENO,
    ("GET", "/v1/employee-payments"): DUENO,
    ("POST", "/v1/employee-payments/{id}/pay"): DUENO,
    ("POST", "/v1/employee-payments/{id}/void"): DUENO,
}
PREFIJOS = ("/v1/expenses", "/v1/withdrawals", "/v1/employees", "/v1/employee-payments")


def _rutas() -> dict[tuple[str, str], APIRoute]:
    return {
        (m, r.path): r
        for r in create_app().routes
        if isinstance(r, APIRoute) and r.path.startswith(PREFIJOS)
        for m in r.methods
    }


def test_los_costos_tienen_la_autorizacion_del_contrato() -> None:
    rutas = _rutas()
    assert set(rutas) == set(ESPERADO), "una ruta de costos no está en la tabla (o ya no existe)"
    for clave, ruta in rutas.items():
        assert _autorizaciones(ruta.dependant) == {ESPERADO[clave]}, clave


def test_todo_alta_o_pago_de_costos_exige_idempotency_key() -> None:
    con_clave = {
        ("POST", "/v1/expenses"),
        ("POST", "/v1/withdrawals"),
        ("POST", "/v1/employee-payments"),
        ("POST", "/v1/employee-payments/{id}/pay"),
    }
    for clave in con_clave:
        cabeceras = {h.alias: h for h in _rutas()[clave].dependant.header_params}
        assert cabeceras["Idempotency-Key"].field_info.is_required(), clave
