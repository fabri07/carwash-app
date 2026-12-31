"""Cliente de la Cloud API de Meta (FASE-7C-CONTRATO §5).

Los errores se clasifican por el **código de Meta**, no solo por el HTTP: un límite de envío
llega también con 400. Ninguna excepción arrastra la de `httpx` (lleva la URL, y la del canje
lleva el app secret) ni el cuerpo de la respuesta (puede traer el número del cliente).
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from app.config.settings import get_settings

_BASE_URL = "https://graph.facebook.com"
_TIMEOUT = 20.0
_RATE_LIMIT_CODES = frozenset({4, 80007, 130429, 131048, 131056, 131064})
_TEMPLATE_CODES = frozenset({132001, 132015})
#: Token vencido (190) y las formas en que Meta dice que el negocio retiró el permiso.
_AUTH_CODES = frozenset({0, 10, 190, 131005, *range(200, 300)})
_PAYMENT_CODE = 131042
_TEMPLATE_EXISTS_SUBCODE = 2388024
#: Fallos en los que el pedido no llegó a salir.
_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


class MetaError(Exception):
    def __init__(self, code: int | None = None, subcode: int | None = None) -> None:
        super().__init__(f"Meta error {code}" if code is not None else "Meta error")
        self.code = code
        self.subcode = subcode


class MetaRetryable(MetaError):  # noqa: N818
    """Caída, límite de envío o error de conexión: reintentar más tarde."""


class MetaRejected(MetaError):  # noqa: N818
    """Meta lo rechazó y repetirlo daría lo mismo."""


class MetaUncertain(MetaError):  # noqa: N818
    """Se mandó y no se sabe si salió: no se reintenta solo."""


class MetaAuthError(MetaError):
    """El token no sirve: el negocio tiene que volver a conectar."""


class MetaTemplateUnavailable(MetaError):  # noqa: N818
    """La plantilla no está aprobada o está pausada."""


class MetaPaymentError(MetaError):
    """La cuenta del negocio no tiene un medio de pago válido."""


#: Una cuenta admite hasta 6000 plantillas: 60 páginas de 100.
_MAX_PAGES = 60


@dataclass(frozen=True)
class Token:
    value: str
    expires_at: datetime | None


@dataclass(frozen=True)
class PhoneNumber:
    id: str
    display_phone: str
    verified_name: str


@dataclass(frozen=True)
class Template:
    name: str
    language: str
    status: str
    category: str


def _error_for(status: int, body: Any) -> MetaError:
    detail = body.get("error") if isinstance(body, dict) else None
    detail = detail if isinstance(detail, dict) else {}
    code, subcode = detail.get("code"), detail.get("error_subcode")
    kind: type[MetaError] = MetaRejected
    if code in _AUTH_CODES:
        kind = MetaAuthError
    elif code in _TEMPLATE_CODES:
        kind = MetaTemplateUnavailable
    elif code == _PAYMENT_CODE:
        kind = MetaPaymentError
    elif code in _RATE_LIMIT_CODES or status == 429 or status >= 500:
        kind = MetaRetryable
    return kind(code, subcode)


class MetaClient:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    async def _call(
        self,
        method: str,
        path: str,
        *,
        token: str | None = None,
        auth_scheme: str = "Bearer",
        headers: dict[str, str] | None = None,
        sending: bool = False,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """`sending`: un corte después de mandar deja el envío en duda."""
        url = f"{_BASE_URL}/{get_settings().META_GRAPH_VERSION}/{path}"
        headers = dict(headers or {})
        if token is not None:
            headers["Authorization"] = f"{auth_scheme} {token}"
        lost = MetaUncertain if sending else MetaRetryable
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT, transport=self._transport) as http:
                response = await http.request(method, url, headers=headers, **kwargs)
        except _NOT_SENT:
            raise MetaRetryable() from None
        except httpx.HTTPError:
            raise lost() from None
        try:
            body = response.json()
        except ValueError:
            body = None
        if response.is_success and isinstance(body, dict):
            return body
        if response.is_success:
            raise lost()
        raise _error_for(response.status_code, body)

    async def exchange_code(self, code: str) -> Token:
        settings = get_settings()
        body = await self._call(
            "GET",
            "oauth/access_token",
            params={
                "client_id": settings.META_APP_ID,
                "client_secret": settings.META_APP_SECRET,
                "code": code,
            },
        )
        seconds = body.get("expires_in")
        expires = datetime.now(UTC) + timedelta(seconds=int(seconds)) if seconds else None
        return Token(str(body["access_token"]), expires)

    async def phone_numbers(self, waba_id: str, token: str) -> list[PhoneNumber]:
        body = await self._call(
            "GET",
            f"{waba_id}/phone_numbers",
            token=token,
            params={"fields": "id,display_phone_number,verified_name"},
        )
        return [
            PhoneNumber(
                str(n["id"]),
                str(n.get("display_phone_number", "")),
                str(n.get("verified_name", "")),
            )
            for n in body.get("data", [])
        ]

    async def subscribe(self, waba_id: str, token: str) -> None:
        await self._call("POST", f"{waba_id}/subscribed_apps", token=token)

    async def unsubscribe(self, waba_id: str, token: str) -> None:
        await self._call("DELETE", f"{waba_id}/subscribed_apps", token=token)

    async def register(self, phone_number_id: str, token: str, pin: str) -> None:
        await self._call(
            "POST",
            f"{phone_number_id}/register",
            token=token,
            json={"messaging_product": "whatsapp", "pin": pin},
        )

    async def sync_coexistence(self, phone_number_id: str, token: str) -> None:
        """Obligatorio dentro de las 24 h de conectar un número en coexistencia."""
        rejected: MetaRejected | None = None
        for sync_type in ("smb_app_state_sync", "history"):
            try:
                await self._call(
                    "POST",
                    f"{phone_number_id}/smb_app_data",
                    token=token,
                    json={"messaging_product": "whatsapp", "sync_type": sync_type},
                )
            except MetaRejected as error:  # ya estaba hecha: la otra puede faltar
                rejected = error
        if rejected is not None:
            raise rejected

    async def upload_sample(self, png: bytes, token: str) -> str:
        """Carga reanudable: la cabecera de imagen de una plantilla pide un `header_handle`."""
        session = await self._call(
            "POST",
            f"{get_settings().META_APP_ID}/uploads",
            token=token,
            params={"file_length": str(len(png)), "file_type": "image/png"},
        )
        body = await self._call(
            "POST",
            str(session["id"]),  # entero: si trae `?sig=`, Meta lo exige
            token=token,
            auth_scheme="OAuth",
            headers={"file_offset": "0"},
            content=png,
        )
        return str(body["h"])

    async def create_template(self, waba_id: str, token: str, spec: dict[str, Any]) -> None:
        try:
            await self._call("POST", f"{waba_id}/message_templates", token=token, json=spec)
        except MetaRejected as error:
            if error.subcode != _TEMPLATE_EXISTS_SUBCODE:
                raise

    async def templates(self, waba_id: str, token: str) -> list[Template]:
        params = {"fields": "name,status,category,language", "limit": "100"}
        found: list[Template] = []
        for _ in range(_MAX_PAGES):
            body = await self._call(
                "GET", f"{waba_id}/message_templates", token=token, params=params
            )
            found += [
                Template(
                    str(t.get("name", "")),
                    str(t.get("language", "")),
                    str(t.get("status", "")),
                    str(t.get("category", "")),
                )
                for t in body.get("data", [])
            ]
            # Con el cursor y no con `next`: el token no sale hacia una URL que no armamos.
            paging = body.get("paging") or {}
            after = (paging.get("cursors") or {}).get("after")
            if not paging.get("next") or not after:
                break
            params = {**params, "after": after}
        return found

    async def upload_media(self, phone_number_id: str, token: str, png: bytes) -> str:
        body = await self._call(
            "POST",
            f"{phone_number_id}/media",
            token=token,
            data={"messaging_product": "whatsapp"},
            files={"file": ("tarjeta.png", png, "image/png")},
        )
        return str(body["id"])

    async def send_template(
        self,
        phone_number_id: str,
        token: str,
        *,
        to: str,
        name: str,
        params: list[str],
        language: str = "es_AR",
        image_id: str | None = None,
    ) -> str:
        components: list[dict[str, Any]] = []
        if image_id is not None:
            image = {"type": "image", "image": {"id": image_id}}
            components.append({"type": "header", "parameters": [image]})
        components.append(
            {"type": "body", "parameters": [{"type": "text", "text": p} for p in params]}
        )
        body = await self._call(
            "POST",
            f"{phone_number_id}/messages",
            token=token,
            sending=True,
            json={
                "messaging_product": "whatsapp",
                "to": to,
                "type": "template",
                "template": {
                    "name": name,
                    "language": {"code": language},
                    "components": components,
                },
            },
        )
        try:
            return str(body["messages"][0]["id"])
        except (KeyError, IndexError, TypeError):
            raise MetaUncertain() from None
