"""Resultado operativo y dinero disponible — FASE-7B-CONTRATO §3 (D7B-3).

```
ingresos − comisiones − gastos − pagos al personal = resultado operativo
resultado operativo − retiros del dueño            = dinero disponible
```

**Base caja, no devengado:** cuenta lo que entró y salió en el período. Los *ingresos* son lo
cobrado más las propinas, por la **misma** definición del resumen del día (`period_totals`, F7
§5.1): no se vuelve a calcular. Los **retiros nunca entran al resultado** (R1): solo restan
del disponible. El día es siempre el del negocio (`tenants.timezone`).
"""

from dataclasses import dataclass
from datetime import date, timedelta
from zoneinfo import ZoneInfo

from app.application.services._base import ServiceBase
from app.application.services._egress import tenant_timezone
from app.application.services.agenda_service import LocalRange, check_day
from app.application.services.cash_service import period_totals
from app.domain.exceptions import GuardFailedError
from app.persistence.repositories.cash import CashRepository
from app.persistence.repositories.costs import (
    CategoryTotal,
    ExpenseRepository,
    StaffPaymentRepository,
    WithdrawalRepository,
)

#: Tope propio del resultado (§3). El de 93 días de la caja no se reutiliza (C2).
MAX_RESULT_DAYS = 366


@dataclass(frozen=True, slots=True)
class ResultView:
    date_from: date
    date_to: date
    timezone: str
    collected_cents: int
    tips_cents: int
    #: Cobrado + propinas.
    income_cents: int
    commissions_cents: int
    expenses_cents: int
    staff_paid_cents: int
    operating_result_cents: int
    withdrawals_cents: int
    available_cents: int
    # Informativos: no entran a la cuenta.
    invoiced_cents: int
    staff_pending_cents: int
    expenses_by_category: list[CategoryTotal]


class ResultService(ServiceBase):
    async def result(self, day_from: date, day_to: date) -> ResultView:
        await self._enter()
        tz = await tenant_timezone(self._session, self._tenant_id)
        check_day(day_from)
        check_day(day_to)
        if day_to < day_from:
            raise GuardFailedError("the range must end on or after it starts")
        if (day_to - day_from) > timedelta(days=MAX_RESULT_DAYS - 1):
            raise GuardFailedError(f"the range cannot be longer than {MAX_RESULT_DAYS} days")
        start, end = LocalRange(day_from, end_day=day_to).instants(ZoneInfo(tz))
        cash = CashRepository(self._session)
        totals = period_totals(await cash.breakdown(self._tenant_id, start, end))
        expenses_cents, by_category = await ExpenseRepository(self._session).total(
            self._tenant_id, day_from, day_to
        )
        staff = StaffPaymentRepository(self._session)
        staff_paid = await staff.paid_total(self._tenant_id, start, end)
        withdrawals = await WithdrawalRepository(self._session).total(
            self._tenant_id, day_from, day_to
        )
        invoiced, _jobs = await cash.invoiced(self._tenant_id, start, end)
        income = totals.collected_cents + totals.tips_cents
        operating = income - totals.commissions_cents - expenses_cents - staff_paid
        return ResultView(
            date_from=day_from,
            date_to=day_to,
            timezone=tz,
            collected_cents=totals.collected_cents,
            tips_cents=totals.tips_cents,
            income_cents=income,
            commissions_cents=totals.commissions_cents,
            expenses_cents=expenses_cents,
            staff_paid_cents=staff_paid,
            operating_result_cents=operating,
            withdrawals_cents=withdrawals,
            available_cents=operating - withdrawals,
            invoiced_cents=invoiced,
            staff_pending_cents=await staff.pending_total(self._tenant_id),
            expenses_by_category=by_category,
        )
