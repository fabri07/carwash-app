"""Fidelidad — FASE-7C-CONTRATO §2: promos, versiones de regla, tarjetas, sellos y premios.

La regla de una promo vive en `loyalty_promo_versions`, que **no se edita**: cambiar la
promo crea una versión nueva y cada tarjeta conserva la suya (D7C-4). Los sellos son
movimientos append-only: el avance de una tarjeta es su suma, nunca se reconstruye.
"""

import uuid
from datetime import UTC, date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.enums import (
    EARN_TYPE_ENUM,
    LOYALTY_ENTRY_SOURCE_ENUM,
    REWARD_KIND_ENUM,
    REWARD_ORIGIN_ENUM,
    REWARD_STATUS_ENUM,
    EarnType,
    LoyaltyEntrySource,
    RewardKind,
    RewardOrigin,
    RewardStatus,
)
from app.persistence.db.base import (
    PGTEXTARRAY,
    Base,
    TenantScopedModel,
    UUIDPrimaryKeyMixin,
)
from app.persistence.db.mixins import TenantMixin
from app.persistence.models._constraints import (
    ALIVE,
    check,
    parent_key,
    pg_enum,
    tenant_fk,
    tenant_index,
    voidable_table_args,
)

PROMO_NAME_MAX = 60
REWARD_TEXT_MAX = 120
REASON_MAX = 200

#: Cada tipo de premio exige su dato (se usa en las versiones y en los premios).
REWARD_VALUE_SQL = (
    "(reward_kind <> 'PORCENTAJE' OR coalesce(reward_value, 0) BETWEEN 1 AND 10000) "
    "AND (reward_kind <> 'MONTO' OR coalesce(reward_value, 0) > 0) "
    "AND (reward_kind <> 'SERVICIO_GRATIS' OR reward_service_id IS NOT NULL) "
    "AND (reward_kind <> 'TEXTO' OR reward_text IS NOT NULL)"
)


class LoyaltyPromo(TenantScopedModel):
    """Una promo. Eliminarla es anularla con `DESACTIVADO` (§1.3)."""

    __tablename__ = "loyalty_promos"
    __table_args__ = voidable_table_args(
        parent_key(),
        check(f"length(name) BETWEEN 1 AND {PROMO_NAME_MAX}", "nombre_largo"),
    )

    name: Mapped[str] = mapped_column(Text, nullable=False)
    #: No cambia: otra forma de ganar es otra promo.
    earn_type: Mapped[EarnType] = mapped_column(pg_enum(EarnType, EARN_TYPE_ENUM), nullable=False)


class LoyaltyPromoVersion(TenantScopedModel):
    """La regla vigente en un momento. Inmutable."""

    __tablename__ = "loyalty_promo_versions"
    __table_args__ = voidable_table_args(
        parent_key(),
        tenant_fk("promo_id", "loyalty_promos"),
        tenant_fk("reward_service_id", "services"),
        tenant_index("loyalty_promo_versions", "promo_id"),
        tenant_index("loyalty_promo_versions", "reward_service_id"),
        UniqueConstraint("tenant_id", "promo_id", "number"),
        check("threshold > 0", "umbral_positivo"),
        check("card_days IS NULL OR card_days > 0", "vence_tarjeta_positivo"),
        check("reward_days IS NULL OR reward_days > 0", "vence_premio_positivo"),
        check(REWARD_VALUE_SQL, "premio_coherente"),
    )

    promo_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    #: Visitas o centavos, según `earn_type` de la promo.
    threshold: Mapped[int] = mapped_column(BigInteger, nullable=False)
    #: Servicios que cuentan (ids como texto). Vacío = todos.
    service_ids: Mapped[list[str]] = mapped_column(PGTEXTARRAY, nullable=False, default=list)
    card_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reward_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reward_kind: Mapped[RewardKind] = mapped_column(
        pg_enum(RewardKind, REWARD_KIND_ENUM), nullable=False
    )
    #: Puntos básicos (`PORCENTAJE`) o centavos (`MONTO`).
    reward_value: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    reward_service_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    reward_text: Mapped[str | None] = mapped_column(Text, nullable=True)


class LoyaltyPromoPeriod(TenantScopedModel):
    """Cuándo estuvo prendida. Un trabajo cuenta si llegó dentro de un período (§1.1)."""

    __tablename__ = "loyalty_promo_periods"
    __table_args__ = voidable_table_args(
        parent_key(),
        tenant_fk("promo_id", "loyalty_promos"),
        tenant_index("loyalty_promo_periods", "promo_id"),
        Index(
            "ux_loyalty_promo_periods_tenant_id_promo_id",
            "tenant_id",
            "promo_id",
            unique=True,
            postgresql_where=text(f"deactivated_at IS NULL AND {ALIVE}"),
            sqlite_where=text(f"deactivated_at IS NULL AND {ALIVE}"),
        ),
    )

    promo_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    activated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deactivated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LoyaltyCard(TenantScopedModel):
    """Una tarjeta de un cliente en una promo."""

    __tablename__ = "loyalty_cards"
    __table_args__ = voidable_table_args(
        parent_key(),
        tenant_fk("promo_id", "loyalty_promos"),
        tenant_fk("version_id", "loyalty_promo_versions"),
        tenant_fk("customer_id", "customers"),
        tenant_index("loyalty_cards", "promo_id"),
        tenant_index("loyalty_cards", "version_id"),
        tenant_index("loyalty_cards", "customer_id", "promo_id"),
    )

    promo_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    customer_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    #: Fecha local del primer sello; el vencimiento corre desde acá.
    opened_on: Mapped[date] = mapped_column(Date, nullable=False)
    expires_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Quedó completa con menos sellos porque su premio ya se había usado.
    needs_review: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )


class LoyaltyEntry(Base, UUIDPrimaryKeyMixin, TenantMixin):
    """Append-only: sin `updated_at` ni anulación; corregir es otro movimiento."""

    __tablename__ = "loyalty_entries"
    __table_args__ = (
        parent_key(),
        tenant_fk("card_id", "loyalty_cards"),
        tenant_fk("job_id", "jobs"),
        tenant_fk("actor_user_id", "users"),
        tenant_index("loyalty_entries", "card_id"),
        tenant_index("loyalty_entries", "job_id"),
        tenant_index("loyalty_entries", "actor_user_id"),
        check("delta <> 0", "delta_no_nulo"),
        check("source <> 'AJUSTE' OR reason IS NOT NULL", "ajuste_con_motivo"),
    )

    card_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    #: `NULL` en los ajustes a mano.
    job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    #: Sellos (visitas) o centavos (gasto). Negativo al descontar.
    delta: Mapped[int] = mapped_column(BigInteger, nullable=False)
    source: Mapped[LoyaltyEntrySource] = mapped_column(
        pg_enum(LoyaltyEntrySource, LOYALTY_ENTRY_SOURCE_ENUM), nullable=False
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )


class Reward(TenantScopedModel):
    """Un premio o vale. Copia su valor al nacer: editar la promo no lo cambia (§1.4)."""

    __tablename__ = "rewards"
    __table_args__ = voidable_table_args(
        parent_key(),
        tenant_fk("customer_id", "customers"),
        tenant_fk("promo_id", "loyalty_promos"),
        tenant_fk("card_id", "loyalty_cards"),
        tenant_fk("reward_service_id", "services"),
        tenant_fk("job_id", "jobs"),
        tenant_fk("actor_user_id", "users"),
        tenant_index("rewards", "customer_id"),
        tenant_index("rewards", "promo_id"),
        tenant_index("rewards", "card_id"),
        tenant_index("rewards", "reward_service_id"),
        tenant_index("rewards", "job_id"),
        tenant_index("rewards", "actor_user_id"),
        UniqueConstraint("tenant_id", "code"),
        Index(
            "ux_rewards_canjeado_tenant_id_job_id",
            "tenant_id",
            "job_id",
            unique=True,
            postgresql_where=text(f"status = 'CANJEADO' AND {ALIVE}"),
            sqlite_where=text(f"status = 'CANJEADO' AND {ALIVE}"),
        ),
        check("(status = 'CANJEADO') = (job_id IS NOT NULL)", "canje_coherente"),
        check("customer_id IS NOT NULL OR transferable", "con_cliente_o_vale"),
        check(REWARD_VALUE_SQL.replace("reward_kind", "kind"), "premio_coherente"),
    )

    code: Mapped[str] = mapped_column(Text, nullable=False)
    customer_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    #: Vale: se canjea con el código aunque lo traiga otra persona.
    transferable: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    origin: Mapped[RewardOrigin] = mapped_column(
        pg_enum(RewardOrigin, REWARD_ORIGIN_ENUM), nullable=False
    )
    promo_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    card_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    kind: Mapped[RewardKind] = mapped_column(pg_enum(RewardKind, REWARD_KIND_ENUM), nullable=False)
    reward_value: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    reward_service_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    reward_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Sobre qué servicios aplica el % o el monto. Vacío = todos.
    service_ids: Mapped[list[str]] = mapped_column(PGTEXTARRAY, nullable=False, default=list)
    expires_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[RewardStatus] = mapped_column(
        pg_enum(RewardStatus, REWARD_STATUS_ENUM),
        nullable=False,
        default=RewardStatus.DISPONIBLE,
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    redeemed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Motivo del regalo a mano.
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)


class Raffle(TenantScopedModel):
    """Un sorteo (§1.5). No se edita; antes de sortear se puede anular."""

    __tablename__ = "raffles"
    __table_args__ = voidable_table_args(
        parent_key(),
        tenant_fk("reward_service_id", "services"),
        tenant_fk("winner_customer_id", "customers"),
        tenant_fk("reward_id", "rewards"),
        tenant_fk("actor_user_id", "users"),
        tenant_index("raffles", "reward_service_id"),
        tenant_index("raffles", "winner_customer_id"),
        tenant_index("raffles", "reward_id"),
        tenant_index("raffles", "actor_user_id"),
        check(f"length(name) BETWEEN 1 AND {PROMO_NAME_MAX}", "nombre_largo"),
        check("date_from <= date_to", "periodo_ordenado"),
        check("min_visits > 0", "visitas_positivas"),
        check("reward_days IS NULL OR reward_days > 0", "vence_premio_positivo"),
        check(REWARD_VALUE_SQL, "premio_coherente"),
        check(
            "(drawn_at IS NULL) = (winner_customer_id IS NULL) "
            "AND (drawn_at IS NULL) = (reward_id IS NULL)",
            "sorteo_coherente",
        ),
    )

    name: Mapped[str] = mapped_column(Text, nullable=False)
    #: Días del negocio, los dos inclusive.
    date_from: Mapped[date] = mapped_column(Date, nullable=False)
    date_to: Mapped[date] = mapped_column(Date, nullable=False)
    min_visits: Mapped[int] = mapped_column(Integer, nullable=False)
    reward_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reward_kind: Mapped[RewardKind] = mapped_column(
        pg_enum(RewardKind, REWARD_KIND_ENUM), nullable=False
    )
    reward_value: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    reward_service_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    reward_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    drawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    winner_customer_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    reward_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    actor_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)


class RaffleEntry(Base, UUIDPrimaryKeyMixin, TenantMixin):
    """Quién participó, escrito al sortear. Append-only."""

    __tablename__ = "raffle_entries"
    __table_args__ = (
        parent_key(),
        tenant_fk("raffle_id", "raffles"),
        tenant_fk("customer_id", "customers"),
        tenant_index("raffle_entries", "raffle_id"),
        tenant_index("raffle_entries", "customer_id"),
        UniqueConstraint("tenant_id", "raffle_id", "customer_id"),
        check("visits > 0", "visitas_positivas"),
    )

    raffle_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    customer_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    visits: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )
