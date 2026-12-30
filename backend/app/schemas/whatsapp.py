"""WhatsApp del negocio (FASE-7C-CONTRATO §5). Nunca sale el token, el PIN ni un id de Meta."""

from datetime import datetime

from pydantic import BaseModel, Field

from app.domain.enums import NotificationKind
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
