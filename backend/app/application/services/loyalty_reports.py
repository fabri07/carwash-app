"""Resumen de fidelidad y sus listas — FASE-7C-CONTRATO §4.

Solo lectura. Cada número del resumen y la lista que abre salen de **la misma** función (F6):
no pueden divergir. Los días son del negocio (M8).
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from app.application.services._base import as_aware
from app.application.services.agenda_service import LocalRange
from app.application.services.errors import NotFoundError
from app.application.services.loyalty_service import CardView
from app.application.services.loyalty_sync import LoyaltyLedger
from app.domain.enums import EarnType, JobStatus, RewardStatus
from app.domain.exceptions import GuardFailedError
from app.domain.loyalty import is_expired, is_one_away, qualifying_paid
from app.persistence.models import (
    Customer,
    Job,
    LoyaltyCard,
    LoyaltyEntry,
    LoyaltyPromo,
    LoyaltyPromoVersion,
    Reward,
    Tenant,
)

CustomerFilter = Literal[
    "TODOS", "CON_TARJETA", "A_UNO", "VISITARON", "VUELVEN", "INACTIVOS", "POR_VENCER"
]
RewardFilter = Literal["DISPONIBLE", "CANJEADO", "ANULADO", "VENCIDO"]

#: Un reporte no pide un rango más largo que esto.
MAX_RANGE_DAYS = 366
DEFAULT_DAYS = 30


@dataclass(frozen=True, slots=True)
class LoyaltySummary:
    customers_with_card: int
    one_away: int
    rewards_available: int
    rewards_redeemed: int
    rewards_expired: int
    reward_cost_cents: int
    stamped_revenue_cents: int
    visitors: int
    returning: int


@dataclass(frozen=True, slots=True)
class CustomerLine:
    customer_id: uuid.UUID
    name: str
    phone_e164: str | None
    cards: list[CardView]
    available_rewards: int
    last_visit: date | None


@dataclass(frozen=True, slots=True)
class CustomerList:
    lines: list[CustomerLine]
    total: int


@dataclass(frozen=True, slots=True)
class RewardLine:
    reward: Reward
    customer_name: str | None
    expired: bool
    #: Lo que descontó en el trabajo donde se canjeó (0 si no se canjeó).
    discount_cents: int


@dataclass(frozen=True, slots=True)
class RewardList:
    lines: list[RewardLine]
    total: int


@dataclass(frozen=True, slots=True)
class StampedJob:
    job_id: uuid.UUID
    customer_name: str | None
    arrived_at: datetime
    #: Lo cobrado por los servicios que cuentan.
    amount_cents: int


@dataclass(frozen=True, slots=True)
class StampedList:
    lines: list[StampedJob]
    total: int
    total_cents: int


@dataclass(frozen=True, slots=True)
class _Snapshot:
    today: date
    tz: ZoneInfo
    cards: dict[uuid.UUID, list[CardView]]
    #: Último día de visita y cantidad de visitas del período, por cliente.
    last_visit: dict[uuid.UUID, date]
    period_visits: dict[uuid.UUID, int]


class LoyaltyReportService(LoyaltyLedger):
    # ── Base ──────────────────────────────────────────────────────────────────

    async def _zone(self) -> ZoneInfo:
        tenant = await self._session.get(Tenant, self._tenant_id)
        if tenant is None:  # pragma: no cover  # el del token
            raise NotFoundError("tenants", self._tenant_id)
        return ZoneInfo(tenant.timezone)

    async def _check(self, promo_id: uuid.UUID | None) -> None:
        await self._enter()
        if promo_id is None:
            return
        found = await self._session.scalar(
            select(LoyaltyPromo.id).where(
                LoyaltyPromo.tenant_id == self._tenant_id,
                LoyaltyPromo.id == promo_id,
                LoyaltyPromo.voided_at.is_(None),
            )
        )
        if found is None:
            raise NotFoundError("loyalty_promos", promo_id)

    async def _bounds(self, date_from: date, date_to: date) -> tuple[datetime, datetime]:
        if date_to < date_from or (date_to - date_from).days >= MAX_RANGE_DAYS:
            raise GuardFailedError(f"the range needs 1 to {MAX_RANGE_DAYS} days")
        return LocalRange(date_from, end_day=date_to).instants(await self._zone())

    async def _cards_by_customer(
        self, promo_id: uuid.UUID | None, today: date
    ) -> dict[uuid.UUID, list[CardView]]:
        totals = (
            select(LoyaltyEntry.card_id, func.sum(LoyaltyEntry.delta).label("progress"))
            .where(LoyaltyEntry.tenant_id == self._tenant_id)
            .group_by(LoyaltyEntry.card_id)
            .subquery()
        )
        query = (
            select(LoyaltyCard, LoyaltyPromo, LoyaltyPromoVersion.threshold, totals.c.progress)
            .join(LoyaltyPromo, LoyaltyPromo.id == LoyaltyCard.promo_id)
            .join(LoyaltyPromoVersion, LoyaltyPromoVersion.id == LoyaltyCard.version_id)
            .outerjoin(totals, totals.c.card_id == LoyaltyCard.id)
            .where(
                LoyaltyCard.tenant_id == self._tenant_id,
                LoyaltyCard.voided_at.is_(None),
                LoyaltyPromo.voided_at.is_(None),
            )
            .order_by(LoyaltyCard.opened_on, LoyaltyCard.created_at, LoyaltyCard.id)
        )
        if promo_id is not None:
            query = query.where(LoyaltyCard.promo_id == promo_id)
        out: dict[uuid.UUID, list[CardView]] = {}
        for card, promo, threshold, progress in (await self._session.execute(query)).all():
            out.setdefault(card.customer_id, []).append(
                CardView(
                    card_id=card.id,
                    promo_id=promo.id,
                    promo_name=promo.name,
                    earn_type=promo.earn_type,
                    progress=int(progress or 0),
                    threshold=threshold,
                    opened_on=card.opened_on,
                    expires_on=card.expires_on,
                    completed=card.completed_at is not None,
                    expired=card.completed_at is None and is_expired(card.expires_on, today=today),
                    needs_review=card.needs_review,
                )
            )
        return out

    async def _snapshot(
        self, promo_id: uuid.UUID | None, bounds: tuple[datetime, datetime] | None
    ) -> _Snapshot:
        tz = await self._zone()
        today = await self.local_day()
        cards = await self._cards_by_customer(promo_id, today)
        jobs = await self._session.execute(
            select(Job.customer_id, Job.arrived_at).where(
                Job.tenant_id == self._tenant_id,
                Job.voided_at.is_(None),
                Job.customer_id.is_not(None),
                Job.status != JobStatus.CANCELADO_DEMORA,
            )
        )
        last: dict[uuid.UUID, date] = {}
        visits: dict[uuid.UUID, int] = {}
        for customer, arrived in jobs.all():
            if promo_id is not None and customer not in cards:
                continue
            instant = as_aware(arrived)
            day = instant.astimezone(tz).date()
            last[customer] = max(day, last.get(customer, day))
            if bounds is not None and bounds[0] <= instant < bounds[1]:
                visits[customer] = visits.get(customer, 0) + 1
        return _Snapshot(today, tz, cards, last, visits)

    async def _rewards(
        self,
        status: str | None,
        promo_id: uuid.UUID | None,
        bounds: tuple[datetime, datetime] | None,
        days: tuple[date, date] | None,
        today: date,
    ) -> list[tuple[Reward, str | None, int]]:
        query = (
            select(Reward, Customer.name, Job.reward_discount_cents)
            .outerjoin(Customer, Customer.id == Reward.customer_id)
            .outerjoin(Job, Job.id == Reward.job_id)
            .where(Reward.tenant_id == self._tenant_id, Reward.voided_at.is_(None))
            .order_by(Reward.created_at.desc(), Reward.id)
        )
        if promo_id is not None:
            query = query.where(Reward.promo_id == promo_id)
        rows = [(r, n, int(c or 0)) for r, n, c in (await self._session.execute(query)).all()]

        def keep(reward: Reward) -> bool:
            expired = reward.status == RewardStatus.DISPONIBLE and is_expired(
                reward.expires_on, today=today
            )
            if status is None:
                return True
            if status == "DISPONIBLE":
                return reward.status == RewardStatus.DISPONIBLE and not expired
            if status == "VENCIDO":
                return expired and (
                    days is None or days[0] <= reward.expires_on <= days[1]  # type: ignore[operator]
                )
            if reward.status != status:
                return False
            if status == "CANJEADO" and bounds is not None:
                at = as_aware(reward.redeemed_at)  # type: ignore[arg-type]
                return bounds[0] <= at < bounds[1]
            return True

        return [row for row in rows if keep(row[0])]

    async def _stamped(
        self, promo_id: uuid.UUID | None, bounds: tuple[datetime, datetime]
    ) -> list[StampedJob]:
        query = (
            select(
                LoyaltyEntry.job_id,
                LoyaltyCard.promo_id,
                LoyaltyCard.version_id,
                func.sum(LoyaltyEntry.delta),
            )
            .join(LoyaltyCard, LoyaltyCard.id == LoyaltyEntry.card_id)
            .join(LoyaltyPromo, LoyaltyPromo.id == LoyaltyCard.promo_id)
            .where(
                LoyaltyEntry.tenant_id == self._tenant_id,
                LoyaltyEntry.job_id.is_not(None),
                LoyaltyPromo.voided_at.is_(None),
            )
            .group_by(LoyaltyEntry.job_id, LoyaltyCard.promo_id, LoyaltyCard.version_id)
        )
        if promo_id is not None:
            query = query.where(LoyaltyCard.promo_id == promo_id)
        rows = (await self._session.execute(query)).all()
        # El neto es por (trabajo, promo): un traspaso reparte los sellos entre versiones.
        net: dict[tuple[uuid.UUID, uuid.UUID], int] = {}
        for job_id, promo, _, total in rows:
            net[job_id, promo] = net.get((job_id, promo), 0) + int(total or 0)
        versions: dict[uuid.UUID, set[uuid.UUID]] = {}
        for job_id, promo, version_id, total in rows:
            if net[job_id, promo] > 0 and int(total or 0) > 0:
                versions.setdefault(job_id, set()).add(version_id)
        if not versions:
            return []
        jobs = await self._session.execute(
            select(Job, Customer.name)
            .outerjoin(Customer, Customer.id == Job.customer_id)
            .where(
                Job.tenant_id == self._tenant_id,
                Job.id.in_(versions),
                Job.voided_at.is_(None),
                Job.arrived_at >= bounds[0],
                Job.arrived_at < bounds[1],
            )
            .order_by(Job.arrived_at.desc(), Job.id)
        )
        out = []
        for job, name in jobs.all():
            total, _, items, freed = await self._job_facts(job)
            scopes = [(await self._version(v)).service_ids for v in versions[job.id]]
            # La unión: lo que cuenta para alguna promo, una sola vez. Vacío = todos.
            scope = frozenset(uuid.UUID(s) for ids in scopes for s in ids) if all(scopes) else None
            amount = qualifying_paid(total, items, scope=scope or frozenset(), freed=freed)
            out.append(StampedJob(job.id, name, as_aware(job.arrived_at), amount))
        return out

    # ── Lo público ────────────────────────────────────────────────────────────

    def _select_customers(
        self, snap: _Snapshot, name: CustomerFilter, days: int
    ) -> set[uuid.UUID] | None:
        """Los clientes de un filtro; `None` = todos los que participan."""

        def open_cards(cards: list[CardView]) -> list[CardView]:
            return [c for c in cards if not c.completed and not c.expired]

        if name == "CON_TARJETA":
            return {k for k, v in snap.cards.items() if open_cards(v)}
        if name == "A_UNO":
            return {
                k
                for k, v in snap.cards.items()
                if any(
                    is_one_away(c.progress, c.threshold, by_spend=c.earn_type == EarnType.GASTO)
                    for c in open_cards(v)
                )
            }
        if name == "VISITARON":
            return set(snap.period_visits)
        if name == "VUELVEN":
            return {k for k, n in snap.period_visits.items() if n >= 2}
        if name == "INACTIVOS":
            limit = snap.today - timedelta(days=days)
            return {k for k, day in snap.last_visit.items() if day <= limit}
        return None

    async def summary(
        self, *, date_from: date, date_to: date, promo_id: uuid.UUID | None = None
    ) -> LoyaltySummary:
        await self._check(promo_id)
        bounds = await self._bounds(date_from, date_to)
        snap = await self._snapshot(promo_id, bounds)
        span = (date_from, date_to)
        available = await self._rewards("DISPONIBLE", promo_id, None, None, snap.today)
        redeemed = await self._rewards("CANJEADO", promo_id, bounds, span, snap.today)
        expired = await self._rewards("VENCIDO", promo_id, bounds, span, snap.today)

        def count(name: CustomerFilter) -> int:
            return len(self._select_customers(snap, name, DEFAULT_DAYS) or ())

        return LoyaltySummary(
            customers_with_card=count("CON_TARJETA"),
            one_away=count("A_UNO"),
            rewards_available=len(available),
            rewards_redeemed=len(redeemed),
            rewards_expired=len(expired),
            reward_cost_cents=sum(cost for _, _, cost in redeemed),
            stamped_revenue_cents=sum(
                j.amount_cents for j in await self._stamped(promo_id, bounds)
            ),
            visitors=len(snap.period_visits),
            returning=count("VUELVEN"),
        )

    async def customers(
        self,
        name: CustomerFilter,
        *,
        limit: int,
        offset: int,
        promo_id: uuid.UUID | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        days: int = DEFAULT_DAYS,
    ) -> CustomerList:
        await self._check(promo_id)
        if name in ("VISITARON", "VUELVEN") and (date_from is None or date_to is None):
            raise GuardFailedError("this list needs a date range")
        bounds = (
            await self._bounds(date_from, date_to)
            if date_from is not None and date_to is not None
            else None
        )
        snap = await self._snapshot(promo_id, bounds)
        available: dict[uuid.UUID, list[Reward]] = {}
        for reward, _, _ in await self._rewards("DISPONIBLE", None, None, None, snap.today):
            if reward.customer_id is not None:
                available.setdefault(reward.customer_id, []).append(reward)
        ids = self._select_customers(snap, name, days)
        if name == "POR_VENCER":
            horizon = snap.today + timedelta(days=days)
            ids = {
                k
                for k, rewards in available.items()
                if any(
                    r.expires_on is not None
                    and r.expires_on <= horizon
                    and (promo_id is None or r.promo_id == promo_id)
                    for r in rewards
                )
            }
        elif ids is None:
            ids = set(snap.cards)
            if promo_id is None:
                ids |= set(available) | set(snap.last_visit)
        rows = await self._session.scalars(
            select(Customer)
            .where(
                Customer.tenant_id == self._tenant_id,
                Customer.voided_at.is_(None),
                Customer.id.in_(ids),
            )
            .order_by(func.lower(Customer.name), Customer.id)
        )
        found = list(rows.all())
        return CustomerList(
            lines=[
                CustomerLine(
                    customer_id=c.id,
                    name=c.name,
                    phone_e164=c.phone_e164,
                    cards=snap.cards.get(c.id, []),
                    available_rewards=len(available.get(c.id, [])),
                    last_visit=snap.last_visit.get(c.id),
                )
                for c in found[offset : offset + limit]
            ],
            total=len(found),
        )

    async def rewards(
        self,
        status: RewardFilter | None = None,
        *,
        limit: int,
        offset: int,
        promo_id: uuid.UUID | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> RewardList:
        await self._check(promo_id)
        span = (date_from, date_to) if date_from and date_to else None
        bounds = await self._bounds(*span) if span else None
        today = await self.local_day()
        rows = await self._rewards(status, promo_id, bounds, span, today)
        return RewardList(
            lines=[
                RewardLine(
                    reward=r,
                    customer_name=name,
                    expired=r.status == RewardStatus.DISPONIBLE
                    and is_expired(r.expires_on, today=today),
                    discount_cents=cost,
                )
                for r, name, cost in rows[offset : offset + limit]
            ],
            total=len(rows),
        )

    async def stamped_jobs(
        self,
        *,
        date_from: date,
        date_to: date,
        limit: int,
        offset: int,
        promo_id: uuid.UUID | None = None,
    ) -> StampedList:
        await self._check(promo_id)
        rows = await self._stamped(promo_id, await self._bounds(date_from, date_to))
        return StampedList(
            lines=rows[offset : offset + limit],
            total=len(rows),
            total_cents=sum(j.amount_cents for j in rows),
        )
