"""Webhooks entrantes, sin sesión. El de WhatsApp se autentica con la firma de Meta."""

import hashlib
import hmac
import json
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, status
from pydantic import BaseModel

from app.api.rate_limit import limiter
from app.api.v1.errors import ApiError
from app.application.services.whatsapp_webhook import process
from app.config.settings import get_settings
from app.domain.errors import ErrorCode
from app.persistence.db.session import SessionFactory, get_session_factory

router = APIRouter()

#: Meta manda lotes: tope propio, mayor que el de un pedido común.
MAX_WEBHOOK_BODY_BYTES = 4 * 1024 * 1024


class Received(BaseModel):
    status: str = "ok"


def _signed(body: bytes, signature: str) -> bool:
    secret = get_settings().META_APP_SECRET
    if not secret:
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())


@router.get("/whatsapp", response_class=Response, responses={200: {"content": {"text/plain": {}}}})
async def verify(
    mode: Annotated[str, Query(alias="hub.mode")] = "",
    token: Annotated[str, Query(alias="hub.verify_token")] = "",
    challenge: Annotated[str, Query(alias="hub.challenge", max_length=200)] = "",
) -> Response:
    """Meta lo llama una vez, al configurar la dirección."""
    expected = get_settings().META_VERIFY_TOKEN
    if (
        not expected
        or mode != "subscribe"
        or not hmac.compare_digest(expected.encode(), token.encode())
    ):
        raise ApiError(status.HTTP_403_FORBIDDEN, ErrorCode.FORBIDDEN, "Verification failed.")
    return Response(challenge, media_type="text/plain")


@router.post("/whatsapp", response_model=Received)
@limiter.exempt  # type: ignore[untyped-decorator]  # slowapi no está tipado
async def receive(
    request: Request,
    factory: Annotated[SessionFactory, Depends(get_session_factory)],
) -> Received:
    """La firma se verifica sobre el cuerpo crudo, antes de leerlo o tocar la base."""
    body = await request.body()
    if not _signed(body, request.headers.get("x-hub-signature-256", "")):
        raise ApiError(
            status.HTTP_401_UNAUTHORIZED, ErrorCode.UNAUTHENTICATED, "Invalid signature."
        )
    try:
        payload = json.loads(body)
    except ValueError:
        return Received()
    await process(factory, payload)
    return Received()
