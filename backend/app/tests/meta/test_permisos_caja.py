"""FASE-7-CONTRATO §1 (PR 7.1): la caja tiene la autorización del contrato.

Ver el resumen, el libro, la bolsa de propinas y el "debe" es `CAJA_VER`; abrir o cerrar la caja
de un medio suma `COBROS_REGISTRAR`. Sin permisos nuevos. Estático: sin base.
"""

from fastapi.routing import APIRoute

from app.domain.permissions import Permission
from app.main import create_app
from app.tests.meta.test_permisos import _autorizaciones

P = Permission
ESPERADO = {
    ("GET", "/v1/cash/day"): {P.CAJA_VER},
    ("GET", "/v1/cash/movements"): {P.CAJA_VER},
    ("GET", "/v1/cash/movements/export.csv"): {P.CAJA_VER},
    ("GET", "/v1/cash/tips"): {P.CAJA_VER},
    ("GET", "/v1/cash/debts"): {P.CAJA_VER},
    # F7B: el resultado operativo es de quien ve reportes (D7B-8).
    ("GET", "/v1/cash/result"): {P.REPORTES_VER},
    ("GET", "/v1/cash/result/export.csv"): {P.REPORTES_VER},
    ("POST", "/v1/cash/closings"): {P.CAJA_VER, P.COBROS_REGISTRAR},
    ("POST", "/v1/cash/closings/{id}/void"): {P.CAJA_VER, P.COBROS_REGISTRAR},
}


def test_la_caja_tiene_la_autorizacion_del_contrato():
    vistas = set()
    for ruta in create_app().routes:
        if not isinstance(ruta, APIRoute):
            continue
        for metodo in ruta.methods:
            clave = (metodo, ruta.path)
            if clave in ESPERADO:
                assert _autorizaciones(ruta.dependant) == {
                    ("permission", frozenset(ESPERADO[clave]))
                }, clave
                vistas.add(clave)
    assert vistas == set(ESPERADO), "una ruta de la caja no existe o cambió de ruta"
    # Todo `/v1/cash` está en la tabla: una ruta nueva sin permiso declarado falla acá.
    todas = {
        (m, r.path)
        for r in create_app().routes
        if isinstance(r, APIRoute) and r.path.startswith("/v1/cash")
        for m in r.methods
    }
    assert todas <= set(ESPERADO)


def test_abrir_o_cerrar_la_caja_exige_idempotency_key():
    for ruta in create_app().routes:
        if not (isinstance(ruta, APIRoute) and ruta.path == "/v1/cash/closings"):
            continue
        cabeceras = {h.alias: h for h in ruta.dependant.header_params}
        assert cabeceras["Idempotency-Key"].field_info.is_required()
