"""Hallazgos de `/code-review` sobre la 7C.1 que no tenían test. Datos sintéticos."""

import pytest

from app.application.services import LoyaltyService
from app.application.services.errors import OwnerRequiredError
from app.domain.exceptions import GuardFailedError

# ruff: noqa: F811  (el fixture importado se pide por nombre)
from app.tests.application._armado import T
from app.tests.application.test_fidelidad_service import (  # noqa: F401
    _avance,
    _k,
    _promo,
    _trabajo,
    lav,
)


async def test_reintentar_asignar_un_cliente_nuevo_no_lo_duplica(lav):
    job = await _trabajo(lav, cliente=None)
    creados = []

    async def crear():
        otro = await lav.clientes.resolve_by_phone(None, name="Cliente Nuevo")
        creados.append(otro.customer.id)
        return otro.customer.id

    clave = _k()
    for _ in range(2):
        await lav.jobs.assign_customer(
            job.id, crear, idempotency_key=clave, occurred_at=T, is_owner=False
        )
    assert len(creados) == 1


async def test_un_ajuste_no_abre_tarjetas_sin_tope(lav):
    promo = await _promo(lav)
    fid = LoyaltyService(lav.session, lav.tenant_id, lav.owner_id)
    with pytest.raises(GuardFailedError):
        await fid.adjust(lav.cliente, promo.id, delta=4 * 20 + 1, reason="error de dedo")
    assert await _avance(lav) == []


def test_lo_del_dueno_es_un_error_distinto_de_una_guarda():
    assert issubclass(OwnerRequiredError, GuardFailedError)


def test_los_errores_de_base_no_mandan_su_mensaje_a_sentry():
    from app.observability.sentry import _scrub_event  # noqa: PLC0415

    evento = {
        "exception": {
            "values": [
                {
                    "type": "IntegrityError",
                    "module": "sqlalchemy.exc",
                    "value": "DETAIL: Failing row contains (Zulema Sintetica)",
                },
                {"type": "ValueError", "module": "builtins", "value": "se conserva"},
            ]
        }
    }
    valores = _scrub_event(evento, {})["exception"]["values"]
    assert "Zulema" not in valores[0]["value"] and valores[1]["value"] == "se conserva"


@pytest.mark.parametrize("campo", ["code", "reason", "name", "text"])
def test_el_scrubbing_tapa_el_campo_aunque_venga_anidado(campo):
    from app.observability.sentry import _scrub_event  # noqa: PLC0415

    evento = {"request": {"data": {"rule": {campo: "Zulema"}, "status_code": 500}}}
    limpio = _scrub_event(evento, {})["request"]["data"]
    assert limpio["rule"][campo] == "[Filtered]" and limpio["status_code"] == 500
