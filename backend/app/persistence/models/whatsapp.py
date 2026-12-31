"""Avisos por WhatsApp — FASE-7C-CONTRATO §2 y §5: cuenta del negocio, permisos y cola.

El consentimiento es append-only: el último registro manda y queda atado al teléfono con el que
se dio. Los secretos de la cuenta se guardan cifrados (`infrastructure/secret_box.py`).
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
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
    CONSENT_SOURCE_ENUM,
    NOTIFICATION_KIND_ENUM,
    NOTIFICATION_STATUS_ENUM,
    ConsentSource,
    NotificationKind,
    NotificationStatus,
)
from app.persistence.db.base import PGJSONB, Base, TenantScopedModel, UUIDPrimaryKeyMixin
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


def _alive_index(name: str, column: str) -> Index:
    return Index(name, column, unique=True, postgresql_where=text(ALIVE), sqlite_where=text(ALIVE))


class WhatsappAccount(TenantScopedModel):
    """El número conectado de un negocio. Uno vivo por negocio; el número y la cuenta de Meta,
    uno vivo **entre todos**: el webhook resuelve el negocio por `waba_id`."""

    __tablename__ = "whatsapp_accounts"
    __table_args__ = voidable_table_args(
        parent_key(),
        _alive_index("ux_whatsapp_accounts_tenant_id", "tenant_id"),
        _alive_index("ux_whatsapp_accounts_waba_id", "waba_id"),
        _alive_index("ux_whatsapp_accounts_phone_number_id", "phone_number_id"),
    )

    waba_id: Mapped[str] = mapped_column(Text, nullable=False)
    phone_number_id: Mapped[str] = mapped_column(Text, nullable=False)
    display_phone: Mapped[str] = mapped_column(Text, nullable=False)
    verified_name: Mapped[str] = mapped_column(Text, nullable=False)
    token_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    token_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    pin_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    coexistence: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    #: `{"TARJETA": {"name", "status", "category"}, "PREMIO": {...}}`
    templates: Mapped[dict[str, Any]] = mapped_column(
        PGJSONB, nullable=False, default=dict, server_default=text("'{}'")
    )
    #: Lo que el dueño tiene que resolver (volver a conectar, medio de pago). `None` = nada.
    problem: Mapped[str | None] = mapped_column(Text, nullable=True)


class CustomerConsent(Base, UUIDPrimaryKeyMixin, TenantMixin):
    """Permiso dado o retirado. Append-only."""

    __tablename__ = "customer_consents"
    __table_args__ = (
        parent_key(),
        tenant_fk("customer_id", "customers"),
        tenant_fk("actor_user_id", "users"),
        tenant_index("customer_consents", "customer_id"),
        tenant_index("customer_consents", "actor_user_id"),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    granted: Mapped[bool] = mapped_column(Boolean, nullable=False)
    #: El número con el que se dio: si el cliente cambia de teléfono, no vale.
    phone_e164: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[ConsentSource] = mapped_column(
        pg_enum(ConsentSource, CONSENT_SOURCE_ENUM), nullable=False
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )


class Notification(TenantScopedModel):
    """Un aviso en la cola. Un premio y una tarjeta se avisan una sola vez."""

    __tablename__ = "notifications"
    __table_args__ = voidable_table_args(
        parent_key(),
        tenant_fk("customer_id", "customers"),
        tenant_fk("card_id", "loyalty_cards"),
        tenant_fk("reward_id", "rewards"),
        tenant_index("notifications", "customer_id"),
        tenant_index("notifications", "card_id"),
        tenant_index("notifications", "reward_id"),
        UniqueConstraint("tenant_id", "reward_id", "kind"),
        UniqueConstraint("tenant_id", "card_id", "kind"),
        Index("ix_notifications_status_next_attempt_at", "status", "next_attempt_at"),
        Index("ix_notifications_meta_message_id", "meta_message_id"),
        check("(kind = 'TARJETA') = (card_id IS NOT NULL)", "tarjeta_coherente"),
        check("(kind = 'PREMIO') = (reward_id IS NOT NULL)", "premio_coherente"),
        check("attempts >= 0", "intentos_no_negativos"),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    kind: Mapped[NotificationKind] = mapped_column(
        pg_enum(NotificationKind, NOTIFICATION_KIND_ENUM), nullable=False
    )
    card_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    reward_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    status: Mapped[NotificationStatus] = mapped_column(
        pg_enum(NotificationStatus, NOTIFICATION_STATUS_ENUM),
        nullable=False,
        default=NotificationStatus.PENDIENTE,
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    meta_message_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Código de Meta o motivo de cancelación; nunca el cuerpo de la respuesta.
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
