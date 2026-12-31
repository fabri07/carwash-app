#!/bin/sh
# Despachador único del arranque (Dockerfile CMD y startCommand de railway.toml).
#
# En Véktor despachaba por rol (web/worker/beat) leyendo VEKTOR_RUNTIME,
# SERVICE_TYPE y RAILWAY_SERVICE_NAME. Acá hay dos procesos sobre la misma imagen:
# la API (por defecto) y el worker de avisos por WhatsApp (`SERVICE_ROLE=worker`).
set -eu

if [ "${SERVICE_ROLE:-web}" = "worker" ]; then
  exec python -m app.cli.notification_worker
fi

exec sh scripts/start_web.sh
