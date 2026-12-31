"""La cuenta de WhatsApp de un negocio: conectar, actualizar y desconectar (7C.4).

Las llamadas a Meta van dentro de la transacción del pedido: son del dueño y muy poco
frecuentes, y así una falla no deja media cuenta guardada.
"""

import hashlib
import hmac
import uuid
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.services._base import (
    Classifier,
    ServiceBase,
    alive_unique,
    first_match,
)
from app.application.services.card_image import render_card
from app.application.services.errors import AlreadyExistsError, NotFoundError
from app.config.settings import get_settings
from app.domain.enums import NotificationStatus
from app.domain.exceptions import GuardFailedError
from app.domain.void import VoidReason
from app.domain.whatsapp_templates import TEMPLATES, template_spec
from app.infrastructure import meta_whatsapp as meta
from app.infrastructure.secret_box import SecretBoxError, seal, unseal
from app.observability.logger import get_logger
from app.persistence.db._savepoint import (
    SavepointConflictError,
    guarded_savepoint,
    unique_violation_classifier,
)
from app.persistence.db.rls import WHATSAPP_TENANT_FUNCTION
from app.persistence.models.whatsapp import Notification, WhatsappAccount

logger = get_logger(__name__)

PROBLEM_RECONNECT = "RECONNECT"
PROBLEM_TEMPLATES = "TEMPLATES"
PROBLEM_PAYMENT = "PAYMENT"
CANCELLED_DISCONNECTED = "DESCONECTADO"


class NumberNotInAccountError(GuardFailedError):
    """El número pedido no está en la cuenta que el token puede ver."""


def _taken(column: str) -> Classifier:
    name = f"ux_whatsapp_accounts_{column}"
    return unique_violation_classifier(
        name, constraint=name, columns=(f"whatsapp_accounts.{column}",)
    )


_ACCOUNT_TAKEN = first_match(
    _taken("waba_id"), _taken("phone_number_id"), alive_unique("whatsapp_accounts")
)


class WhatsappService(ServiceBase):
    def __init__(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        actor_user_id: uuid.UUID | None,
        client: meta.MetaClient,
    ) -> None:
        super().__init__(session, tenant_id, actor_user_id)
        self._meta = client

    async def account(self) -> WhatsappAccount | None:
        await self._enter()
        found: WhatsappAccount | None = await self._session.scalar(
            select(WhatsappAccount).where(
                WhatsappAccount.tenant_id == self._tenant_id,
                WhatsappAccount.voided_at.is_(None),
            )
        )
        return found

    async def _require_account(self) -> WhatsappAccount:
        account = await self.account()
        if account is None:
            raise NotFoundError("whatsapp_accounts", self._tenant_id)
        return account

    async def _check_waba_is_free(self, waba_id: str) -> None:
        """Antes de tocar nada en Meta: bajo RLS los otros negocios no se ven."""
        if self._session.get_bind().dialect.name == "postgresql":
            owner = await self._session.scalar(
                text(f"SELECT {WHATSAPP_TENANT_FUNCTION}(:w)"), {"w": waba_id}
            )
        else:
            owner = await self._session.scalar(
                select(WhatsappAccount.tenant_id).where(
                    WhatsappAccount.waba_id == waba_id, WhatsappAccount.voided_at.is_(None)
                )
            )
        if owner is not None and owner != self._tenant_id:
            raise AlreadyExistsError(waba_id)

    async def _pin(self, phone_number_id: str) -> str:
        """El PIN de dos pasos del número: Meta rechaza registrarlo de nuevo con otro.

        El guardado si se puede leer; si no, uno **derivado** del secreto de la app: así un
        intento que se cortó (Meta lo registró y acá se deshizo) reintenta con el mismo.
        """
        stored = await self._session.scalar(
            select(WhatsappAccount.pin_encrypted)
            .where(
                WhatsappAccount.tenant_id == self._tenant_id,
                WhatsappAccount.phone_number_id == phone_number_id,
                WhatsappAccount.pin_encrypted.is_not(None),
            )
            .order_by(WhatsappAccount.created_at.desc())
            .limit(1)
        )
        if stored:
            try:
                return unseal(stored)
            except SecretBoxError:
                logger.warning("whatsapp.pin_unreadable")
        secret = get_settings().META_APP_SECRET.encode()
        digest = hmac.new(secret, f"pin:{phone_number_id}".encode(), hashlib.sha256).digest()
        return f"{int.from_bytes(digest[:8]) % 10**6:06d}"

    async def connect(
        self, *, code: str, waba_id: str, phone_number_id: str | None, coexistence: bool
    ) -> WhatsappAccount:
        await self._enter()
        await self._check_waba_is_free(waba_id)
        token = await self._meta.exchange_code(code)
        # El navegador no es de fiar: el número sale de la lista que el token puede ver.
        numbers = await self._meta.phone_numbers(waba_id, token.value)
        chosen = [n for n in numbers if phone_number_id is None or n.id == phone_number_id]
        if len(chosen) != 1:
            raise NumberNotInAccountError("that phone number is not in the WhatsApp account")
        number = chosen[0]

        await self._meta.subscribe(waba_id, token.value)
        pin: str | None = None
        if coexistence:
            try:
                await self._meta.sync_coexistence(number.id, token.value)
            except meta.MetaRejected as error:
                # Solo se puede una vez; los avisos salen igual sin el historial.
                logger.warning("whatsapp.sync_rejected", meta_code=error.code)
        else:
            pin = await self._pin(number.id)
            await self._meta.register(number.id, token.value, pin)

        current = await self.account()
        if current is not None:
            current.voided_at = datetime.now(UTC)
            current.void_reason = VoidReason.DESACTIVADO
        await self._session.flush()
        account = WhatsappAccount(
            tenant_id=self._tenant_id,
            waba_id=waba_id,
            phone_number_id=number.id,
            display_phone=number.display_phone,
            verified_name=number.verified_name,
            token_encrypted=seal(token.value),
            token_expires_at=token.expires_at,
            pin_encrypted=seal(pin) if pin else None,
            coexistence=coexistence,
            templates={},
        )
        try:
            async with guarded_savepoint(self._session, _ACCOUNT_TAKEN):
                self._session.add(account)
        except SavepointConflictError:
            raise AlreadyExistsError(number.id) from None
        await self._sync_templates(account, token.value)
        return account

    async def _sync_templates(self, account: WhatsappAccount, token: str) -> None:
        """Crea las que falten y trae estado y categoría. Si Meta falla, la conexión queda."""
        try:
            found = {t.name: t for t in await self._templates_after_creating(account, token)}
        except meta.MetaAuthError:
            account.problem = PROBLEM_RECONNECT
        except meta.MetaError as error:
            logger.warning("whatsapp.templates_failed", meta_code=error.code)
            account.problem = PROBLEM_TEMPLATES
        else:
            stored = {}
            for kind, template in TEMPLATES.items():
                remote = found.get(template.name)
                stored[kind.value] = {
                    "name": template.name,
                    "status": remote.status if remote else "MISSING",
                    "category": remote.category if remote else "",
                }
            account.templates = stored
            account.problem = None
        await self._session.flush()

    async def _templates_after_creating(
        self, account: WhatsappAccount, token: str
    ) -> list[meta.Template]:
        known = {t["name"] for t in account.templates.values() if t["status"] != "MISSING"}
        missing = [kind for kind, t in TEMPLATES.items() if t.name not in known]
        handle: str | None = None
        for kind in missing:
            if TEMPLATES[kind].image and handle is None:
                handle = await self._meta.upload_sample(_sample_card(), token)
            await self._meta.create_template(account.waba_id, token, template_spec(kind, handle))
        return await self._meta.templates(account.waba_id, token)

    async def refresh(self) -> WhatsappAccount:
        account = await self._require_account()
        try:
            token = unseal(account.token_encrypted)
        except SecretBoxError:
            account.problem = PROBLEM_RECONNECT
            await self._session.flush()
            return account
        await self._sync_templates(account, token)
        return account

    async def disconnect(self) -> None:
        account = await self._require_account()
        try:
            await self._meta.unsubscribe(account.waba_id, unseal(account.token_encrypted))
        except (meta.MetaError, SecretBoxError):
            logger.warning("whatsapp.unsubscribe_failed")
        account.voided_at = datetime.now(UTC)
        account.void_reason = VoidReason.DESACTIVADO
        await self._session.execute(
            update(Notification)
            .where(
                Notification.tenant_id == self._tenant_id,
                Notification.status == NotificationStatus.PENDIENTE,
                Notification.voided_at.is_(None),
            )
            .values(
                status=NotificationStatus.CANCELADO,
                last_error=CANCELLED_DISCONNECTED,
                updated_at=func.now(),
            )
            .execution_options(synchronize_session=False)
        )
        await self._session.flush()


def _sample_card() -> bytes:
    """La imagen de ejemplo que Meta revisa junto con la plantilla. Datos inventados."""
    return render_card(
        business="Lavadero Ejemplo",
        customer_first_name="Ana",
        progress=1,
        threshold=5,
        reward_label="Lavado gratis",
        expires_on=date.today() + timedelta(days=90),
    )


def settle_templates(account: WhatsappAccount) -> None:
    """Con las dos aprobadas ya no hay problema de plantillas que mostrar."""
    approved = all(
        account.templates.get(kind.value, {}).get("status") == "APPROVED" for kind in TEMPLATES
    )
    if approved and account.problem == PROBLEM_TEMPLATES:
        account.problem = None


__all__ = [
    "CANCELLED_DISCONNECTED",
    "PROBLEM_PAYMENT",
    "PROBLEM_RECONNECT",
    "PROBLEM_TEMPLATES",
    "settle_templates",
    "NumberNotInAccountError",
    "WhatsappService",
]
