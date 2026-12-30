"""Clientes y vehículos — FASE-7-CONTRATO §3.3 (PR 7.2).

Buscar y ver con `CLIENTES_VER`; crear, editar, corregir un auto y vincular con `CLIENTES_EDITAR`;
exportar el CSV (lleva teléfonos y patentes) con `REPORTES_VER`. Recurso ajeno o inexistente → el
mismo 404 (nunca 403). Un teléfono o una patente ya usados por otro registro vivo → 409
(`PHONE_TAKEN`, `PLATE_TAKEN`): no se fusionan clientes (D7-6). Todo importe, en centavos enteros.
"""

import csv
import io
import uuid
from collections.abc import Coroutine
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response, status

from app.api.v1._shared import guard
from app.api.v1.deps import DbSession, require_permission
from app.api.v1.errors import IDEMPOTENT_RESPONSES, ApiError
from app.api.v1.pagination import Paginacion
from app.application.services.consent_service import ConsentService
from app.application.services.crm_service import (
    CrmService,
    InvalidPhoneInputError,
    PhoneTakenError,
    PlateTakenError,
)
from app.domain.enums import ConsentSource
from app.domain.errors import ErrorCode
from app.domain.exceptions import GuardFailedError, InvalidPlateError
from app.domain.permissions import Permission
from app.persistence.models.user import User
from app.schemas.common import PaginatedResponse
from app.schemas.crm import (
    ConsentBody,
    ConsentResponse,
    CustomerCreateBody,
    CustomerPatchBody,
    CustomerResponse,
    HistoryLineResponse,
    LinkVehicleBody,
    NewVehicleBody,
    VehicleLookupResponse,
    VehiclePatchBody,
    VehicleResponse,
)

ViewerUser = Annotated[User, Depends(require_permission(Permission.CLIENTES_VER))]
EditorUser = Annotated[User, Depends(require_permission(Permission.CLIENTES_EDITAR))]
ReporterUser = Annotated[User, Depends(require_permission(Permission.REPORTES_VER))]

router = APIRouter()
vehicles = APIRouter()

#: Una celda que arranca con esto se ejecuta como fórmula al abrir el CSV en una planilla.
_FORMULA = ("=", "+", "-", "@", "\t", "\r")


async def guard_crm[T](call: Coroutine[Any, Any, T]) -> T:
    """`guard` de siempre (404 uniforme) más lo de clientes: teléfono o patente tomados (409),
    teléfono inválido (422 `INVALID_PHONE`) y las guardas del dominio (422)."""
    try:
        return await guard(call)
    except PhoneTakenError as exc:
        raise ApiError(status.HTTP_409_CONFLICT, ErrorCode.PHONE_TAKEN, str(exc)) from exc
    except PlateTakenError as exc:
        raise ApiError(status.HTTP_409_CONFLICT, ErrorCode.PLATE_TAKEN, str(exc)) from exc
    except InvalidPhoneInputError as exc:
        raise ApiError(
            status.HTTP_422_UNPROCESSABLE_CONTENT, ErrorCode.INVALID_PHONE, str(exc)
        ) from exc
    except (GuardFailedError, InvalidPlateError) as exc:
        raise ApiError(
            status.HTTP_422_UNPROCESSABLE_CONTENT, ErrorCode.VALIDATION_ERROR, str(exc)
        ) from exc


def _service(session: DbSession, user: User) -> CrmService:
    return CrmService(session, user.tenant_id, user.id)


def _safe(text: str | None) -> str:
    value = text or ""
    return "'" + value if value.startswith(_FORMULA) else value


def _pesos(cents: int) -> str:
    pesos, rest = divmod(abs(cents), 100)
    return f"{'-' if cents < 0 else ''}{pesos},{rest:02d}"


# ── Clientes: lectura ────────────────────────────────────────────────────────


@router.get("", response_model=PaginatedResponse[CustomerResponse], responses=IDEMPOTENT_RESPONSES)
async def search_customers(
    user: ViewerUser,
    session: DbSession,
    page: Paginacion,
    q: Annotated[str | None, Query(max_length=80)] = None,
) -> PaginatedResponse[CustomerResponse]:
    """Busca por nombre (sin tildes), teléfono (con o sin `+54 9`) o patente (cualquier formato).
    Sin texto, lista todos por nombre."""
    result = await guard_crm(
        _service(session, user).search(q, limit=page.limit, offset=page.offset)
    )
    return PaginatedResponse(
        items=[CustomerResponse.of(c) for c in result.cards],
        total=result.total,
        limit=page.limit,
        offset=page.offset,
    )


@router.get(
    "/export.csv", response_model=str, response_class=Response, responses=IDEMPOTENT_RESPONSES
)
async def export_customers(user: ReporterUser, session: DbSession) -> Response:
    """Todos los clientes con sus estadísticas (tope de 10 000 filas: `X-Truncated`)."""
    cards, truncated = await guard_crm(_service(session, user).export())
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(
        [
            "nombre",
            "telefono",
            "email",
            "patentes",
            "lavados",
            "facturado_centavos",
            "facturado_pesos",
            "ultima_visita",
            "deuda_centavos",
        ]
    )
    for card in cards:
        c, s = card.customer, card.stats
        writer.writerow(
            [
                _safe(c.name),
                c.phone_e164 or "",
                _safe(c.email),
                _safe(" ".join(v.plate or "" for v, _ in card.vehicles).strip()),
                s.washes,
                s.invoiced_cents,
                _pesos(s.invoiced_cents),
                s.last_visit_at.date().isoformat() if s.last_visit_at else "",
                s.debt_cents,
            ]
        )
    return Response(
        content="﻿" + out.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="clientes.csv"',
            "X-Truncated": "true" if truncated else "false",
        },
    )


@router.get("/{id}", response_model=CustomerResponse, responses=IDEMPOTENT_RESPONSES)
async def get_customer(id: uuid.UUID, user: ViewerUser, session: DbSession) -> CustomerResponse:
    """La ficha: datos, autos vigentes y estadísticas derivadas al leer."""
    return CustomerResponse.of(await guard_crm(_service(session, user).get(id)))


@router.get(
    "/{id}/jobs",
    response_model=PaginatedResponse[HistoryLineResponse],
    responses=IDEMPOTENT_RESPONSES,
)
async def customer_history(
    id: uuid.UUID, user: ViewerUser, session: DbSession, page: Paginacion
) -> PaginatedResponse[HistoryLineResponse]:
    """El historial de trabajos, del más reciente al más viejo."""
    lines, total = await guard_crm(
        _service(session, user).history(id, limit=page.limit, offset=page.offset)
    )
    return PaginatedResponse(
        items=[HistoryLineResponse.of(x) for x in lines],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


# ── Clientes: escritura ──────────────────────────────────────────────────────


@router.post(
    "",
    response_model=CustomerResponse,
    status_code=status.HTTP_201_CREATED,
    responses=IDEMPOTENT_RESPONSES,
)
async def create_customer(
    body: CustomerCreateBody, user: EditorUser, session: DbSession
) -> CustomerResponse:
    """Alta manual. El teléfono, si viene, tiene que ser un móvil argentino válido y no estar
    usado por otro cliente (409 `PHONE_TAKEN`)."""
    return CustomerResponse.of(
        await guard_crm(
            _service(session, user).create(
                name=body.name,
                phone=body.phone,
                email=body.email,
                notes=body.notes,
                channel=body.channel,
            )
        )
    )


@router.patch("/{id}", response_model=CustomerResponse, responses=IDEMPOTENT_RESPONSES)
async def update_customer(
    id: uuid.UUID, body: CustomerPatchBody, user: EditorUser, session: DbSession
) -> CustomerResponse:
    """Cambia nombre, teléfono, email o notas (solo lo que viene en el cuerpo)."""
    changes = body.model_dump(exclude_unset=True)
    return CustomerResponse.of(await guard_crm(_service(session, user).update(id, changes)))


@router.post("/{id}/vehicles", response_model=CustomerResponse, responses=IDEMPOTENT_RESPONSES)
async def link_vehicle(
    id: uuid.UUID, body: LinkVehicleBody, user: EditorUser, session: DbSession
) -> CustomerResponse:
    """Vincula un auto al cliente (idempotente). `is_primary` deja a los demás como secundarios."""
    return CustomerResponse.of(
        await guard_crm(
            _service(session, user).link_vehicle(id, body.vehicle_id, is_primary=body.is_primary)
        )
    )


@router.post(
    "/{id}/vehicles/new",
    response_model=CustomerResponse,
    status_code=status.HTTP_201_CREATED,
    responses=IDEMPOTENT_RESPONSES,
)
async def add_vehicle(
    id: uuid.UUID, body: NewVehicleBody, user: EditorUser, session: DbSession
) -> CustomerResponse:
    """Alta de un auto nuevo desde la ficha: lo crea y lo vincula. Una patente que ya existe es
    409 `PLATE_TAKEN` (se busca y se vincula con `POST /{id}/vehicles`)."""
    return CustomerResponse.of(
        await guard_crm(
            _service(session, user).add_vehicle(
                id,
                plate=body.plate,
                vehicle_size_id=body.vehicle_size_id,
                brand_model=body.brand_model,
                color=body.color,
                is_primary=body.is_primary,
            )
        )
    )


@router.delete(
    "/{id}/vehicles/{vehicle_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=IDEMPOTENT_RESPONSES,
)
async def unlink_vehicle(
    id: uuid.UUID, vehicle_id: uuid.UUID, user: EditorUser, session: DbSession
) -> Response:
    """Desvincula: cierra la vigencia. El auto no se borra."""
    await guard_crm(_service(session, user).unlink_vehicle(id, vehicle_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ── Vehículos ────────────────────────────────────────────────────────────────


@vehicles.get("/lookup", response_model=VehicleLookupResponse, responses=IDEMPOTENT_RESPONSES)
async def lookup_vehicle(
    plate: Annotated[str, Query(min_length=1, max_length=20)], user: ViewerUser, session: DbSession
) -> VehicleLookupResponse:
    """La búsqueda del operario: por patente, el auto, su cliente y su último trabajo."""
    return VehicleLookupResponse.of(await guard_crm(_service(session, user).lookup_vehicle(plate)))


@vehicles.patch("/{id}", response_model=VehicleResponse, responses=IDEMPOTENT_RESPONSES)
async def update_vehicle(
    id: uuid.UUID, body: VehiclePatchBody, user: EditorUser, session: DbSession
) -> VehicleResponse:
    """Corrige patente (el `id` no cambia), catálogo, texto libre y tamaño habitual."""
    changes = body.model_dump(exclude_unset=True)
    return VehicleResponse.of(await guard_crm(_service(session, user).update_vehicle(id, changes)))


# ── Permiso para avisar por WhatsApp (F7C) ───────────────────────────────────


def _consent(session: DbSession, user: User) -> ConsentService:
    return ConsentService(session, user.tenant_id, user.id)


@router.get("/{id}/consent", response_model=ConsentResponse, responses=IDEMPOTENT_RESPONSES)
async def get_consent(id: uuid.UUID, user: ViewerUser, session: DbSession) -> ConsentResponse:
    service = _consent(session, user)
    customer = await guard_crm(service.require_customer(id))
    return ConsentResponse.of(await service.state(customer))


@router.put("/{id}/consent", response_model=ConsentResponse, responses=IDEMPOTENT_RESPONSES)
async def set_consent(
    id: uuid.UUID, body: ConsentBody, user: EditorUser, session: DbSession
) -> ConsentResponse:
    """La ficha: única que revierte una baja. Repetirlo no cambia nada."""
    service = _consent(session, user)
    customer = await guard_crm(service.require_customer(id))
    last = await service.state(customer)
    if last is None or last.granted != body.granted or last.source == ConsentSource.BAJA:
        await guard_crm(service.record(customer, body.granted, ConsentSource.FICHA))
    return ConsentResponse.of(await service.state(customer))
