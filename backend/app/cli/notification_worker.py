"""El proceso que manda los avisos por WhatsApp: `python -m app.cli.notification_worker`.

En Railway es un servicio aparte con `SERVICE_ROLE=worker` (ver `scripts/start.sh`). Responde
`/health` en `$PORT`. Sin las variables de Meta queda esperando, sin fallar.
"""

import asyncio
import contextlib
import json
import os
import signal
from datetime import UTC, datetime

from app.application.services.notification_sender import run_once
from app.bootstrap import enforce_safe_runtime_role
from app.config.settings import get_settings
from app.infrastructure.meta_whatsapp import MetaClient
from app.observability.logger import configure_logging, get_logger
from app.observability.sentry import init_sentry
from app.persistence.db.engine import engine
from app.persistence.db.session import async_session_factory

logger = get_logger(__name__)

INTERVAL_SECONDS = 15


async def _health(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    with contextlib.suppress(OSError, TimeoutError):
        await asyncio.wait_for(reader.readline(), timeout=5)
        body = json.dumps(
            {
                "status": "ok",
                "service": "worker",
                "environment": get_settings().APP_ENV,
                "commit": os.getenv("GIT_COMMIT_SHA", "unknown"),
            },
            separators=(",", ":"),
        ).encode()
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
            + body
        )
        await writer.drain()
    writer.close()


async def serve_health(port: int) -> asyncio.Server:
    return await asyncio.start_server(_health, "0.0.0.0", port)  # noqa: S104  # como la API


async def main() -> None:  # pragma: no cover  # el ciclo; `run_once` y `/health` se prueban
    configure_logging()
    init_sentry("worker")
    settings = get_settings()
    async with engine.connect() as conn:
        await enforce_safe_runtime_role(conn, settings.APP_ENV)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.set)
    server = await serve_health(int(os.getenv("PORT", "8000")))
    if not settings.whatsapp_configured:
        logger.warning("whatsapp.worker.not_configured")
    logger.info("whatsapp.worker.started", environment=settings.APP_ENV)
    while not stop.is_set():
        if settings.whatsapp_configured:
            try:
                await run_once(
                    async_session_factory,
                    MetaClient(),
                    now=datetime.now(UTC),
                    stop=stop.is_set,
                )
            except Exception as error:  # noqa: BLE001  # la base caída no mata al proceso
                logger.error("whatsapp.worker.loop_failed", error=type(error).__name__)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=INTERVAL_SECONDS)
    server.close()
    await engine.dispose()


if __name__ == "__main__":  # pragma: no cover  # punto de entrada del proceso
    asyncio.run(main())
