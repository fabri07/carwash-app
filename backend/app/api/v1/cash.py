"""Caja — FASE-7-CONTRATO §3.2 (PR 7.1).

Todo con `CAJA_VER`; abrir o cerrar la caja de un medio suma `COBROS_REGISTRAR`. El día es del
negocio (`tenants.timezone`), no del navegador. Recurso ajeno o inexistente → el mismo 404.
Todo importe viaja en **centavos enteros** (M9): el CSV agrega el importe en pesos con coma decimal
como columna aparte, para quien lo abre en una planilla.
"""

import csv
import datetime as dt
import io
import uuid
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Response, status

from app.api.v1.deps import DbSession, require_permission
from app.api.v1.errors import IDEMPOTENT_RESPONSES, ApiError
from app.api.v1.jobs import RequiredKey, guard_operation
from app.api.v1.pagination import Paginacion
from app.application.services.cash_service import CashService, ClosingExistsError
from app.domain.enums import CashMovementKind
from app.domain.errors import ErrorCode
from app.domain.permissions import Permission
from app.persistence.models.user import User
from app.schemas.cash import (
    CashDayResponse,
    CloseBody,
    ClosingResponse,
    DebtResponse,
    MovementResponse,
    TipsBagResponse,
    VoidClosingBody,
)
from app.schemas.common import PaginatedResponse

ViewerUser = Annotated[User, Depends(require_permission(Permission.CAJA_VER))]
CloserUser = Annotated[
    User, Depends(require_permission(Permission.CAJA_VER, Permission.COBROS_REGISTRAR))
]

router = APIRouter()

DateFrom = Annotated[dt.date, Query(alias="from")]
DateTo = Annotated[dt.date, Query(alias="to")]
#: Para quien abre el CSV en una planilla: una celda que arranca con esto se ejecuta como fórmula.
_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def _service(session: DbSession, user: User) -> CashService:
    return CashService(session, user.tenant_id, user.id)


def _safe(text: str) -> str:
    return "'" + text if text.startswith(_FORMULA) else text


def _pesos(cents: int) -> str:
    """`123456` → `1234,56`: enteros de punta a punta, la coma es solo presentación (M9)."""
    pesos, rest = divmod(abs(cents), 100)
    return f"{'-' if cents < 0 else ''}{pesos},{rest:02d}"


@router.get("/day", response_model=CashDayResponse, responses=IDEMPOTENT_RESPONSES)
async def get_day(date: dt.date, user: ViewerUser, session: DbSession) -> CashDayResponse:
    """Facturado, cobrado, propinas, comisiones, pendiente y caja por medio de un día."""
    return CashDayResponse.of(await guard_operation(_service(session, user).day(date)))


@router.get(
    "/movements",
    response_model=PaginatedResponse[MovementResponse],
    responses=IDEMPOTENT_RESPONSES,
)
async def list_movements(
    date_from: DateFrom,
    date_to: DateTo,
    user: ViewerUser,
    session: DbSession,
    page: Paginacion,
    payment_method_id: uuid.UUID | None = None,
    kind: CashMovementKind | None = None,
) -> PaginatedResponse[MovementResponse]:
    """El libro: movimientos vivos del rango (máximo 93 días), del más nuevo al más viejo."""
    result = await guard_operation(
        _service(session, user).movements(
            date_from,
            date_to,
            payment_method_id=payment_method_id,
            kind=kind,
            limit=page.limit,
            offset=page.offset,
        )
    )
    return PaginatedResponse(
        items=[MovementResponse.of(r) for r in result.rows],
        total=result.total,
        limit=page.limit,
        offset=page.offset,
    )


@router.get(
    "/movements/export.csv",
    response_model=str,
    response_class=Response,
    responses=IDEMPOTENT_RESPONSES,
)
async def export_movements(
    date_from: DateFrom,
    date_to: DateTo,
    user: ViewerUser,
    session: DbSession,
    payment_method_id: uuid.UUID | None = None,
    kind: CashMovementKind | None = None,
) -> Response:
    """Mismo filtro y orden que el libro, sin paginar (tope de 10 000 filas: `X-Truncated`)."""
    result = await guard_operation(
        _service(session, user).movements_for_csv(
            date_from, date_to, payment_method_id=payment_method_id, kind=kind
        )
    )
    zone = ZoneInfo(result.timezone)
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(
        [
            "fecha_hora_local",
            "medio",
            "tipo",
            "direccion",
            "importe_centavos",
            "importe_pesos",
            "comision_centavos",
            "job_id",
        ]
    )
    for row in result.rows:
        m, p = row.movement, row.payment
        when = m.occurred_at if m.occurred_at.tzinfo else m.occurred_at.replace(tzinfo=dt.UTC)
        writer.writerow(
            [
                when.astimezone(zone).strftime("%Y-%m-%d %H:%M:%S"),
                _safe(row.method_label),
                m.kind.value,
                m.direction.value,
                m.amount_cents,
                _pesos(m.amount_cents),
                p.commission_cents if p is not None else "",
                str(p.job_id) if p is not None and p.job_id is not None else "",
            ]
        )
    return Response(
        content="﻿" + out.getvalue(),  # BOM: Excel lee bien las tildes
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="caja_{date_from}_{date_to}.csv"',
            "X-Truncated": "true" if result.truncated else "false",
        },
    )


@router.get("/tips", response_model=TipsBagResponse, responses=IDEMPOTENT_RESPONSES)
async def get_tips(
    date_from: DateFrom, date_to: DateTo, user: ViewerUser, session: DbSession
) -> TipsBagResponse:
    """La bolsa común del período, por medio y con su neto (la reparte el dueño a mano)."""
    return TipsBagResponse.of(
        await guard_operation(_service(session, user).tips(date_from, date_to))
    )


@router.get(
    "/debts", response_model=PaginatedResponse[DebtResponse], responses=IDEMPOTENT_RESPONSES
)
async def list_debts(
    user: ViewerUser, session: DbSession, page: Paginacion
) -> PaginatedResponse[DebtResponse]:
    """Los jobs terminados con saldo > 0 ("debe"), del más viejo al más nuevo."""
    view = await guard_operation(
        _service(session, user).debts(limit=page.limit, offset=page.offset)
    )
    return PaginatedResponse(
        items=[DebtResponse.of(d) for d in view.lines],
        total=view.count,
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "/closings",
    response_model=ClosingResponse,
    status_code=status.HTTP_201_CREATED,
    responses=IDEMPOTENT_RESPONSES,
)
async def close_cash(
    body: CloseBody, user: CloserUser, session: DbSession, idempotency_key: RequiredKey
) -> ClosingResponse:
    """Cierra la caja de un medio en un día: guarda lo esperado **al cerrar** y la diferencia."""
    try:
        closing = await guard_operation(
            _service(session, user).close(
                business_date=body.business_date,
                payment_method_id=body.payment_method_id,
                opening_cents=body.opening_cents,
                counted_cents=body.counted_cents,
                notes=body.notes,
                idempotency_key=idempotency_key,
            )
        )
    except ClosingExistsError as exc:
        raise ApiError(status.HTTP_409_CONFLICT, ErrorCode.CLOSING_EXISTS, str(exc)) from exc
    return ClosingResponse.of(closing)


@router.post("/closings/{id}/void", response_model=ClosingResponse, responses=IDEMPOTENT_RESPONSES)
async def void_closing(
    id: uuid.UUID, body: VoidClosingBody, user: CloserUser, session: DbSession
) -> ClosingResponse:
    """Corregir un cierre = anularlo (con motivo) y cargar otro."""
    return ClosingResponse.of(
        await guard_operation(_service(session, user).void_closing(id, reason=body.reason))
    )
