"""WhatsApp del negocio (FASE-7C-CONTRATO §5). Nunca sale el token, el PIN ni un id de Meta."""

import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.application.services.notification_admin import NotificationLine
from app.domain.enums import NotificationKind, NotificationStatus
from app.persistence.models.whatsapp import WhatsappAccount


class ConnectBody(BaseModel):
    code: str = Field(min_length=1, max_length=2000)
    waba_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    phone_number_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    coexistence: bool = False


class TemplateState(BaseModel):
    kind: NotificationKind
    name: str
    status: str
    category: str


class AccountData(BaseModel):
    display_phone: str
    verified_name: str
    coexistence: bool
    templates: list[TemplateState]
    #: `RECONNECT`, `TEMPLATES`, `PAYMENT` o nada.
    problem: str | None
    expires_at: datetime | None

    @classmethod
    def of(cls, account: WhatsappAccount) -> "AccountData":
        return cls(
            display_phone=account.display_phone,
            verified_name=account.verified_name,
            coexistence=account.coexistence,
            templates=[
                TemplateState(kind=NotificationKind(kind), **data)
                for kind, data in sorted(account.templates.items())
            ],
            problem=account.problem,
            expires_at=account.token_expires_at,
        )


class WhatsappAccountResponse(BaseModel):
    #: La plataforma tiene la app de Meta configurada: se puede mostrar el botón.
    available: bool
    app_id: str | None
    config_id: str | None
    account: AccountData | None


class NotificationResponse(BaseModel):
    id: uuid.UUID
    kind: NotificationKind
    status: NotificationStatus
    customer_id: uuid.UUID
    customer_name: str
    #: Código de Meta o motivo de cancelación; la pantalla lo traduce.
    reason: str | None
    created_at: datetime

    @classmethod
    def of(cls, line: NotificationLine) -> "NotificationResponse":
        row = line.notification
        return cls(
            id=row.id,
            kind=row.kind,
            status=row.status,
            customer_id=row.customer_id,
            customer_name=line.customer_name,
            reason=row.last_error,
            created_at=row.created_at,
        )
