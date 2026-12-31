"""
Sentry error tracking — init único + scrubbing.

Portado de Véktor. En la Fase 2 hay un solo proceso (web). DSN vacío (default) =
SDK deshabilitado (no-op): Sentry nunca debe poder tumbar el boot.

`send_default_pii=False` reduce lo que el SDK agrega automáticamente, pero
NO filtra lo que el código de la app agrega explícitamente (variables
locales del stacktrace, breadcrumbs, headers, extra). El `before_send`
(`_scrub_event`) es la capa que cubre eso — activa desde el día 1, no
diferida.

Cambio de vocabulario respecto de Véktor: fuera `cuit`, `monto`,
`supplier_name`, `nombre_proveedor`; dentro `patente`, `dominio`, `telefono`,
`nombre_cliente`. `_CUIT_VALUE_RE` se reemplaza por `_PATENTE_VALUE_RE`: **la
patente es el PII fuerte de este dominio**. El scrubber del frontend
(`sentryScrub.ts`) tiene que coincidir con este.

Usage:
    from app.observability.sentry import init_sentry
    init_sentry("web")
"""

import os
import re
from typing import Any, Literal, cast

import sentry_sdk
from sentry_sdk.integrations.fastapi import FastApiIntegration
from sentry_sdk.integrations.starlette import StarletteIntegration
from sentry_sdk.types import Event, Hint, SamplingContext

from app.config.settings import get_settings
from app.domain.booking_code import CODE_ALPHABET
from app.domain.loyalty import REWARD_CODE_LENGTH, REWARD_CODE_PREFIX
from app.observability.logger import get_logger

logger = get_logger(__name__)

_REDACTED = "[Filtered]"

# Nombres de campo que nunca deben viajar a Sentry en texto plano. Cubre auth,
# identificadores personales (patente, DNI, contacto) y datos de clientes.
_SENSITIVE_KEY_RE = re.compile(
    r"(authoriz|token|password|cookie|secret|"
    r"patente|dominio|dni|email|phone|telefono|"
    r"amount|customer_name|nombre_cliente|"
    # F7B: texto libre de los costos y el nombre del personal (PII de terceros).
    r"description|concept|notes|employee_name)",
    re.IGNORECASE,
)
# F7C §9: nombre, código de premio y motivos. Por nombre **exacto**: `status_code` se conserva.
# 7C.4: el teléfono como lo nombra Meta y el PIN del número, también por nombre exacto.
_SENSITIVE_EXACT_KEYS = frozenset(
    {"code", "reason", "name", "text", "reward_text", "wa_id", "from", "to", "pin", "recipient_id"}
)
_SENSITIVE_QUERY_RE = re.compile(r"(?:^|&)(?:code|reason|name|text)=", re.IGNORECASE)
_REWARD_CODE_RE = re.compile(rf"\b{REWARD_CODE_PREFIX}[{CODE_ALPHABET}]{{{REWARD_CODE_LENGTH}}}\b")
#: El mensaje de un error de base trae los parámetros y la fila: no viaja.
_DB_MODULES = ("sqlalchemy", "asyncpg", "psycopg2", "sqlite3")
# Red de seguridad adicional por VALOR, para el caso de una clave genérica
# (ej. `value`, `x`) que en los hechos contiene una patente o un DNI.
# Patente: formato Mercosur `AA123BB` y formato viejo `AAA123`.
_PATENTE_VALUE_RE = re.compile(
    r"\b(?:[A-Z]{2}\s?\d{3}\s?[A-Z]{2}|[A-Z]{3}\s?\d{3})\b", re.IGNORECASE
)
_DNI_VALUE_RE = re.compile(r"\b\d{7,8}\b")


def _contains_pii_value(value: str) -> bool:
    return bool(
        _PATENTE_VALUE_RE.search(value)
        or _DNI_VALUE_RE.search(value)
        or _REWARD_CODE_RE.search(value)
    )


def _redact_value(key: str, value: Any) -> Any:
    if _SENSITIVE_KEY_RE.search(key) or key.lower() in _SENSITIVE_EXACT_KEYS:
        return _REDACTED
    if isinstance(value, dict):
        return _scrub_mapping(value)
    if isinstance(value, list):
        return [_redact_value("", item) for item in value]
    if isinstance(value, str) and _contains_pii_value(value):
        return _REDACTED
    return value


def _scrub_mapping(data: dict[str, Any]) -> dict[str, Any]:
    return {key: _redact_value(key, value) for key, value in data.items()}


def _drop_http_query(data: dict[str, Any]) -> dict[str, Any]:
    """La query de una llamada saliente puede llevar secretos (el canje de Meta)."""
    return {k: _REDACTED if k in ("http.query", "url.query") else v for k, v in data.items()}


def _scrub_event(event: Event, hint: Hint) -> Event | None:
    """before_send: scrubbing propio, capa aparte de `send_default_pii=False`."""
    request = event.get("request")
    if isinstance(request, dict):
        headers = request.get("headers")
        if isinstance(headers, dict):
            request["headers"] = _scrub_mapping(headers)
        query_string = request.get("query_string")
        if isinstance(query_string, str) and (
            _SENSITIVE_KEY_RE.search(query_string)
            or _SENSITIVE_QUERY_RE.search(query_string)
            or _contains_pii_value(query_string)
        ):
            request["query_string"] = _REDACTED
        data = request.get("data")
        if data and "/v1/webhooks/" in str(request.get("url", "")):
            # Lo de Meta trae teléfonos y mensajes con nombres de campo que cambian.
            request["data"] = _REDACTED
        elif isinstance(data, dict):
            request["data"] = _scrub_mapping(data)
        elif isinstance(data, str) and _contains_pii_value(data):
            request["data"] = _REDACTED

    exception = event.get("exception")
    if isinstance(exception, dict):
        for exc_value in exception.get("values") or []:
            if str(exc_value.get("module") or "").startswith(_DB_MODULES):
                exc_value["value"] = _REDACTED
            stacktrace = exc_value.get("stacktrace") or {}
            for frame in stacktrace.get("frames") or []:
                frame_vars = frame.get("vars")
                if isinstance(frame_vars, dict):
                    frame["vars"] = _scrub_mapping(frame_vars)

    breadcrumbs = event.get("breadcrumbs")
    if isinstance(breadcrumbs, dict):
        for crumb in breadcrumbs.get("values") or []:
            data = crumb.get("data")
            if isinstance(data, dict):
                crumb["data"] = _scrub_mapping(_drop_http_query(data))
            # Los breadcrumbs de logging traen el evento renderizado en `message`.
            message = crumb.get("message")
            if isinstance(message, str) and (
                _SENSITIVE_KEY_RE.search(message) or _contains_pii_value(message)
            ):
                crumb["message"] = _REDACTED

    extra = event.get("extra")
    if isinstance(extra, dict):
        event["extra"] = _scrub_mapping(extra)

    return event


def _resolve_release() -> str:
    # Railway expone el SHA del commit automáticamente en cada deploy.
    return os.getenv("RAILWAY_GIT_COMMIT_SHA") or os.getenv("GIT_SHA") or "unknown"


_EXCLUDED_PATHS = ("/health", "/ready")


def _scrub_transaction(event: Event, hint: Hint) -> Event | None:
    """Las trazas no pasan por `before_send`: la query string y los datos de cada span."""
    _scrub_event(event, hint)
    for span in cast(list[dict[str, Any]], event.get("spans") or []):
        data = span.get("data")
        if isinstance(data, dict):
            span["data"] = _scrub_mapping(_drop_http_query(data))
        description = span.get("description")
        if isinstance(description, str) and "?" in description:
            span["description"] = description.split("?", 1)[0]
    return event


def _traces_sampler(sampling_context: SamplingContext) -> float:
    """
    Excluye health checks y preflight CORS del sampling de performance.

    Comparación EXACTA de path, nunca substring: en Véktor `"/health" in name`
    también matcheaba `/api/v1/health-scores/...` (rutas de negocio reales),
    apagándoles el sampling de performance por completo.
    """
    settings = get_settings()

    asgi_scope = sampling_context.get("asgi_scope")
    if isinstance(asgi_scope, dict):
        if asgi_scope.get("method") == "OPTIONS":
            return 0.0
        if asgi_scope.get("path") in _EXCLUDED_PATHS:
            return 0.0

    transaction_context = sampling_context.get("transaction_context") or {}
    name = str(transaction_context.get("name") or "")
    # Formato "METHOD /path" (ej. "GET /health") — comparar el path exacto
    # tras el primer espacio, no una substring del nombre completo.
    _, _, path = name.partition(" ")
    if path in _EXCLUDED_PATHS:
        return 0.0

    return settings.SENTRY_TRACES_SAMPLE_RATE


def init_sentry(service: Literal["web", "worker"]) -> None:
    settings = get_settings()

    if not settings.SENTRY_DSN:
        logger.info("sentry.disabled", service=service)
        if settings.is_production:
            logger.warning("sentry.disabled_in_production", service=service)
        return

    _start_sdk(service)


def sdk_options(service: Literal["web", "worker"]) -> dict[str, Any]:
    """Opciones de `sentry_sdk.init`, separadas para poder verificarlas sin DSN."""
    settings = get_settings()
    return {
        "dsn": settings.SENTRY_DSN,
        "environment": settings.APP_ENV,
        "release": _resolve_release(),
        "sample_rate": 1.0,  # errores: 100% (independiente del sampling de performance)
        "traces_sampler": _traces_sampler,
        "send_default_pii": False,
        # H3: las variables locales del stacktrace traen contraseñas en claro (el
        # `body` del login, el `plain` de `verify_password`). El scrubbing por nombre
        # no alcanza: una variable `x` con la contraseña pasaría. No se mandan.
        "include_local_variables": False,
        "before_send": _scrub_event,
        "before_send_transaction": _scrub_transaction,
        "integrations": [FastApiIntegration(), StarletteIntegration()],
    }


def _start_sdk(
    service: Literal["web", "worker"],
) -> None:  # pragma: no cover  # requiere DSN real; ver A13
    # `is_initialized()` evita reinicializar/pisar el client ya activo.
    if sentry_sdk.is_initialized():
        return
    sentry_sdk.init(**sdk_options(service))
    sentry_sdk.set_tag("service", service)
