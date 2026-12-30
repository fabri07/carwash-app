"""FASE-7-CONTRATO §1 (PR 7.2): clientes y vehículos tienen la autorización del contrato.

Buscar y ver con `CLIENTES_VER`; crear, editar, corregir un auto y vincular con `CLIENTES_EDITAR`;
exportar el CSV (lleva PII) con `REPORTES_VER`. Sin permisos nuevos. Estático: sin base.
"""

from fastapi.routing import APIRoute

from app.domain.permissions import Permission
from app.main import create_app
from app.tests.meta.test_permisos import _autorizaciones

P = Permission
ESPERADO = {
    ("GET", "/v1/customers"): P.CLIENTES_VER,
    ("GET", "/v1/customers/{id}"): P.CLIENTES_VER,
    ("GET", "/v1/customers/{id}/jobs"): P.CLIENTES_VER,
    ("GET", "/v1/vehicles/lookup"): P.CLIENTES_VER,
    ("POST", "/v1/customers"): P.CLIENTES_EDITAR,
    ("PATCH", "/v1/customers/{id}"): P.CLIENTES_EDITAR,
    ("POST", "/v1/customers/{id}/vehicles"): P.CLIENTES_EDITAR,
    ("POST", "/v1/customers/{id}/vehicles/new"): P.CLIENTES_EDITAR,
    ("DELETE", "/v1/customers/{id}/vehicles/{vehicle_id}"): P.CLIENTES_EDITAR,
    ("PATCH", "/v1/vehicles/{id}"): P.CLIENTES_EDITAR,
    ("GET", "/v1/customers/export.csv"): P.REPORTES_VER,
    # F7C (FASE-7C-CONTRATO §4): ver la fidelidad del cliente. Ajustar y recalcular son del dueño
    # y están en `test_permisos_fidelidad.py`.
    ("GET", "/v1/customers/{id}/loyalty"): P.CLIENTES_VER,
    ("GET", "/v1/customers/{id}/consent"): P.CLIENTES_VER,
    ("PUT", "/v1/customers/{id}/consent"): P.CLIENTES_EDITAR,
}


def test_clientes_y_vehiculos_tienen_la_autorizacion_del_contrato():
    vistas = set()
    for ruta in create_app().routes:
        if not isinstance(ruta, APIRoute):
            continue
        for metodo in ruta.methods:
            clave = (metodo, ruta.path)
            if clave in ESPERADO:
                assert _autorizaciones(ruta.dependant) == {
                    ("permission", frozenset({ESPERADO[clave]}))
                }, clave
                vistas.add(clave)
    assert vistas == set(ESPERADO), "una ruta de clientes no existe o cambió de ruta"
    # Todo `/v1/customers` y `/v1/vehicles/*` de la F7 está en la tabla.
    todas = {
        (m, r.path)
        for r in create_app().routes
        if isinstance(r, APIRoute)
        and (r.path.startswith("/v1/customers") or r.path.startswith("/v1/vehicles/"))
        and not r.path.startswith("/v1/vehicles/{")  # sin ruta propia fuera de la tabla
        or (isinstance(r, APIRoute) and r.path == "/v1/vehicles/{id}")
        for m in r.methods
    }
    solo_dueno = {
        ("POST", "/v1/customers/{id}/loyalty/adjust"),
        ("POST", "/v1/customers/{id}/loyalty/recalculate"),
    }
    assert todas - solo_dueno <= set(ESPERADO)
