"""FASE-7C-CONTRATO §4 y D7C-9 (PR 7C.1): fidelidad tiene la autorización del contrato.

Configurar, regalar y ajustar: **solo el dueño**. Ver clientes y premios: `CLIENTES_VER`. Canjear:
`COBROS_REGISTRAR`. Asignar cliente: `JOBS_OPERAR`. Resumen: `REPORTES_VER` (la lista de trabajos
lleva nombres y pide además `CLIENTES_VER`). Sin permisos nuevos. Estático: sin base.
"""

from fastapi.routing import APIRoute

from app.domain.permissions import Permission
from app.main import create_app
from app.tests.meta.test_permisos import _autorizaciones


def _permiso(*permisos: Permission) -> tuple[str, frozenset[Permission]]:
    return ("permission", frozenset(permisos))


DUENO = ("role", frozenset({"OWNER"}))
CLIENTES = _permiso(Permission.CLIENTES_VER)
CAJA = _permiso(Permission.COBROS_REGISTRAR)
OPERAR = _permiso(Permission.JOBS_OPERAR)
RESUMEN = _permiso(Permission.REPORTES_VER)

ESPERADO = {
    ("GET", "/v1/loyalty/promos"): DUENO,
    ("POST", "/v1/loyalty/promos"): DUENO,
    ("PATCH", "/v1/loyalty/promos/{id}"): DUENO,
    ("POST", "/v1/loyalty/promos/{id}/activate"): DUENO,
    ("POST", "/v1/loyalty/promos/{id}/deactivate"): DUENO,
    ("POST", "/v1/loyalty/promos/{id}/delete"): DUENO,
    ("GET", "/v1/loyalty/customers"): CLIENTES,
    ("GET", "/v1/loyalty/cards/{id}/image.png"): CLIENTES,
    ("GET", "/v1/customers/{id}/loyalty"): CLIENTES,
    ("POST", "/v1/customers/{id}/loyalty/adjust"): DUENO,
    ("POST", "/v1/customers/{id}/loyalty/recalculate"): DUENO,
    ("GET", "/v1/loyalty/rewards"): CLIENTES,
    ("POST", "/v1/loyalty/rewards"): DUENO,
    ("POST", "/v1/loyalty/rewards/{id}/void"): DUENO,
    ("GET", "/v1/loyalty/rewards/lookup"): CAJA,
    ("POST", "/v1/jobs/{id}/reward"): CAJA,
    ("POST", "/v1/jobs/{id}/reward/remove"): CAJA,
    ("POST", "/v1/jobs/{id}/customer"): OPERAR,
    ("GET", "/v1/loyalty/raffles"): DUENO,
    ("POST", "/v1/loyalty/raffles"): DUENO,
    ("GET", "/v1/loyalty/raffles/{id}/entries"): DUENO,
    ("POST", "/v1/loyalty/raffles/{id}/draw"): DUENO,
    ("POST", "/v1/loyalty/raffles/{id}/delete"): DUENO,
    ("GET", "/v1/loyalty/summary"): RESUMEN,
    ("GET", "/v1/loyalty/summary/jobs"): _permiso(Permission.REPORTES_VER, Permission.CLIENTES_VER),
}


def _es_de_fidelidad(path: str) -> bool:
    return (
        path.startswith("/v1/loyalty")
        or "/loyalty" in path
        or path.startswith("/v1/jobs/{id}/reward")
        or path == "/v1/jobs/{id}/customer"
    )


def _rutas() -> dict[tuple[str, str], APIRoute]:
    return {
        (m, r.path): r
        for r in create_app().routes
        if isinstance(r, APIRoute) and _es_de_fidelidad(r.path)
        for m in r.methods
    }


def test_la_fidelidad_tiene_la_autorizacion_del_contrato() -> None:
    rutas = _rutas()
    assert set(rutas) == set(ESPERADO), "una ruta de fidelidad no está en la tabla"
    for clave, ruta in rutas.items():
        assert _autorizaciones(ruta.dependant) == {ESPERADO[clave]}, clave


def test_toda_alta_o_accion_que_suma_exige_idempotency_key() -> None:
    for clave in (
        ("POST", "/v1/loyalty/promos"),
        ("POST", "/v1/loyalty/rewards"),
        ("POST", "/v1/customers/{id}/loyalty/adjust"),
        ("POST", "/v1/jobs/{id}/reward"),
        ("POST", "/v1/jobs/{id}/reward/remove"),
        ("POST", "/v1/jobs/{id}/customer"),
        ("POST", "/v1/loyalty/raffles"),
        ("POST", "/v1/loyalty/raffles/{id}/draw"),
    ):
        cabeceras = {h.alias: h for h in _rutas()[clave].dependant.header_params}
        assert cabeceras["Idempotency-Key"].field_info.is_required(), clave
