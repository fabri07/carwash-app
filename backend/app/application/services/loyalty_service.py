"""Promos, premios y vistas de fidelidad — FASE-7C-CONTRATO §1 y §4.

Quién puede hacer cada cosa lo decide la ruta (D7C-9); acá no hay permisos.
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import select

from app.application.services.errors import NotFoundError
from app.application.services.loyalty_sync import LoyaltyLedger
from app.domain.enums import (
    EarnType,
    LoyaltyEntrySource,
    RewardKind,
    RewardOrigin,
    RewardStatus,
)
from app.domain.exceptions import GuardFailedError
from app.domain.job_state import require_reason
from app.domain.loyalty import MAX_CARDS_PER_MOVEMENT, is_expired
from app.domain.void import VoidReason
from app.persistence.models import (
    Customer,
    Job,
    LoyaltyCard,
    LoyaltyEntry,
    LoyaltyPromo,
    LoyaltyPromoPeriod,
    LoyaltyPromoVersion,
    Reward,
    Service,
)
from app.persistence.models.loyalty import PROMO_NAME_MAX, REASON_MAX, REWARD_TEXT_MAX
from app.utils.datetime_utils import utcnow


@dataclass(frozen=True, slots=True)
class PromoRule:
    """Lo editable de una promo: cambiarlo crea una versión nueva (D7C-4)."""

    threshold: int
    reward_kind: RewardKind
    service_ids: frozenset[uuid.UUID] = frozenset()
    card_days: int | None = None
    reward_days: int | None = None
    reward_value: int | None = None
    reward_service_id: uuid.UUID | None = None
    reward_text: str | None = None


@dataclass(frozen=True, slots=True)
class CardView:
    card_id: uuid.UUID
    promo_id: uuid.UUID
    promo_name: str
    earn_type: EarnType
    progress: int
    threshold: int
    opened_on: date
    expires_on: date | None
    completed: bool
    expired: bool
    needs_review: bool


@dataclass(frozen=True, slots=True)
class CustomerLoyalty:
    cards: list[CardView]
    rewards: list[Reward]


class LoyaltyService(LoyaltyLedger):
    # ── Validaciones ──────────────────────────────────────────────────────────

    async def _require_service(self, service_id: uuid.UUID) -> None:
        found = await self._session.scalar(
            select(Service.id).where(
                Service.tenant_id == self._tenant_id,
                Service.id == service_id,
                Service.voided_at.is_(None),
            )
        )
        if found is None:
            raise NotFoundError("services", service_id)

    async def _require_customer(self, customer_id: uuid.UUID) -> None:
        found = await self._session.scalar(
            select(Customer.id).where(
                Customer.tenant_id == self._tenant_id,
                Customer.id == customer_id,
                Customer.voided_at.is_(None),
            )
        )
        if found is None:
            raise NotFoundError("customers", customer_id)

    async def _check_value(
        self,
        kind: RewardKind,
        value: int | None,
        service_id: uuid.UUID | None,
        text_value: str | None,
    ) -> tuple[int | None, uuid.UUID | None, str | None]:
        """Cada tipo de premio exige su dato y descarta los que no usa."""
        if kind == RewardKind.PORCENTAJE:
            if value is None or not 1 <= value <= 10_000:
                raise GuardFailedError("a percentage reward needs 1 to 10000 basis points")
            return value, None, None
        if kind == RewardKind.MONTO:
            if value is None or value <= 0:
                raise GuardFailedError("an amount reward needs a positive amount")
            return value, None, None
        if kind == RewardKind.SERVICIO_GRATIS:
            if service_id is None:
                raise GuardFailedError("a free-service reward needs the service")
            await self._require_service(service_id)
            return None, service_id, None
        cleaned = (text_value or "").strip()
        if not 0 < len(cleaned) <= REWARD_TEXT_MAX:
            raise GuardFailedError(f"a text reward needs 1 to {REWARD_TEXT_MAX} characters")
        return None, None, cleaned

    async def _rule_fields(self, rule: PromoRule) -> dict[str, object]:
        if rule.threshold <= 0:
            raise GuardFailedError("the threshold must be positive")
        for days in (rule.card_days, rule.reward_days):
            if days is not None and days <= 0:
                raise GuardFailedError("expiry days must be positive")
        for scoped in rule.service_ids:
            await self._require_service(scoped)
        value, service_id, text_value = await self._check_value(
            rule.reward_kind, rule.reward_value, rule.reward_service_id, rule.reward_text
        )
        return {
            "threshold": rule.threshold,
            "service_ids": sorted(str(s) for s in rule.service_ids),
            "card_days": rule.card_days,
            "reward_days": rule.reward_days,
            "reward_kind": rule.reward_kind,
            "reward_value": value,
            "reward_service_id": service_id,
            "reward_text": text_value,
        }

    @staticmethod
    def _name(name: str) -> str:
        cleaned = (name or "").strip()
        if not 0 < len(cleaned) <= PROMO_NAME_MAX:
            raise GuardFailedError(f"the name needs 1 to {PROMO_NAME_MAX} characters")
        return cleaned

    # ── Promos ────────────────────────────────────────────────────────────────

    async def _promo(self, promo_id: uuid.UUID) -> LoyaltyPromo:
        promo = await self._session.scalar(
            select(LoyaltyPromo)
            .where(
                LoyaltyPromo.tenant_id == self._tenant_id,
                LoyaltyPromo.id == promo_id,
                LoyaltyPromo.voided_at.is_(None),
            )
            # `FOR NO KEY UPDATE`: no choca con la FK de una tarjeta que se está abriendo.
            .with_for_update(key_share=True)
        )
        if promo is None:
            raise NotFoundError("loyalty_promos", promo_id)
        return promo

    async def list_promos(self) -> list[tuple[LoyaltyPromo, LoyaltyPromoVersion, bool]]:
        """(promo, regla vigente, activa)."""
        await self._enter()
        promos = await self._session.scalars(
            select(LoyaltyPromo)
            .where(LoyaltyPromo.tenant_id == self._tenant_id, LoyaltyPromo.voided_at.is_(None))
            .order_by(LoyaltyPromo.created_at, LoyaltyPromo.id)
        )
        return [
            (p, await self._latest_version(p.id), await self._open_period(p.id) is not None)
            for p in promos.all()
        ]

    async def _open_period(self, promo_id: uuid.UUID) -> LoyaltyPromoPeriod | None:
        row: LoyaltyPromoPeriod | None = await self._session.scalar(
            select(LoyaltyPromoPeriod).where(
                LoyaltyPromoPeriod.tenant_id == self._tenant_id,
                LoyaltyPromoPeriod.promo_id == promo_id,
                LoyaltyPromoPeriod.deactivated_at.is_(None),
                LoyaltyPromoPeriod.voided_at.is_(None),
            )
        )
        return row

    async def create_promo(
        self,
        *,
        name: str,
        earn_type: EarnType,
        rule: PromoRule,
        active: bool = True,
        now: datetime | None = None,
    ) -> LoyaltyPromo:
        await self._enter()
        fields = await self._rule_fields(rule)
        promo = LoyaltyPromo(tenant_id=self._tenant_id, name=self._name(name), earn_type=earn_type)
        self._session.add(promo)
        await self._session.flush()
        self._session.add(
            LoyaltyPromoVersion(tenant_id=self._tenant_id, promo_id=promo.id, number=1, **fields)
        )
        await self._session.flush()
        if active:
            await self.activate(promo.id, now=now)
        return promo

    async def update_promo(self, promo_id: uuid.UUID, *, name: str, rule: PromoRule) -> None:
        await self._enter()
        promo = await self._promo(promo_id)
        fields = await self._rule_fields(rule)
        promo.name = self._name(name)
        latest = await self._latest_version(promo_id)
        if any(getattr(latest, key) != value for key, value in fields.items()):
            self._session.add(
                LoyaltyPromoVersion(
                    tenant_id=self._tenant_id,
                    promo_id=promo_id,
                    number=latest.number + 1,
                    **fields,
                )
            )
        await self._session.flush()

    async def activate(self, promo_id: uuid.UUID, *, now: datetime | None = None) -> None:
        await self._enter()
        await self._promo(promo_id)
        if await self._open_period(promo_id) is None:
            self._session.add(
                LoyaltyPromoPeriod(
                    tenant_id=self._tenant_id, promo_id=promo_id, activated_at=now or utcnow()
                )
            )
            await self._session.flush()

    async def deactivate(self, promo_id: uuid.UUID, *, now: datetime | None = None) -> None:
        await self._enter()
        await self._promo(promo_id)
        period = await self._open_period(promo_id)
        if period is not None:
            period.deactivated_at = now or utcnow()
            await self._session.flush()

    async def open_cards(self, promo_id: uuid.UUID) -> int:
        """Cuántas tarjetas a medias y vigentes tiene la promo (lo que se pierde al eliminarla)."""
        await self._enter()
        found = await self._session.scalar(  # lectura: sin `_promo`, que bloquea la fila
            select(LoyaltyPromo.id).where(
                LoyaltyPromo.tenant_id == self._tenant_id,
                LoyaltyPromo.id == promo_id,
                LoyaltyPromo.voided_at.is_(None),
            )
        )
        if found is None:
            raise NotFoundError("loyalty_promos", promo_id)
        today = await self.local_day()
        rows = await self._session.scalars(
            select(LoyaltyCard).where(
                LoyaltyCard.tenant_id == self._tenant_id,
                LoyaltyCard.promo_id == promo_id,
                LoyaltyCard.voided_at.is_(None),
                LoyaltyCard.completed_at.is_(None),
            )
        )
        return sum(not is_expired(c.expires_on, today=today) for c in rows.all())

    async def delete_promo(self, promo_id: uuid.UUID) -> int:
        await self.deactivate(promo_id)
        discarded = await self.open_cards(promo_id)
        promo = await self._promo(promo_id)
        promo.voided_at = utcnow()
        promo.void_reason = VoidReason.DESACTIVADO
        await self._session.flush()
        return discarded

    # ── Clientes ──────────────────────────────────────────────────────────────

    async def customer_loyalty(self, customer_id: uuid.UUID) -> CustomerLoyalty:
        await self._enter()
        await self._require_customer(customer_id)
        today = await self.local_day()
        rows = await self._session.execute(
            select(LoyaltyCard, LoyaltyPromo)
            .join(LoyaltyPromo, LoyaltyPromo.id == LoyaltyCard.promo_id)
            .where(
                LoyaltyCard.tenant_id == self._tenant_id,
                LoyaltyCard.customer_id == customer_id,
                LoyaltyCard.voided_at.is_(None),
                LoyaltyPromo.voided_at.is_(None),
            )
            .order_by(LoyaltyCard.opened_on, LoyaltyCard.created_at, LoyaltyCard.id)
        )
        cards = [
            CardView(
                card_id=card.id,
                promo_id=promo.id,
                promo_name=promo.name,
                earn_type=promo.earn_type,
                progress=await self._progress(card.id),
                threshold=(await self._version(card.version_id)).threshold,
                opened_on=card.opened_on,
                expires_on=card.expires_on,
                completed=card.completed_at is not None,
                expired=card.completed_at is None and is_expired(card.expires_on, today=today),
                needs_review=card.needs_review,
            )
            for card, promo in rows.all()
        ]
        rewards = await self._session.scalars(
            select(Reward)
            .where(
                Reward.tenant_id == self._tenant_id,
                Reward.customer_id == customer_id,
                Reward.voided_at.is_(None),
            )
            .order_by(Reward.created_at, Reward.id)
        )
        return CustomerLoyalty(cards=cards, rewards=list(rewards.all()))

    async def adjust(
        self, customer_id: uuid.UUID, promo_id: uuid.UUID, *, delta: int, reason: str
    ) -> None:
        """Carga o quita sellos a mano (D7C-11), con motivo."""
        await self._enter()
        cleaned = require_reason(reason)[:REASON_MAX]
        await self._require_customer(customer_id)
        promo = await self._promo(promo_id)
        await self._lock_customer(customer_id)
        if delta > (await self._latest_version(promo.id)).threshold * MAX_CARDS_PER_MOVEMENT:
            raise GuardFailedError(f"one adjustment fills at most {MAX_CARDS_PER_MOVEMENT} cards")
        if delta > 0:
            await self._add(
                customer_id,
                promo,
                delta,
                day=await self.local_day(),
                source=LoyaltyEntrySource.AJUSTE,
                reason=cleaned,
            )
        elif delta < 0:
            cards = await self._cards(customer_id, promo.id)
            if not any([await self._progress(card.id) > 0 for card in cards]):
                raise GuardFailedError("there are no stamps to remove")
            await self._remove(
                customer_id,
                promo,
                -delta,
                source=LoyaltyEntrySource.AJUSTE,
                reason=cleaned,
            )
        else:
            raise GuardFailedError("the adjustment cannot be zero")

    async def recalculate(self, customer_id: uuid.UUID) -> None:
        """Vuelve a sincronizar los trabajos del cliente. No reconstruye: agrega diferencias."""
        await self._enter()
        await self._require_customer(customer_id)
        await self._lock_customer(customer_id)
        annotated = (
            select(LoyaltyEntry.job_id)
            .join(LoyaltyCard, LoyaltyCard.id == LoyaltyEntry.card_id)
            .where(
                LoyaltyEntry.tenant_id == self._tenant_id,
                LoyaltyEntry.job_id.is_not(None),
                LoyaltyCard.customer_id == customer_id,
            )
        )
        jobs = await self._session.scalars(
            select(Job)
            .where(
                Job.tenant_id == self._tenant_id,
                Job.voided_at.is_(None),
                (Job.customer_id == customer_id) | Job.id.in_(annotated),
            )
            .order_by(Job.arrived_at, Job.id)
            .execution_options(populate_existing=True)
        )
        for job in jobs.all():
            await self.sync(job)

    # ── Premios ───────────────────────────────────────────────────────────────

    async def grant_reward(
        self,
        *,
        kind: RewardKind,
        reason: str,
        customer_id: uuid.UUID | None = None,
        transferable: bool = False,
        value: int | None = None,
        service_id: uuid.UUID | None = None,
        text: str | None = None,
        expires_on: date | None = None,
    ) -> Reward:
        """Regalo o vale a mano (D7C-1). Sin cliente tiene que ser vale."""
        await self._enter()
        cleaned = require_reason(reason)[:REASON_MAX]
        if customer_id is not None:
            await self._require_customer(customer_id)
        elif not transferable:
            raise GuardFailedError("a reward without a customer must be a transferable voucher")
        if expires_on is not None and expires_on < await self.local_day():
            raise GuardFailedError("the expiry date cannot be in the past")
        value, service_id, text = await self._check_value(kind, value, service_id, text)
        reward = Reward(
            tenant_id=self._tenant_id,
            code=await self._new_code(),
            customer_id=customer_id,
            transferable=transferable,
            origin=RewardOrigin.MANUAL,
            kind=kind,
            reward_value=value,
            reward_service_id=service_id,
            reward_text=text,
            service_ids=[],
            expires_on=expires_on,
            status=RewardStatus.DISPONIBLE,
            reason=cleaned,
            actor_user_id=self._actor_user_id,
        )
        self._session.add(reward)
        await self._session.flush()
        if customer_id is not None:
            await self._notify_reward(customer_id, reward.id)
        return reward

    async def void_reward(self, reward_id: uuid.UUID, *, reason: str) -> Reward:
        await self._enter()
        cleaned = require_reason(reason)[:REASON_MAX]
        reward = await self._session.scalar(
            select(Reward)
            .where(
                Reward.tenant_id == self._tenant_id,
                Reward.id == reward_id,
                Reward.voided_at.is_(None),
            )
            .with_for_update()
        )
        if reward is None:
            raise NotFoundError("rewards", reward_id)
        if reward.status != RewardStatus.DISPONIBLE:
            raise GuardFailedError(f"the reward is {reward.status}, not DISPONIBLE")
        reward.status = RewardStatus.ANULADO
        reward.reason = cleaned
        await self._session.flush()
        return reward

    async def lookup(self, code: str) -> Reward:
        await self._enter()
        reward = await self._session.scalar(
            select(Reward).where(
                Reward.tenant_id == self._tenant_id,
                Reward.code == code.strip().upper(),
                Reward.voided_at.is_(None),
            )
        )
        if reward is None:
            raise NotFoundError("rewards", self._tenant_id)
        return reward
