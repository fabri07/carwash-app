"""Un Meta de mentira: registra cada llamada y falla donde el test le pida."""

from datetime import UTC, datetime, timedelta
from typing import Any

from app.infrastructure import meta_whatsapp as meta

TOKEN = "token-inventado"
NUMERO = meta.PhoneNumber("PNID-1", "+54 9 11 0000-0001", "Lavadero Prueba")


class MetaFalso:
    def __init__(self) -> None:
        self.llamadas: list[tuple[Any, ...]] = []
        self.fallas: dict[str, meta.MetaError] = {}
        self.numeros = [NUMERO]
        self.plantillas: dict[str, meta.Template] = {}
        self.vence = datetime.now(UTC) + timedelta(days=60)
        self.enviados: list[dict[str, Any]] = []

    def _anotar(self, nombre: str, *datos: Any) -> None:
        self.llamadas.append((nombre, *datos))
        if nombre in self.fallas:
            raise self.fallas[nombre]

    def nombres(self) -> list[str]:
        return [c[0] for c in self.llamadas]

    async def exchange_code(self, code: str) -> meta.Token:
        self._anotar("exchange_code", code)
        return meta.Token(TOKEN, self.vence)

    async def phone_numbers(self, waba_id: str, token: str) -> list[meta.PhoneNumber]:
        self._anotar("phone_numbers", waba_id)
        return self.numeros

    async def subscribe(self, waba_id: str, token: str) -> None:
        self._anotar("subscribe", waba_id)

    async def unsubscribe(self, waba_id: str, token: str) -> None:
        self._anotar("unsubscribe", waba_id)

    async def register(self, phone_number_id: str, token: str, pin: str) -> None:
        self._anotar("register", phone_number_id, pin)

    async def sync_coexistence(self, phone_number_id: str, token: str) -> None:
        self._anotar("sync_coexistence", phone_number_id)

    async def upload_sample(self, png: bytes, token: str) -> str:
        self._anotar("upload_sample")
        return "asa"

    async def create_template(self, waba_id: str, token: str, spec: dict[str, Any]) -> None:
        self._anotar("create_template", spec["name"], spec)
        self.plantillas.setdefault(
            spec["name"],
            meta.Template(spec["name"], spec["language"], "PENDING", spec["category"]),
        )

    async def templates(self, waba_id: str, token: str) -> list[meta.Template]:
        self._anotar("templates", waba_id)
        return list(self.plantillas.values())

    async def upload_media(self, phone_number_id: str, token: str, png: bytes) -> str:
        self._anotar("upload_media")
        return "media-1"

    async def send_template(self, phone_number_id: str, token: str, **datos: Any) -> str:
        self._anotar("send_template", datos["name"])
        self.enviados.append(datos)
        return f"wamid.{len(self.enviados)}"
