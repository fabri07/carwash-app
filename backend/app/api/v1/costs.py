"""Costos mínimos — FASE-7B-CONTRATO §2 (PR 7B.1): gastos, retiros, personal y sus pagos.

Permisos (D7B-8, sin permiso nuevo): gastos con `GASTOS_REGISTRAR`; retiros, personal y pagos al
personal **solo el dueño**. Sin permiso es 403 (F4 Y11) y un recurso de otro negocio, 404 uniforme.
Todo importe viaja en **centavos enteros** (R7); todo alta lleva `Idempotency-Key` y reenviarla
devuelve lo guardado (R5). Las colecciones usan el envelope único (ADR-0006).
"""

import csv
import io
import uuid
from collections.abc import Coroutine
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response, status

from app.api.v1._csv import pesos, safe
from app.api.v1.cash import DateFrom, DateTo
from app.api.v1.deps import DbSession, OwnerUser, require_permission
from app.api.v1.errors import IDEMPOTENT_RESPONSES, ApiError
from app.api.v1.jobs import RequiredKey, guard_operation
from app.api.v1.pagination import Paginacion
from app.application.services._egress import PaymentMethodNotForExpenseError
from app.application.services.expense_service import ExpenseService, WithdrawalService
from app.application.services.result_service import ResultService
from app.application.services.staff_service import (
    EmployeeNameTakenError,
    EmployeeService,
    StaffPaymentAlreadyPaidError,
    StaffPaymentService,
    TipPoolExceededError,
)
from app.domain.enums import StaffPaymentStatus
from app.domain.errors import ErrorCode
from app.domain.permissions import Permission
from app.domain.roles import Role
from app.persistence.models.user import User
from app.schemas.common import PaginatedResponse
from app.schemas.costs import (
    EmployeeBody,
    EmployeeResponse,
    EmployeeUpdateBody,
    ExpenseBody,
    ExpenseCategoryResponse,
    ExpenseResponse,
    PayBody,
    ResultResponse,
    StaffPaymentBody,
    StaffPaymentResponse,
    TipPoolExceededResponse,
    VoidBody,
    WithdrawalBody,
    WithdrawalResponse,
)

ExpenseUser = Annotated[User, Depends(require_permission(Permission.GASTOS_REGISTRAR))]
ResultUser = Annotated[User, Depends(require_permission(Permission.REPORTES_VER))]

expenses = APIRouter()
withdrawals = APIRouter()
employees = APIRouter()
staff_payments = APIRouter()
result = APIRouter()

#: Alta y pago de un reparto de propinas: el 422 puede traer cuánto queda en la bolsa.
TIP_SHARE_RESPONSES: dict[int | str, dict[str, Any]] = {
    **IDEMPOTENT_RESPONSES,
    422: {"model": TipPoolExceededResponse},
}


async def guard_costs[T](call: Coroutine[Any, Any, T]) -> T:
    """`guard_operation` más los errores propios de los costos: el medio que no admite egresos
    (422), el nombre repetido y el pago que ya salió (409)."""

    async def _run() -> T:
        try:
            return await call
        except PaymentMethodNotForExpenseError as exc:
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                ErrorCode.PAYMENT_METHOD_NOT_FOR_EXPENSE,
                str(exc),
            ) from exc
        except TipPoolExceededError as exc:
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                ErrorCode.TIP_POOL_EXCEEDED,
                str(exc),
                extra={"available_cents": exc.available_cents},
            ) from exc
        except (EmployeeNameTakenError, StaffPaymentAlreadyPaidError) as exc:
            raise ApiError(status.HTTP_409_CONFLICT, ErrorCode.CONFLICT, str(exc)) from exc

    return await guard_operation(_run())


def _csv_response(
    rows: list[list[Any]], header: list[str], filename: str, truncated: bool
) -> Response:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(header)
    writer.writerows(rows)
    return Response(
        content="﻿" + out.getvalue(),  # BOM: Excel lee bien las tildes
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Truncated": "true" if truncated else "false",
        },
    )


# ── /expenses ─────────────────────────────────────────────────────────────────


@expenses.post(
    "",
    response_model=ExpenseResponse,
    status_code=status.HTTP_201_CREATED,
    responses=IDEMPOTENT_RESPONSES,
)
async def create_expense(
    body: ExpenseBody, user: ExpenseUser, session: DbSession, idempotency_key: RequiredKey
) -> ExpenseResponse:
    """Carga un gasto: sale plata del medio elegido (una `SALIDA` en el libro de caja)."""
    service = ExpenseService(session, user.tenant_id, user.id)
    expense = await guard_costs(
        service.create(
            expense_date=body.expense_date,
            category=body.category,
            description=body.description,
            amount_cents=body.amount_cents,
            payment_method_id=body.payment_method_id,
            idempotency_key=idempotency_key,
        )
    )
    row = await guard_costs(service.row(expense.id))
    return ExpenseResponse.of(row)


@expenses.get("", response_model=PaginatedResponse[ExpenseResponse], responses=IDEMPOTENT_RESPONSES)
async def list_expenses(
    date_from: DateFrom,
    date_to: DateTo,
    user: ExpenseUser,
    session: DbSession,
    page: Paginacion,
    category: Annotated[str | None, Query(max_length=40)] = None,
) -> PaginatedResponse[ExpenseResponse]:
    """Los gastos del rango (máximo 93 días), del más nuevo al más viejo; los anulados se ven."""
    result = await guard_costs(
        ExpenseService(session, user.tenant_id, user.id).page(
            date_from, date_to, category=category, limit=page.limit, offset=page.offset
        )
    )
    return PaginatedResponse(
        items=[ExpenseResponse.of(r) for r in result.rows],
        total=result.total,
        limit=page.limit,
        offset=page.offset,
    )


@expenses.get(
    "/categories",
    response_model=PaginatedResponse[ExpenseCategoryResponse],
    responses=IDEMPOTENT_RESPONSES,
)
async def list_expense_categories(
    user: ExpenseUser, session: DbSession, page: Paginacion
) -> PaginatedResponse[ExpenseCategoryResponse]:
    """Las categorías ya usadas, de la más usada a la menos: sugerencias para el alta."""
    rows, total = await guard_costs(
        ExpenseService(session, user.tenant_id, user.id).categories(
            limit=page.limit, offset=page.offset
        )
    )
    return PaginatedResponse(
        items=[ExpenseCategoryResponse(category=c, uses=n) for c, n in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@expenses.get(
    "/export.csv", response_model=str, response_class=Response, responses=IDEMPOTENT_RESPONSES
)
async def export_expenses(
    date_from: DateFrom,
    date_to: DateTo,
    user: ExpenseUser,
    session: DbSession,
    category: Annotated[str | None, Query(max_length=40)] = None,
) -> Response:
    """Mismo filtro y orden que la lista, sin paginar (tope de 10 000 filas: `X-Truncated`)."""
    result = await guard_costs(
        ExpenseService(session, user.tenant_id, user.id).list_for_csv(
            date_from, date_to, category=category
        )
    )
    rows = [
        [
            r.expense.expense_date.isoformat(),
            safe(r.expense.category),
            safe(r.expense.description or ""),
            safe(r.method_label),
            r.expense.amount_cents,
            pesos(r.expense.amount_cents),
            "anulado" if r.expense.voided_at is not None else "vigente",
        ]
        for r in result.rows
    ]
    header = [
        "fecha",
        "categoria",
        "descripcion",
        "medio",
        "importe_centavos",
        "importe_pesos",
        "estado",
    ]
    return _csv_response(rows, header, f"gastos_{date_from}_{date_to}.csv", result.truncated)


@expenses.post("/{id}/void", response_model=ExpenseResponse, responses=IDEMPOTENT_RESPONSES)
async def void_expense(
    id: uuid.UUID, body: VoidBody, user: ExpenseUser, session: DbSession
) -> ExpenseResponse:
    """Corregir un gasto = anularlo (con motivo) y cargar otro. Su movimiento de caja se anula."""
    service = ExpenseService(session, user.tenant_id, user.id)
    expense = await guard_costs(service.void(id, reason=body.reason))
    return ExpenseResponse.of(await guard_costs(service.row(expense.id)))


# ── /withdrawals ──────────────────────────────────────────────────────────────


async def _withdrawal_row(service: WithdrawalService, withdrawal_id: uuid.UUID, day: Any) -> Any:
    return await guard_costs(service.row(withdrawal_id))


@withdrawals.post(
    "",
    response_model=WithdrawalResponse,
    status_code=status.HTTP_201_CREATED,
    responses=IDEMPOTENT_RESPONSES,
)
async def create_withdrawal(
    body: WithdrawalBody, user: OwnerUser, session: DbSession, idempotency_key: RequiredKey
) -> WithdrawalResponse:
    """Registra un retiro del dueño. **Nunca** entra al resultado: solo baja el disponible (R1)."""
    service = WithdrawalService(session, user.tenant_id, user.id)
    withdrawal = await guard_costs(
        service.create(
            withdrawal_date=body.withdrawal_date,
            concept=body.concept,
            amount_cents=body.amount_cents,
            payment_method_id=body.payment_method_id,
            idempotency_key=idempotency_key,
        )
    )
    return WithdrawalResponse.of(
        await _withdrawal_row(service, withdrawal.id, withdrawal.withdrawal_date)
    )


@withdrawals.get(
    "", response_model=PaginatedResponse[WithdrawalResponse], responses=IDEMPOTENT_RESPONSES
)
async def list_withdrawals(
    date_from: DateFrom, date_to: DateTo, user: OwnerUser, session: DbSession, page: Paginacion
) -> PaginatedResponse[WithdrawalResponse]:
    result = await guard_costs(
        WithdrawalService(session, user.tenant_id, user.id).page(
            date_from, date_to, limit=page.limit, offset=page.offset
        )
    )
    return PaginatedResponse(
        items=[WithdrawalResponse.of(r) for r in result.rows],
        total=result.total,
        limit=page.limit,
        offset=page.offset,
    )


@withdrawals.post("/{id}/void", response_model=WithdrawalResponse, responses=IDEMPOTENT_RESPONSES)
async def void_withdrawal(
    id: uuid.UUID, body: VoidBody, user: OwnerUser, session: DbSession
) -> WithdrawalResponse:
    service = WithdrawalService(session, user.tenant_id, user.id)
    withdrawal = await guard_costs(service.void(id, reason=body.reason))
    return WithdrawalResponse.of(
        await _withdrawal_row(service, withdrawal.id, withdrawal.withdrawal_date)
    )


# ── /employees ────────────────────────────────────────────────────────────────


@employees.post(
    "",
    response_model=EmployeeResponse,
    status_code=status.HTTP_201_CREATED,
    responses=IDEMPOTENT_RESPONSES,
)
async def create_employee(
    body: EmployeeBody, user: OwnerUser, session: DbSession
) -> EmployeeResponse:
    """Da de alta a una persona del personal (no es un usuario: eso es el equipo de F4)."""
    return EmployeeResponse.of(
        await guard_costs(
            EmployeeService(session, user.tenant_id, user.id).create(
                name=body.name, user_id=body.user_id, notes=body.notes
            )
        )
    )


@employees.get(
    "", response_model=PaginatedResponse[EmployeeResponse], responses=IDEMPOTENT_RESPONSES
)
async def list_employees(
    user: OwnerUser,
    session: DbSession,
    page: Paginacion,
    include_inactive: bool = False,
) -> PaginatedResponse[EmployeeResponse]:
    rows, total = await guard_costs(
        EmployeeService(session, user.tenant_id, user.id).page(
            include_inactive=include_inactive, limit=page.limit, offset=page.offset
        )
    )
    return PaginatedResponse(
        items=[EmployeeResponse.of(e) for e in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@employees.patch("/{id}", response_model=EmployeeResponse, responses=IDEMPOTENT_RESPONSES)
async def update_employee(
    id: uuid.UUID, body: EmployeeUpdateBody, user: OwnerUser, session: DbSession
) -> EmployeeResponse:
    changes = {f: getattr(body, f) for f in body.model_fields_set}
    return EmployeeResponse.of(
        await guard_costs(EmployeeService(session, user.tenant_id, user.id).update(id, changes))
    )


@employees.post("/{id}/deactivate", response_model=EmployeeResponse, responses=IDEMPOTENT_RESPONSES)
async def deactivate_employee(
    id: uuid.UUID, user: OwnerUser, session: DbSession
) -> EmployeeResponse:
    """La baja (`DESACTIVADO`): no admite pagos nuevos; sus pagos viejos siguen donde estaban."""
    return EmployeeResponse.of(
        await guard_costs(EmployeeService(session, user.tenant_id, user.id).deactivate(id))
    )


# ── /employee-payments ────────────────────────────────────────────────────────


async def _payment_row(
    service: StaffPaymentService, payment_id: uuid.UUID, employee_id: uuid.UUID
) -> StaffPaymentResponse:
    return StaffPaymentResponse.of(await guard_costs(service.row(payment_id)))


@staff_payments.post(
    "",
    response_model=StaffPaymentResponse,
    status_code=status.HTTP_201_CREATED,
    responses=TIP_SHARE_RESPONSES,
)
async def create_staff_payment(
    body: StaffPaymentBody, user: OwnerUser, session: DbSession, idempotency_key: RequiredKey
) -> StaffPaymentResponse:
    """Carga un pago al personal. Nace `PENDIENTE`: no mueve caja ni resultado hasta pagarlo."""
    service = StaffPaymentService(session, user.tenant_id, user.id)
    payment = await guard_costs(
        service.create(
            employee_id=body.employee_id,
            amount_cents=body.amount_cents,
            period_from=body.period_from,
            period_to=body.period_to,
            modality=body.modality,
            is_tip_share=body.is_tip_share,
            notes=body.notes,
            idempotency_key=idempotency_key,
        )
    )
    return await _payment_row(service, payment.id, payment.employee_id)


@staff_payments.get(
    "", response_model=PaginatedResponse[StaffPaymentResponse], responses=IDEMPOTENT_RESPONSES
)
async def list_staff_payments(
    user: OwnerUser,
    session: DbSession,
    page: Paginacion,
    employee_id: uuid.UUID | None = None,
    payment_status: Annotated[StaffPaymentStatus | None, Query(alias="status")] = None,
) -> PaginatedResponse[StaffPaymentResponse]:
    result = await guard_costs(
        StaffPaymentService(session, user.tenant_id, user.id).page(
            employee_id=employee_id, status=payment_status, limit=page.limit, offset=page.offset
        )
    )
    return PaginatedResponse(
        items=[StaffPaymentResponse.of(r) for r in result.rows],
        total=result.total,
        limit=page.limit,
        offset=page.offset,
    )


@staff_payments.post(
    "/{id}/pay", response_model=StaffPaymentResponse, responses=TIP_SHARE_RESPONSES
)
async def pay_staff_payment(
    id: uuid.UUID, body: PayBody, user: OwnerUser, session: DbSession, idempotency_key: RequiredKey
) -> StaffPaymentResponse:
    """Marca pagado: elige medio y fecha, y recién ahí sale la plata, una sola vez."""
    service = StaffPaymentService(session, user.tenant_id, user.id)
    payment = await guard_costs(
        service.pay(
            id,
            payment_method_id=body.payment_method_id,
            paid_on=body.paid_on,
            idempotency_key=idempotency_key,
        )
    )
    return await _payment_row(service, payment.id, payment.employee_id)


@staff_payments.post(
    "/{id}/void", response_model=StaffPaymentResponse, responses=IDEMPOTENT_RESPONSES
)
async def void_staff_payment(
    id: uuid.UUID, body: VoidBody, user: OwnerUser, session: DbSession
) -> StaffPaymentResponse:
    service = StaffPaymentService(session, user.tenant_id, user.id)
    payment = await guard_costs(service.void(id, reason=body.reason))
    return await _payment_row(service, payment.id, payment.employee_id)


# ── /cash/result ──────────────────────────────────────────────────────────────


@result.get("/result", response_model=ResultResponse, responses=IDEMPOTENT_RESPONSES)
async def get_result(
    date_from: DateFrom, date_to: DateTo, user: ResultUser, session: DbSession
) -> ResultResponse:
    """Resultado operativo y dinero disponible del rango (máximo 366 días), base caja."""
    return ResultResponse.of(
        await guard_costs(
            ResultService(session, user.tenant_id, user.id).result(date_from, date_to)
        ),
        is_owner=user.role == Role.OWNER,
    )


@result.get(
    "/result/export.csv",
    response_model=str,
    response_class=Response,
    responses=IDEMPOTENT_RESPONSES,
)
async def export_result(
    date_from: DateFrom, date_to: DateTo, user: ResultUser, session: DbSession
) -> Response:
    """La misma cuenta en CSV: una fila por componente, más los gastos por categoría."""
    r = await guard_costs(
        ResultService(session, user.tenant_id, user.id).result(date_from, date_to)
    )
    lines: list[tuple[str, int]] = [
        ("cobrado", r.collected_cents),
        ("propinas", r.tips_cents),
        ("ingresos", r.income_cents),
        ("comisiones", r.commissions_cents),
        ("gastos", r.expenses_cents),
        ("pagos_al_personal", r.staff_paid_cents),
        ("resultado_operativo", r.operating_result_cents),
        *(
            [
                ("retiros_del_dueno", r.withdrawals_cents),
                ("dinero_disponible", r.available_cents),
            ]
            if user.role == Role.OWNER
            else []
        ),
        ("facturado_informativo", r.invoiced_cents),
        ("pagos_pendientes_informativo", r.staff_pending_cents),
    ]
    rows: list[list[Any]] = [[name, cents, pesos(cents)] for name, cents in lines]
    rows += [
        [f"gasto:{safe(c.category)}", c.amount_cents, pesos(c.amount_cents)]
        for c in r.expenses_by_category
    ]
    return _csv_response(
        rows,
        ["concepto", "importe_centavos", "importe_pesos"],
        f"resultado_{date_from}_{date_to}.csv",
        truncated=False,
    )
