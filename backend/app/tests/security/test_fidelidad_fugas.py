"""El código de premio y los parámetros SQL no salen por las trazas ni por los logs."""

from app.observability.sentry import sdk_options
from app.persistence.db.engine import engine


def test_las_trazas_de_rendimiento_tambien_se_filtran():
    scrub = sdk_options("web")["before_send_transaction"]
    event = scrub(
        {
            "type": "transaction",
            "request": {"query_string": "code=P-ABC234", "method": "GET"},
            "spans": [{"data": {"http.query": "code=P-ABC234"}, "description": "GET /x?code=1"}],
        },
        {},
    )
    assert "P-ABC234" not in str(event)
    assert "code=1" not in str(event)


def test_el_engine_no_escribe_los_parametros_sql_en_los_errores():
    assert engine.sync_engine.hide_parameters
