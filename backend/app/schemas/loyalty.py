"""Fidelidad — FASE-7C-CONTRATO §4 (PR 7C.1). Importes en centavos; porcentajes en puntos básicos.

`extra="ignore"`: el `tenant_id` de un cuerpo se descarta.
"""

import datetime as dt
import uuid
from typing import Annotated, Self

from pydantic import BeforeValidator, Field, model_validator

from app.application.services.loyalty_reports import (
    CustomerLine,
    LoyaltySummary,
    RewardLine,
    StampedJob,
)
from app.application.services.loyalty_service import CardView, CustomerLoyalty, PromoRule
from app.application.services.raffle_service import Participant, RaffleLine
from app.domain.enums import EarnType, RewardKind, RewardOrigin, RewardStatus
from app.persistence.models.loyalty import (
    PROMO_NAME_MAX,
    REASON_MAX,
    REWARD_TEXT_MAX,
    LoyaltyPromo,
    LoyaltyPromoVersion,
    Reward,
)
from app.schemas.auth import _sin_nul
from app.schemas.bookings import MAX_AMOUNT_CENTS
from app.schemas.catalog import _Body
from app.schemas.common import CamelModel, PaginatedResponse
from app.schemas.operation import MAX_SERVICES, Name, OccurredBody, Phone

#: Topes holgados: nadie pide mil visitas ni premios que venzan dentro de diez años.
MAX_DAYS = 3650
CODE_MAX = 20

PromoName = Annotated[
    str, BeforeValidator(_sin_nul), Field(min_length=1, max_length=PROMO_NAME_MAX)
]
RewardText = Annotated[str, BeforeValidator(_sin_nul), Field(max_length=REWARD_TEXT_MAX)]
Why = Annotated[str, BeforeValidator(_sin_nul), Field(min_length=1, max_length=REASON_MAX)]
Positive = Annotated[int, Field(gt=0, le=MAX_AMOUNT_CENTS)]
Days = Annotated[int, Field(gt=0, le=MAX_DAYS)]


# ── Cuerpos ──────────────────────────────────────────────────────────────────


class RuleBody(_Body):
    #: Visitas o centavos, según `earn_type`.
    threshold: Positive
    #: Servicios que cuentan; vacío = todos.
    service_ids: Annotated[list[uuid.UUID], Field(max_length=MAX_SERVICES)] = []
    card_days: Days | None = None
    reward_days: Days | None = None
    reward_kind: RewardKind
    #: Puntos básicos (`PORCENTAJE`) o centavos (`MONTO`).
    reward_value: Positive | None = None
    reward_service_id: uuid.UUID | None = None
    reward_text: RewardText | None = None

    def rule(self) -> PromoRule:
        return PromoRule(
            threshold=self.threshold,
            service_ids=frozenset(self.service_ids),
            card_days=self.card_days,
            reward_days=self.reward_days,
            reward_kind=self.reward_kind,
            reward_value=self.reward_value,
            reward_service_id=self.reward_service_id,
            reward_text=self.reward_text,
        )


class PromoCreateBody(_Body):
    name: PromoName
    earn_type: EarnType
    rule: RuleBody
    active: bool = True


class PromoPatchBody(_Body):
    name: PromoName
    rule: RuleBody


class AdjustBody(_Body):
    promo_id: uuid.UUID
    #: Sellos (visitas) o centavos (gasto); negativo para quitar.
    delta: Annotated[int, Field(ge=-MAX_AMOUNT_CENTS, le=MAX_AMOUNT_CENTS)]
    reason: Why


class GrantRewardBody(_Body):
    customer_id: uuid.UUID | None = None
    #: Vale: se canjea con el código.
    transferable: bool = False
    kind: RewardKind
    value: Positive | None = None
    service_id: uuid.UUID | None = None
    text: RewardText | None = None
    expires_on: dt.date | None = None
    reason: Why


class VoidRewardBody(_Body):
    reason: Why


class ApplyRewardBody(OccurredBody):
    """Por código (vale o premio dictado) o por id (elegido de la lista del cliente)."""

    code: Annotated[str, BeforeValidator(_sin_nul), Field(max_length=CODE_MAX)] | None = None
    reward_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _one(self) -> Self:
        if (self.code is None) == (self.reward_id is None):
            raise ValueError("send either code or reward_id")
        return self


class RemoveRewardBody(OccurredBody):
    reason: Why | None = None


class AssignCustomerBody(OccurredBody):
    """Un cliente existente (`customer_id`) o uno por nombre y teléfono."""

    customer_id: uuid.UUID | None = None
    name: Name | None = None
    phone: Phone | None = None
    #: Obligatorio para cambiar un cliente ya puesto.
    reason: Why | None = None
    whatsapp_consent: bool = False

    @model_validator(mode="after")
    def _who(self) -> Self:
        written = bool((self.name or "").strip() or (self.phone or "").strip())
        if (self.customer_id is None) != written:
            raise ValueError("send either customer_id or name/phone")
        return self


class RaffleCreateBody(_Body):
    name: PromoName
    #: Días del negocio, los dos inclusive.
    date_from: dt.date
    date_to: dt.date
    min_visits: Annotated[int, Field(gt=0, le=9999)]
    reward_days: Days | None = None
    reward_kind: RewardKind
    #: Puntos básicos (`PORCENTAJE`) o centavos (`MONTO`).
    reward_value: Positive | None = None
    reward_service_id: uuid.UUID | None = None
    reward_text: RewardText | None = None


# ── Respuestas ───────────────────────────────────────────────────────────────


class RuleResponse(CamelModel):
    threshold: int
    service_ids: list[uuid.UUID]
    card_days: int | None
    reward_days: int | None
    reward_kind: RewardKind
    reward_value: int | None
    reward_service_id: uuid.UUID | None
    reward_text: str | None


class PromoResponse(CamelModel):
    id: uuid.UUID
    name: str
    earn_type: EarnType
    active: bool
    #: Tarjetas a medias y vigentes: lo que se descarta al eliminarla.
    open_cards: int
    rule: RuleResponse

    @classmethod
    def of(
        cls, promo: LoyaltyPromo, version: LoyaltyPromoVersion, active: bool, open_cards: int
    ) -> "PromoResponse":
        return cls(
            id=promo.id,
            name=promo.name,
            earn_type=promo.earn_type,
            active=active,
            open_cards=open_cards,
            rule=RuleResponse.model_validate(version),
        )


class DeletedPromoResponse(CamelModel):
    discarded_cards: int


class CardResponse(CamelModel):
    card_id: uuid.UUID
    promo_id: uuid.UUID
    promo_name: str
    earn_type: EarnType
    progress: int
    threshold: int
    opened_on: dt.date
    expires_on: dt.date | None
    completed: bool
    expired: bool
    needs_review: bool

    @classmethod
    def of(cls, card: CardView) -> "CardResponse":
        return cls.model_validate(card)


class RewardResponse(CamelModel):
    id: uuid.UUID
    code: str
    customer_id: uuid.UUID | None
    customer_name: str | None = None
    transferable: bool
    origin: RewardOrigin
    promo_id: uuid.UUID | None
    kind: RewardKind
    reward_value: int | None
    reward_service_id: uuid.UUID | None
    reward_text: str | None
    expires_on: dt.date | None
    expired: bool = False
    status: RewardStatus
    job_id: uuid.UUID | None
    redeemed_at: dt.datetime | None
    #: Lo que descontó al canjearse.
    discount_cents: int = 0

    @classmethod
    def of(cls, reward: Reward) -> "RewardResponse":
        return cls.model_validate(reward)

    @classmethod
    def of_line(cls, line: RewardLine) -> "RewardResponse":
        return cls.model_validate(line.reward).model_copy(
            update={
                "customer_name": line.customer_name,
                "expired": line.expired,
                "discount_cents": line.discount_cents,
            }
        )


class CustomerLoyaltyResponse(CamelModel):
    cards: list[CardResponse]
    rewards: list[RewardResponse]

    @classmethod
    def of(cls, view: CustomerLoyalty, today: dt.date) -> "CustomerLoyaltyResponse":
        rewards = []
        for reward in view.rewards:
            out = RewardResponse.of(reward)
            expired = (
                reward.status == RewardStatus.DISPONIBLE
                and reward.expires_on is not None
                and reward.expires_on < today
            )
            rewards.append(out.model_copy(update={"expired": expired}))
        return cls(cards=[CardResponse.of(c) for c in view.cards], rewards=rewards)


class LoyaltyCustomerResponse(CamelModel):
    customer_id: uuid.UUID
    name: str
    phone_e164: str | None
    cards: list[CardResponse]
    available_rewards: int
    last_visit: dt.date | None

    @classmethod
    def of(cls, line: CustomerLine) -> "LoyaltyCustomerResponse":
        return cls(
            customer_id=line.customer_id,
            name=line.name,
            phone_e164=line.phone_e164,
            cards=[CardResponse.of(c) for c in line.cards],
            available_rewards=line.available_rewards,
            last_visit=line.last_visit,
        )


class SummaryResponse(CamelModel):
    customers_with_card: int
    one_away: int
    rewards_available: int
    rewards_redeemed: int
    rewards_expired: int
    reward_cost_cents: int
    stamped_revenue_cents: int
    visitors: int
    returning: int

    @classmethod
    def of(cls, summary: LoyaltySummary) -> "SummaryResponse":
        return cls.model_validate(summary)


class StampedJobResponse(CamelModel):
    job_id: uuid.UUID
    customer_name: str | None
    arrived_at: dt.datetime
    amount_cents: int

    @classmethod
    def of(cls, job: StampedJob) -> "StampedJobResponse":
        return cls.model_validate(job)


class StampedJobsResponse(PaginatedResponse[StampedJobResponse]):
    #: La suma de **toda** la lista, no solo de la página.
    total_cents: int


class RaffleResponse(CamelModel):
    id: uuid.UUID
    name: str
    date_from: dt.date
    date_to: dt.date
    min_visits: int
    reward_days: int | None
    reward_kind: RewardKind
    reward_value: int | None
    reward_service_id: uuid.UUID | None
    reward_text: str | None
    drawn_at: dt.datetime | None
    winner_name: str | None = None
    #: El código del premio que se llevó el ganador.
    reward_code: str | None = None

    @classmethod
    def of(cls, line: RaffleLine) -> "RaffleResponse":
        return cls.model_validate(line.raffle).model_copy(
            update={"winner_name": line.winner_name, "reward_code": line.reward_code}
        )


class ParticipantResponse(CamelModel):
    customer_id: uuid.UUID
    name: str
    #: Visitas pagas del período.
    visits: int

    @classmethod
    def of(cls, participant: Participant) -> "ParticipantResponse":
        return cls.model_validate(participant)
