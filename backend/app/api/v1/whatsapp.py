"""WhatsApp del negocio — FASE-7C-CONTRATO §5. Todo es del dueño."""

import uuid
from collections.abc import Coroutine
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, status

from app.api.v1._shared import guard, once, taken
from app.api.v1.deps import DbSession, OwnerUser
from app.api.v1.errors import IDEMPOTENT_RESPONSES, ApiError
from app.api.v1.pagination import Paginacion
from app.application.services.notification_admin import NotificationAdminService
from app.application.services.whatsapp_service import WhatsappService
from app.config.settings import get_settings
from app.domain.enums import NotificationStatus
from app.domain.errors import ErrorCode
from app.domain.exceptions import GuardFailedError
from app.infrastructure import meta_whatsapp as meta
from app.persistence.models.user import User
from app.schemas.common import PaginatedResponse
from app.schemas.whatsapp import (
    AccountData,
    ConnectBody,
    NotificationResponse,
    WhatsappAccountResponse,
)

router = APIRouter()
notifications = APIRouter()

RequiredKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=200)]


def get_meta_client() -> meta.MetaClient:
    return meta.MetaClient()


Meta = Annotated[meta.MetaClient, Depends(get_meta_client)]


def _unavailable(message: str) -> ApiError:
    return ApiError(status.HTTP_503_SERVICE_UNAVAILABLE, ErrorCode.WHATSAPP_UNAVAILABLE, message)


def _require_platform() -> None:
    if not get_settings().whatsapp_configured:
        raise _unavailable("WhatsApp notices are not available right now.")


async def _guard[T](call: Coroutine[Any, Any, T]) -> T:
    try:
        return await guard(
            call, on_taken=taken(ErrorCode.WHATSAPP_NUMBER_TAKEN, "That WhatsApp number")
        )
    except GuardFailedError as exc:
        raise ApiError(
            status.HTTP_422_UNPROCESSABLE_CONTENT, ErrorCode.VALIDATION_ERROR, str(exc)
        ) from exc
    except (meta.MetaRetryable, meta.MetaUncertain) as exc:
        raise _unavailable("Meta did not answer. Try again in a few minutes.") from exc
    except meta.MetaError as exc:
        raise ApiError(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            ErrorCode.WHATSAPP_REJECTED,
            f"Meta rejected the request (code {exc.code}).",
        ) from exc


def _service(session: DbSession, user: User, client: meta.MetaClient) -> WhatsappService:
    return WhatsappService(session, user.tenant_id, user.id, client)


async def _account(service: WhatsappService) -> WhatsappAccountResponse:
    settings = get_settings()
    available = settings.whatsapp_configured
    account = await service.account()
    return WhatsappAccountResponse(
        available=available,
        app_id=settings.META_APP_ID if available else None,
        config_id=settings.META_CONFIG_ID if available else None,
        account=AccountData.of(account) if account else None,
    )


@router.get("/account", response_model=WhatsappAccountResponse)
async def get_account(user: OwnerUser, session: DbSession, client: Meta) -> WhatsappAccountResponse:
    return await _account(_service(session, user, client))


@router.post(
    "/account/connect", response_model=WhatsappAccountResponse, responses=IDEMPOTENT_RESPONSES
)
async def connect(
    body: ConnectBody,
    user: OwnerUser,
    session: DbSession,
    client: Meta,
    idempotency_key: RequiredKey,
) -> WhatsappAccountResponse:
    """Canjea el código del botón de Meta y deja el número listo para mandar avisos."""
    _require_platform()
    await once(session, user, idempotency_key, "whatsapp.connect")
    service = _service(session, user, client)
    await _guard(
        service.connect(
            code=body.code,
            waba_id=body.waba_id,
            phone_number_id=body.phone_number_id,
            coexistence=body.coexistence,
        )
    )
    return await _account(service)


@router.post(
    "/account/refresh", response_model=WhatsappAccountResponse, responses=IDEMPOTENT_RESPONSES
)
async def refresh(
    user: OwnerUser, session: DbSession, client: Meta, idempotency_key: RequiredKey
) -> WhatsappAccountResponse:
    """Vuelve a preguntar por las plantillas y crea las que falten."""
    _require_platform()
    await once(session, user, idempotency_key, "whatsapp.refresh")
    service = _service(session, user, client)
    await _guard(service.refresh())
    return await _account(service)


@router.post(
    "/account/disconnect", response_model=WhatsappAccountResponse, responses=IDEMPOTENT_RESPONSES
)
async def disconnect(
    user: OwnerUser, session: DbSession, client: Meta, idempotency_key: RequiredKey
) -> WhatsappAccountResponse:
    await once(session, user, idempotency_key, "whatsapp.disconnect")
    service = _service(session, user, client)
    await _guard(service.disconnect())
    return await _account(service)


@notifications.get("", response_model=PaginatedResponse[NotificationResponse])
async def list_notifications(
    user: OwnerUser,
    session: DbSession,
    page: Paginacion,
    status_filter: Annotated[NotificationStatus | None, Query(alias="status")] = None,
) -> PaginatedResponse[NotificationResponse]:
    """Los avisos, del más nuevo al más viejo."""
    lines, total = await NotificationAdminService(session, user.tenant_id, user.id).list(
        status_filter, limit=page.limit, offset=page.offset
    )
    return PaginatedResponse[NotificationResponse](
        items=[NotificationResponse.of(line) for line in lines],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@notifications.post(
    "/{id}/retry", response_model=NotificationResponse, responses=IDEMPOTENT_RESPONSES
)
async def retry_notification(
    id: uuid.UUID, user: OwnerUser, session: DbSession, idempotency_key: RequiredKey
) -> NotificationResponse:
    """Lo vuelve a encolar. `INCIERTO` puede llegar dos veces: la pantalla lo avisa."""
    await once(session, user, idempotency_key, "whatsapp.notification.retry")
    service = NotificationAdminService(session, user.tenant_id, user.id)
    return NotificationResponse.of(await _guard(service.retry(id)))
