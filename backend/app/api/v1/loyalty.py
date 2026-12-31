"""Fidelidad — FASE-7C-CONTRATO §4 (PR 7C.1).

Configurar promos, regalar, anular y ajustar es del dueño; ver clientes y premios, `CLIENTES_VER`;
buscar un código para canjear, `COBROS_REGISTRAR`; el resumen, `REPORTES_VER` (la lista de trabajos
lleva nombres y pide además `CLIENTES_VER`). Recurso ajeno o inexistente → el mismo 404. Canjear,
quitar el premio y asignar el cliente son acciones del trabajo: viven en `jobs.py`.
"""

import uuid
from collections.abc import Coroutine
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Response, status

from app.api.v1._shared import guard, once
from app.api.v1.deps import DbSession, OwnerUser, require_permission
from app.api.v1.errors import IDEMPOTENT_RESPONSES, ApiError
from app.api.v1.pagination import Paginacion
from app.application.services.card_image import card_picture
from app.application.services.loyalty_reports import (
    CustomerFilter,
    LoyaltyReportService,
    RewardFilter,
)
from app.application.services.loyalty_service import LoyaltyService
from app.application.services.raffle_service import RaffleService
from app.domain.errors import ErrorCode
from app.domain.exceptions import GuardFailedError
from app.domain.permissions import Permission
from app.persistence.models.user import User
from app.schemas.common import PaginatedResponse
from app.schemas.loyalty import (
    AdjustBody,
    CustomerLoyaltyResponse,
    DeletedPromoResponse,
    GrantRewardBody,
    LoyaltyCustomerResponse,
    ParticipantResponse,
    PromoCreateBody,
    PromoPatchBody,
    PromoResponse,
    RaffleCreateBody,
    RaffleResponse,
    RewardResponse,
    StampedJobResponse,
    StampedJobsResponse,
    SummaryResponse,
    VoidRewardBody,
)

ViewerUser = Annotated[User, Depends(require_permission(Permission.CLIENTES_VER))]
CashierUser = Annotated[User, Depends(require_permission(Permission.COBROS_REGISTRAR))]
ReporterUser = Annotated[User, Depends(require_permission(Permission.REPORTES_VER))]
#: La lista de trabajos del resumen lleva nombres de clientes.
NamedReportUser = Annotated[
    User, Depends(require_permission(Permission.REPORTES_VER, Permission.CLIENTES_VER))
]

RequiredKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=200)]
From = Annotated[date, Query(alias="from")]
To = Annotated[date, Query(alias="to")]
OptionalFrom = Annotated[date | None, Query(alias="from")]
OptionalTo = Annotated[date | None, Query(alias="to")]

RESPONSES: dict[int | str, dict[str, Any]] = {
    **IDEMPOTENT_RESPONSES,
    422: IDEMPOTENT_RESPONSES[404],
}

#: Cuelga de `/loyalty`.
router = APIRouter()
#: Cuelga de `/customers`: la fidelidad de un cliente.
customers = APIRouter()


async def guard_loyalty[T](call: Coroutine[Any, Any, T]) -> T:
    """`guard` de siempre (404 uniforme) más las guardas del dominio (422)."""
    try:
        return await guard(call)
    except GuardFailedError as exc:
        raise ApiError(
            status.HTTP_422_UNPROCESSABLE_CONTENT, ErrorCode.VALIDATION_ERROR, str(exc)
        ) from exc


def _service(session: DbSession, user: User) -> LoyaltyService:
    return LoyaltyService(session, user.tenant_id, user.id)


def _reports(session: DbSession, user: User) -> LoyaltyReportService:
    return LoyaltyReportService(session, user.tenant_id, user.id)


async def _promo(session: DbSession, user: User, promo_id: uuid.UUID) -> PromoResponse:
    service = _service(session, user)
    for promo, version, active in await service.list_promos():
        if promo.id == promo_id:
            return PromoResponse.of(promo, version, active, await service.open_cards(promo.id))
    return await guard_loyalty(_missing(service, promo_id))


async def _missing(service: LoyaltyService, promo_id: uuid.UUID) -> Any:
    await service.open_cards(promo_id)  # levanta el 404 de la promo


# ── Promos ───────────────────────────────────────────────────────────────────


@router.get("/promos", response_model=PaginatedResponse[PromoResponse], responses=RESPONSES)
async def list_promos(
    user: OwnerUser, session: DbSession, page: Paginacion
) -> PaginatedResponse[PromoResponse]:
    """Las promos (las eliminadas no salen), con su regla vigente."""
    service = _service(session, user)
    rows = await service.list_promos()
    return PaginatedResponse[PromoResponse](
        items=[
            PromoResponse.of(p, v, active, await service.open_cards(p.id))
            for p, v, active in rows[page.offset : page.offset + page.limit]
        ],
        total=len(rows),
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "/promos",
    response_model=PromoResponse,
    status_code=status.HTTP_201_CREATED,
    responses=RESPONSES,
)
async def create_promo(
    body: PromoCreateBody, user: OwnerUser, session: DbSession, idempotency_key: RequiredKey
) -> PromoResponse:
    await once(session, user, idempotency_key, "loyalty.promo.create")
    promo = await guard_loyalty(
        _service(session, user).create_promo(
            name=body.name, earn_type=body.earn_type, rule=body.rule.rule(), active=body.active
        )
    )
    return await _promo(session, user, promo.id)


@router.patch("/promos/{id}", response_model=PromoResponse, responses=RESPONSES)
async def update_promo(
    id: uuid.UUID, body: PromoPatchBody, user: OwnerUser, session: DbSession
) -> PromoResponse:
    """Cambiar la regla crea una versión: las tarjetas empezadas siguen con la anterior."""
    await guard_loyalty(
        _service(session, user).update_promo(id, name=body.name, rule=body.rule.rule())
    )
    return await _promo(session, user, id)


@router.post("/promos/{id}/activate", response_model=PromoResponse, responses=RESPONSES)
async def activate_promo(id: uuid.UUID, user: OwnerUser, session: DbSession) -> PromoResponse:
    await guard_loyalty(_service(session, user).activate(id))
    return await _promo(session, user, id)


@router.post("/promos/{id}/deactivate", response_model=PromoResponse, responses=RESPONSES)
async def deactivate_promo(id: uuid.UUID, user: OwnerUser, session: DbSession) -> PromoResponse:
    """No suma más; los premios ya ganados siguen valiendo."""
    await guard_loyalty(_service(session, user).deactivate(id))
    return await _promo(session, user, id)


@router.post("/promos/{id}/delete", response_model=DeletedPromoResponse, responses=RESPONSES)
async def delete_promo(id: uuid.UUID, user: OwnerUser, session: DbSession) -> DeletedPromoResponse:
    """La saca de la lista y descarta las tarjetas a medias. El historial queda."""
    discarded = await guard_loyalty(_service(session, user).delete_promo(id))
    return DeletedPromoResponse(discarded_cards=discarded)


# ── Clientes ─────────────────────────────────────────────────────────────────


@router.get(
    "/customers",
    response_model=PaginatedResponse[LoyaltyCustomerResponse],
    responses=RESPONSES,
)
async def list_loyalty_customers(
    user: ViewerUser,
    session: DbSession,
    page: Paginacion,
    filter: CustomerFilter = "TODOS",
    promo_id: uuid.UUID | None = None,
    date_from: OptionalFrom = None,
    date_to: OptionalTo = None,
    days: Annotated[int, Query(ge=1, le=3650)] = 30,
) -> PaginatedResponse[LoyaltyCustomerResponse]:
    """Avance por cliente. `VISITARON`/`VUELVEN` piden fechas; `INACTIVOS`/`POR_VENCER`, `days`."""
    result = await guard_loyalty(
        _reports(session, user).customers(
            filter,
            promo_id=promo_id,
            date_from=date_from,
            date_to=date_to,
            days=days,
            limit=page.limit,
            offset=page.offset,
        )
    )
    return PaginatedResponse[LoyaltyCustomerResponse](
        items=[LoyaltyCustomerResponse.of(c) for c in result.lines],
        total=result.total,
        limit=page.limit,
        offset=page.offset,
    )


async def _customer_loyalty(
    session: DbSession, user: User, customer_id: uuid.UUID
) -> CustomerLoyaltyResponse:
    service = _service(session, user)
    view = await guard_loyalty(service.customer_loyalty(customer_id))
    return CustomerLoyaltyResponse.of(view, await service.local_day())


@customers.get("/{id}/loyalty", response_model=CustomerLoyaltyResponse, responses=RESPONSES)
async def get_customer_loyalty(
    id: uuid.UUID, user: ViewerUser, session: DbSession
) -> CustomerLoyaltyResponse:
    """Las tarjetas y premios de un cliente."""
    return await _customer_loyalty(session, user, id)


@customers.post("/{id}/loyalty/adjust", response_model=CustomerLoyaltyResponse, responses=RESPONSES)
async def adjust_stamps(
    id: uuid.UUID,
    body: AdjustBody,
    user: OwnerUser,
    session: DbSession,
    idempotency_key: RequiredKey,
) -> CustomerLoyaltyResponse:
    """Carga o quita sellos a mano, con motivo (las tarjetas en papel, por ejemplo)."""
    await once(session, user, idempotency_key, "loyalty.adjust")
    await guard_loyalty(
        _service(session, user).adjust(id, body.promo_id, delta=body.delta, reason=body.reason)
    )
    return await _customer_loyalty(session, user, id)


@customers.post(
    "/{id}/loyalty/recalculate", response_model=CustomerLoyaltyResponse, responses=RESPONSES
)
async def recalculate_stamps(
    id: uuid.UUID, user: OwnerUser, session: DbSession
) -> CustomerLoyaltyResponse:
    """Vuelve a mirar los trabajos del cliente y agrega las diferencias. No reconstruye."""
    await guard_loyalty(_service(session, user).recalculate(id))
    return await _customer_loyalty(session, user, id)


# ── Premios ──────────────────────────────────────────────────────────────────


@router.get("/rewards", response_model=PaginatedResponse[RewardResponse], responses=RESPONSES)
async def list_rewards(
    user: ViewerUser,
    session: DbSession,
    page: Paginacion,
    status_filter: Annotated[RewardFilter | None, Query(alias="status")] = None,
    promo_id: uuid.UUID | None = None,
    date_from: OptionalFrom = None,
    date_to: OptionalTo = None,
) -> PaginatedResponse[RewardResponse]:
    result = await guard_loyalty(
        _reports(session, user).rewards(
            status_filter,
            promo_id=promo_id,
            date_from=date_from,
            date_to=date_to,
            limit=page.limit,
            offset=page.offset,
        )
    )
    return PaginatedResponse[RewardResponse](
        items=[RewardResponse.of_line(x) for x in result.lines],
        total=result.total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "/rewards",
    response_model=RewardResponse,
    status_code=status.HTTP_201_CREATED,
    responses=RESPONSES,
)
async def grant_reward(
    body: GrantRewardBody, user: OwnerUser, session: DbSession, idempotency_key: RequiredKey
) -> RewardResponse:
    """Un regalo a un cliente, o un vale para canjear con el código."""
    await once(session, user, idempotency_key, "loyalty.reward.grant")
    reward = await guard_loyalty(
        _service(session, user).grant_reward(
            customer_id=body.customer_id,
            transferable=body.transferable,
            kind=body.kind,
            value=body.value,
            service_id=body.service_id,
            text=body.text,
            expires_on=body.expires_on,
            reason=body.reason,
        )
    )
    return RewardResponse.of(reward)


@router.get("/rewards/lookup", response_model=RewardResponse, responses=RESPONSES)
async def lookup_reward(
    code: Annotated[str, Query(min_length=1, max_length=20)],
    user: CashierUser,
    session: DbSession,
) -> RewardResponse:
    """El premio de un código, para canjearlo al cobrar."""
    return RewardResponse.of(await guard_loyalty(_service(session, user).lookup(code)))


@router.post("/rewards/{id}/void", response_model=RewardResponse, responses=RESPONSES)
async def void_reward(
    id: uuid.UUID,
    body: VoidRewardBody,
    user: OwnerUser,
    session: DbSession,
    idempotency_key: RequiredKey,
) -> RewardResponse:
    await once(session, user, idempotency_key, "loyalty.reward.void")
    return RewardResponse.of(
        await guard_loyalty(_service(session, user).void_reward(id, reason=body.reason))
    )


# ── Sorteos ──────────────────────────────────────────────────────────────────


def _raffles(session: DbSession, user: User) -> RaffleService:
    return RaffleService(session, user.tenant_id, user.id)


async def _raffle(session: DbSession, user: User, raffle_id: uuid.UUID) -> RaffleResponse:
    lines = await _raffles(session, user).list_raffles()
    return next(RaffleResponse.of(x) for x in lines if x.raffle.id == raffle_id)


@router.get("/raffles", response_model=PaginatedResponse[RaffleResponse], responses=RESPONSES)
async def list_raffles(
    user: OwnerUser, session: DbSession, page: Paginacion
) -> PaginatedResponse[RaffleResponse]:
    """Los sorteos (los eliminados no salen), los más nuevos primero."""
    lines = await _raffles(session, user).list_raffles()
    return PaginatedResponse[RaffleResponse](
        items=[RaffleResponse.of(x) for x in lines[page.offset : page.offset + page.limit]],
        total=len(lines),
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "/raffles",
    response_model=RaffleResponse,
    status_code=status.HTTP_201_CREATED,
    responses=RESPONSES,
)
async def create_raffle(
    body: RaffleCreateBody, user: OwnerUser, session: DbSession, idempotency_key: RequiredKey
) -> RaffleResponse:
    await once(session, user, idempotency_key, "loyalty.raffle.create")
    raffle = await guard_loyalty(
        _raffles(session, user).create(
            name=body.name,
            date_from=body.date_from,
            date_to=body.date_to,
            min_visits=body.min_visits,
            kind=body.reward_kind,
            value=body.reward_value,
            service_id=body.reward_service_id,
            text=body.reward_text,
            reward_days=body.reward_days,
        )
    )
    return await _raffle(session, user, raffle.id)


@router.get(
    "/raffles/{id}/entries",
    response_model=PaginatedResponse[ParticipantResponse],
    responses=RESPONSES,
)
async def raffle_entries(
    id: uuid.UUID, user: OwnerUser, session: DbSession, page: Paginacion
) -> PaginatedResponse[ParticipantResponse]:
    """Antes de sortear, quiénes participarían hoy; después, los que participaron."""
    found = await guard_loyalty(_raffles(session, user).participants(id))
    return PaginatedResponse[ParticipantResponse](
        items=[ParticipantResponse.of(p) for p in found[page.offset : page.offset + page.limit]],
        total=len(found),
        limit=page.limit,
        offset=page.offset,
    )


@router.post("/raffles/{id}/draw", response_model=RaffleResponse, responses=RESPONSES)
async def draw_raffle(
    id: uuid.UUID, user: OwnerUser, session: DbSession, idempotency_key: RequiredKey
) -> RaffleResponse:
    """Sortea una sola vez, con el período terminado. El ganador recibe el premio."""
    await once(session, user, idempotency_key, "loyalty.raffle.draw")
    await guard_loyalty(_raffles(session, user).draw(id))
    return await _raffle(session, user, id)


@router.post("/raffles/{id}/delete", status_code=status.HTTP_204_NO_CONTENT, responses=RESPONSES)
async def delete_raffle(id: uuid.UUID, user: OwnerUser, session: DbSession) -> None:
    """Solo antes de sortear."""
    await guard_loyalty(_raffles(session, user).delete(id))


# ── Resumen ──────────────────────────────────────────────────────────────────


@router.get("/summary", response_model=SummaryResponse, responses=RESPONSES)
async def summary(
    user: ReporterUser,
    session: DbSession,
    date_from: From,
    date_to: To,
    promo_id: uuid.UUID | None = None,
) -> SummaryResponse:
    """Cada número tiene su lista y coincide con ella (definiciones en el contrato §4)."""
    return SummaryResponse.of(
        await guard_loyalty(
            _reports(session, user).summary(promo_id=promo_id, date_from=date_from, date_to=date_to)
        )
    )


@router.get("/summary/jobs", response_model=StampedJobsResponse, responses=RESPONSES)
async def stamped_jobs(
    user: NamedReportUser,
    session: DbSession,
    page: Paginacion,
    date_from: From,
    date_to: To,
    promo_id: uuid.UUID | None = None,
) -> StampedJobsResponse:
    """Los trabajos que forman la «plata de trabajos que sumaron»."""
    result = await guard_loyalty(
        _reports(session, user).stamped_jobs(
            promo_id=promo_id,
            date_from=date_from,
            date_to=date_to,
            limit=page.limit,
            offset=page.offset,
        )
    )
    return StampedJobsResponse(
        items=[StampedJobResponse.of(j) for j in result.lines],
        total=result.total,
        limit=page.limit,
        offset=page.offset,
        total_cents=result.total_cents,
    )


@router.get(
    "/cards/{id}/image.png",
    response_class=Response,
    responses=RESPONSES | {200: {"content": {"image/png": {}}}},
)
async def card_image(id: uuid.UUID, user: ViewerUser, session: DbSession) -> Response:
    """La tarjeta tal como le llega al cliente."""
    png = await guard(card_picture(session, user.tenant_id, id))
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, no-store"})
