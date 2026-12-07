"""Gastos y retiros del dueño — FASE-7B-CONTRATO §2 y §5.

Los dos nacen igual (D7B-1): un registro con su fecha local y una `SALIDA` en el libro, en el medio
elegido (que admita egresos). Reenviar con la misma `Idempotency-Key` devuelve lo
guardado (R5); la misma clave con otro cuerpo, o ya anulado, es 409 `CONFLICT`. Anular no borra:
queda el registro con `void_reason` y `[anulado: …]` en `notes` (R6); su movimiento deja de contar.
"""

import uuid
from dataclasses import dataclass
from datetime import date

from app.application.services._base import ServiceBase, first_match, require_key
from app.application.services._egress import (
    MOVEMENT_KEY,
    clean_text,
    egress_instant,
    expense_movement,
    require_expense_method,
    require_positive,
    tenant_timezone,
    void_entity,
)
from app.application.services.errors import IdempotencyKeyReusedError, NotFoundError
from app.domain.enums import CashMovementKind
from app.domain.exceptions import GuardFailedError
from app.domain.job_state import require_reason
from app.domain.void import VoidReason
from app.persistence.db._savepoint import (
    SavepointConflictError,
    guarded_savepoint,
    unique_violation_classifier,
)
from app.persistence.models.costs import (
    CATEGORY_MAX,
    CONCEPT_MAX,
    DESCRIPTION_MAX,
    EXPENSES_IDEMPOTENCY_UNIQUE,
    WITHDRAWALS_IDEMPOTENCY_UNIQUE,
    Expense,
    Withdrawal,
)
from app.persistence.repositories.costs import (
    EgressMovementRepository,
    ExpenseRepository,
    WithdrawalRepository,
)

#: Rango máximo de los listados por fechas (como el libro de caja).
MAX_LIST_DAYS = 93
#: Tope de filas del CSV; `truncated` se informa en un encabezado.
CSV_MAX_ROWS = 10_000

_EXPENSE_KEY = unique_violation_classifier(
    "expense_key",
    constraint=EXPENSES_IDEMPOTENCY_UNIQUE,
    columns=("expenses.tenant_id", "expenses.idempotency_key"),
)
_WITHDRAWAL_KEY = unique_violation_classifier(
    "withdrawal_key",
    constraint=WITHDRAWALS_IDEMPOTENCY_UNIQUE,
    columns=("withdrawals.tenant_id", "withdrawals.idempotency_key"),
)


@dataclass(frozen=True, slots=True)
class ExpenseRow:
    expense: Expense
    method_label: str


@dataclass(frozen=True, slots=True)
class ExpensePage:
    rows: list[ExpenseRow]
    total: int
    truncated: bool = False


@dataclass(frozen=True, slots=True)
class WithdrawalRow:
    withdrawal: Withdrawal
    method_label: str


@dataclass(frozen=True, slots=True)
class WithdrawalPage:
    rows: list[WithdrawalRow]
    total: int


def _check_range(day_from: date, day_to: date) -> None:
    if day_to < day_from:
        raise GuardFailedError("the range must end on or after it starts")
    if (day_to - day_from).days > MAX_LIST_DAYS - 1:
        raise GuardFailedError(f"the range cannot be longer than {MAX_LIST_DAYS} days")


class ExpenseService(ServiceBase):
    async def create(
        self,
        *,
        expense_date: date,
        category: str,
        description: str | None,
        amount_cents: int,
        payment_method_id: uuid.UUID,
        idempotency_key: str,
    ) -> Expense:
        await self._enter()
        key = require_key(idempotency_key)
        require_positive(amount_cents)
        cleaned_category = clean_text(
            category, field="category", maximum=CATEGORY_MAX, required=True
        )
        cleaned_description = clean_text(description, field="description", maximum=DESCRIPTION_MAX)
        assert cleaned_category is not None  # `required=True`
        repo = ExpenseRepository(self._session)

        def _replay(previous: Expense) -> Expense:
            """Reenvío (la cola offline): devuelve lo guardado. Otro cuerpo con la misma clave, o un
            gasto ya anulado, no es un reenvío: 409 `CONFLICT`."""
            if (
                previous.voided_at is not None
                or previous.expense_date != expense_date
                or previous.category != cleaned_category
                or previous.description != cleaned_description
                or previous.amount_cents != amount_cents
                or previous.payment_method_id != payment_method_id
            ):
                raise IdempotencyKeyReusedError(key)
            return previous

        previous = await repo.by_key(self._tenant_id, key)
        if previous is not None:
            return _replay(previous)
        tz = await tenant_timezone(self._session, self._tenant_id)
        occurred_at = egress_instant(expense_date, tz)
        method = await require_expense_method(self, self._session, payment_method_id)
        expense = Expense(
            tenant_id=self._tenant_id,
            expense_date=expense_date,
            category=cleaned_category,
            description=cleaned_description,
            amount_cents=amount_cents,
            payment_method_id=method.id,
            actor_user_id=self._actor(),
            idempotency_key=key,
        )
        try:
            async with guarded_savepoint(self._session, first_match(_EXPENSE_KEY, MOVEMENT_KEY)):
                self._session.add(expense)
                await self._session.flush()
                self._session.add(
                    expense_movement(
                        tenant_id=self._tenant_id,
                        kind=CashMovementKind.GASTO,
                        amount_cents=amount_cents,
                        payment_method_id=method.id,
                        occurred_at=occurred_at,
                        actor_user_id=self._actor(),
                        idempotency_key=key,
                        expense_id=expense.id,
                    )
                )
                await self._session.flush()
        except SavepointConflictError as exc:
            # Dos pedidos con la misma clave en vuelo: si el ganador es el mismo gasto, es un
            # reenvío y recibe lo guardado; si la clave la tomó otra operación del libro, 409.
            winner = await repo.by_key(self._tenant_id, key)
            if winner is not None:
                return _replay(winner)
            raise IdempotencyKeyReusedError(key) from exc
        return expense

    async def page(
        self,
        day_from: date,
        day_to: date,
        *,
        category: str | None,
        limit: int,
        offset: int,
    ) -> ExpensePage:
        await self._enter()
        _check_range(day_from, day_to)
        cleaned = clean_text(category, field="category", maximum=CATEGORY_MAX)
        rows, total = await ExpenseRepository(self._session).page(
            self._tenant_id, day_from, day_to, cleaned, limit=limit, offset=offset
        )
        return ExpensePage([ExpenseRow(e, label) for e, label in rows], total)

    async def row(self, expense_id: uuid.UUID) -> ExpenseRow:
        """Un gasto por id (anulado o no), con la etiqueta de su medio."""
        await self._enter()
        found = await ExpenseRepository(self._session).row_of(self._tenant_id, expense_id)
        if found is None:
            raise NotFoundError("expenses", expense_id)
        return ExpenseRow(*found)

    async def list_for_csv(
        self, day_from: date, day_to: date, *, category: str | None
    ) -> ExpensePage:
        page = await self.page(day_from, day_to, category=category, limit=CSV_MAX_ROWS, offset=0)
        return ExpensePage(page.rows, page.total, truncated=page.total > CSV_MAX_ROWS)

    async def categories(self, *, limit: int, offset: int) -> tuple[list[tuple[str, int]], int]:
        await self._enter()
        return await ExpenseRepository(self._session).categories(
            self._tenant_id, limit=limit, offset=offset
        )

    async def void(self, expense_id: uuid.UUID, *, reason: str) -> Expense:
        """Corregir un gasto = anularlo (`ERROR_DE_CARGA`) y cargar otro. Anula su movimiento."""
        await self._enter()
        cleaned = require_reason(reason)
        expense = await ExpenseRepository(self._session).any_for_update(self._tenant_id, expense_id)
        if expense is None:
            raise NotFoundError("expenses", expense_id)
        if expense.voided_at is None:
            movement = await EgressMovementRepository(self._session).live_of(
                self._tenant_id, "expense_id", expense.id
            )
            void_entity(expense, movement, cleaned, reason_kind=VoidReason.ERROR_DE_CARGA)
            await self._session.flush()
        return expense


class WithdrawalService(ServiceBase):
    async def create(
        self,
        *,
        withdrawal_date: date,
        concept: str,
        amount_cents: int,
        payment_method_id: uuid.UUID,
        idempotency_key: str,
    ) -> Withdrawal:
        await self._enter()
        key = require_key(idempotency_key)
        require_positive(amount_cents)
        cleaned = clean_text(concept, field="concept", maximum=CONCEPT_MAX, required=True)
        assert cleaned is not None  # `required=True`
        repo = WithdrawalRepository(self._session)

        def _replay(previous: Withdrawal) -> Withdrawal:
            if (
                previous.voided_at is not None
                or previous.withdrawal_date != withdrawal_date
                or previous.concept != cleaned
                or previous.amount_cents != amount_cents
                or previous.payment_method_id != payment_method_id
            ):
                raise IdempotencyKeyReusedError(key)
            return previous

        previous = await repo.by_key(self._tenant_id, key)
        if previous is not None:
            return _replay(previous)
        tz = await tenant_timezone(self._session, self._tenant_id)
        occurred_at = egress_instant(withdrawal_date, tz)
        method = await require_expense_method(self, self._session, payment_method_id)
        withdrawal = Withdrawal(
            tenant_id=self._tenant_id,
            withdrawal_date=withdrawal_date,
            concept=cleaned,
            amount_cents=amount_cents,
            payment_method_id=method.id,
            actor_user_id=self._actor(),
            idempotency_key=key,
        )
        try:
            async with guarded_savepoint(self._session, first_match(_WITHDRAWAL_KEY, MOVEMENT_KEY)):
                self._session.add(withdrawal)
                await self._session.flush()
                self._session.add(
                    expense_movement(
                        tenant_id=self._tenant_id,
                        kind=CashMovementKind.RETIRO,
                        amount_cents=amount_cents,
                        payment_method_id=method.id,
                        occurred_at=occurred_at,
                        actor_user_id=self._actor(),
                        idempotency_key=key,
                        withdrawal_id=withdrawal.id,
                    )
                )
                await self._session.flush()
        except SavepointConflictError as exc:
            winner = await repo.by_key(self._tenant_id, key)
            if winner is not None:
                return _replay(winner)
            raise IdempotencyKeyReusedError(key) from exc
        return withdrawal

    async def page(
        self, day_from: date, day_to: date, *, limit: int, offset: int
    ) -> WithdrawalPage:
        await self._enter()
        _check_range(day_from, day_to)
        rows, total = await WithdrawalRepository(self._session).page(
            self._tenant_id, day_from, day_to, limit=limit, offset=offset
        )
        return WithdrawalPage([WithdrawalRow(w, label) for w, label in rows], total)

    async def row(self, withdrawal_id: uuid.UUID) -> WithdrawalRow:
        await self._enter()
        found = await WithdrawalRepository(self._session).row_of(self._tenant_id, withdrawal_id)
        if found is None:
            raise NotFoundError("withdrawals", withdrawal_id)
        return WithdrawalRow(*found)

    async def void(self, withdrawal_id: uuid.UUID, *, reason: str) -> Withdrawal:
        await self._enter()
        cleaned = require_reason(reason)
        withdrawal = await WithdrawalRepository(self._session).any_for_update(
            self._tenant_id, withdrawal_id
        )
        if withdrawal is None:
            raise NotFoundError("withdrawals", withdrawal_id)
        if withdrawal.voided_at is None:
            movement = await EgressMovementRepository(self._session).live_of(
                self._tenant_id, "withdrawal_id", withdrawal.id
            )
            void_entity(withdrawal, movement, cleaned, reason_kind=VoidReason.ERROR_DE_CARGA)
            await self._session.flush()
        return withdrawal
