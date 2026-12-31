"""Scrubbing de Sentry: la patente es el PII fuerte de este dominio (A13, parte local)."""

from app.observability import sentry

PATENTE = "AB123CD"


def test_patente_redactada_en_headers_query_body_vars_breadcrumbs_y_extra():
    event = {
        "request": {
            "headers": {"X-Custom": PATENTE, "Cookie": "access_token=x", "Accept": "json"},
            "query_string": f"q={PATENTE}",
            "data": {"valor": PATENTE, "size": "ok"},
        },
        "exception": {"values": [{"stacktrace": {"frames": [{"vars": {"x": f"auto {PATENTE}"}}]}}]},
        "breadcrumbs": {"values": [{"data": {"url": f"/v1/x?p={PATENTE}"}}]},
        "extra": {"patente": "cualquier cosa", "dni_like": "30123456"},
    }
    out = sentry._scrub_event(event, {})
    req = out["request"]
    assert req["headers"]["X-Custom"] == "[Filtered]"
    assert req["headers"]["Cookie"] == "[Filtered]"
    assert req["headers"]["Accept"] == "json"
    assert req["query_string"] == "[Filtered]"
    assert req["data"] == {"valor": "[Filtered]", "size": "ok"}
    assert out["exception"]["values"][0]["stacktrace"]["frames"][0]["vars"]["x"] == "[Filtered]"
    assert out["breadcrumbs"]["values"][0]["data"]["url"] == "[Filtered]"
    assert out["extra"] == {"patente": "[Filtered]", "dni_like": "[Filtered]"}
    assert PATENTE not in repr(out)


def test_formato_viejo_de_patente_y_body_crudo():
    out = sentry._scrub_event({"request": {"data": "patente ABC123 en texto"}}, {})
    assert out["request"]["data"] == "[Filtered]"


def test_query_sin_pii_se_conserva():
    out = sentry._scrub_event({"request": {"query_string": "limit=50"}}, {})
    assert out["request"]["query_string"] == "limit=50"


def test_traces_sampler_compara_path_exacto():
    assert sentry._traces_sampler({"asgi_scope": {"method": "OPTIONS", "path": "/v1/x"}}) == 0.0
    assert sentry._traces_sampler({"asgi_scope": {"method": "GET", "path": "/health"}}) == 0.0
    assert sentry._traces_sampler({"transaction_context": {"name": "GET /ready"}}) == 0.0
    tasa = sentry._traces_sampler({"transaction_context": {"name": "GET /health-scores/1"}})
    assert tasa > 0.0


def test_init_sin_dsn_es_no_op(settings_env):
    settings_env(APP_ENV="production", SENTRY_DSN="")
    sentry.init_sentry("web")
    assert sentry._resolve_release()


def test_texto_libre_de_los_costos_y_nombre_del_personal_se_redactan():
    """F7B: descripción del gasto, concepto del retiro, notas y nombre de la persona."""
    out = sentry._scrub_event(
        {
            "extra": {
                "description": "Shampoo",
                "concept": "Retiro",
                "notes": "[anulado: error]",
                "employee_name": "Ana",
                "category": "Insumos",
            }
        },
        {},
    )
    assert out["extra"] == {
        "description": "[Filtered]",
        "concept": "[Filtered]",
        "notes": "[Filtered]",
        "employee_name": "[Filtered]",
        "category": "Insumos",
    }


def test_la_query_de_un_breadcrumb_http_no_viaja():
    """El canje de Meta lleva el app secret en la query (7C.4)."""
    crumb = {"data": {"http.query": "client_secret=abc", "url": "https://graph.facebook.com/x"}}
    event = sentry._scrub_event({"breadcrumbs": {"values": [crumb]}}, {})
    assert event is not None
    assert "abc" not in str(event)


def test_los_datos_de_meta_no_viajan():
    """7C.4: teléfono del webhook (`wa_id`, `from`, `to`), token y PIN del número."""
    out = sentry._scrub_event(
        {
            "extra": {
                "wa_id": "5493510000001",
                "from": "5493510000001",
                "to": "+5493510000001",
                "access_token": "EAAG",
                "pin": "123456",
                "total": "3",
                "stopped": "no",
            }
        },
        {},
    )
    assert out is not None
    assert out["extra"] == {
        "wa_id": "[Filtered]",
        "from": "[Filtered]",
        "to": "[Filtered]",
        "access_token": "[Filtered]",
        "pin": "[Filtered]",
        "total": "3",
        "stopped": "no",
    }


def test_el_cuerpo_de_un_webhook_no_viaja():
    """Trae el teléfono del cliente en varios campos (`recipient_id`, entre otros)."""
    out = sentry._scrub_event(
        {
            "request": {
                "url": "https://api.example.com/v1/webhooks/whatsapp",
                "data": {"entry": [{"id": "1", "algo": "5493510000001"}]},
            },
            "extra": {"recipient_id": "5493510000001"},
        },
        {},
    )
    assert out is not None
    assert "5493510000001" not in str(out)
