"""Manda los avisos en cola (FASE-7C-CONTRATO §5). Lo corre el worker, sin sesión de usuario.

Cada aviso se toma **de a uno** y se confirma como `ENVIANDO` antes de llamar a Meta: si el
proceso se corta, a lo sumo ese queda en duda (`INCIERTO`, sin reenvío automático). Por negocio,
con `app.tenant_id` fijado. A los logs no van ni el teléfono ni el nombre ni el código.
"""

import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from time import monotonic
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.services._base import as_aware
from app.application.services.card_image import card_picture
from app.application.services.consent_service import ConsentService
from app.application.services.operation_service import NO_NAME
from app.application.services.whatsapp_service import (
    PROBLEM_PAYMENT,
    PROBLEM_RECONNECT,
    settle_templates,
)
from app.domain.enums import NotificationKind, NotificationStatus, RewardStatus
from app.domain.loyalty import is_expired, reward_label
from app.domain.money import format_ars
from app.domain.whatsapp_templates import LANGUAGE, TEMPLATES
from app.infrastructure import meta_whatsapp as meta
from app.infrastructure.secret_box import SecretBoxError, unseal
from app.observability.logger import get_logger
from app.persistence.db.rls import NOTIFICATION_TENANTS_FUNCTION
from app.persistence.db.session import SessionFactory
from app.persistence.db.tenant_context import set_tenant_context
from app.persistence.models import (
    Customer,
    LoyaltyCard,
    LoyaltyEntry,
    LoyaltyPromo,
    LoyaltyPromoVersion,
    Reward,
    Service,
    Tenant,
)
from app.persistence.models.whatsapp import Notification, WhatsappAccount

logger = get_logger(__name__)

RETRY_DELAYS = (60, 300, 1800, 7200, 43200)
STALE_AFTER = timedelta(minutes=10)
#: Plantilla sin aprobar o conexión caída: se espera sin gastar intentos, hasta este tope.
GIVE_UP_AFTER = timedelta(days=7)
POSTPONE = timedelta(hours=1)
#: Por negocio y por vuelta: ninguno acapara al resto.
BATCH = 50

NO_PERMISSION = "SIN_PERMISO"
NO_PHONE = "SIN_TELEFONO"
REWARD_GONE = "PREMIO_NO_DISPONIBLE"
REWARD_EXPIRED = "PREMIO_VENCIDO"
CARD_CLOSED = "TARJETA_CERRADA"
DISCONNECTED = "DESCONECTADO"
NO_CONNECTION = "SIN_CONEXION"
NO_TEMPLATE = "PLANTILLA_SIN_APROBAR"
NO_ANSWER = "SIN_RESPUESTA"
INTERNAL = "ERROR_INTERNO"


@dataclass(frozen=True)
class _Message:
    to: str
    template: str
    params: list[str]
    image: bytes | None
    phone_number_id: str
    token: str


@asynccontextmanager
async def _tx(factory: SessionFactory, tenant_id: uuid.UUID) -> AsyncIterator[AsyncSession]:
    async with factory() as session:
        try:
            await set_tenant_context(session, tenant_id)
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise


async def _pending_tenants(factory: SessionFactory, now: datetime) -> list[uuid.UUID]:
    async with factory() as session:
        if session.get_bind().dialect.name == "postgresql":
            rows = await session.scalars(
                text(f"SELECT {NOTIFICATION_TENANTS_FUNCTION}(:now)"), {"now": now}
            )
        else:
            rows = await session.scalars(select(Notification.tenant_id).distinct())
        found = list(rows.all())
        await session.commit()
        return found


async def _claim(session: AsyncSession, tenant_id: uuid.UUID, now: datetime) -> uuid.UUID | None:
    stale = await session.scalars(
        select(Notification)
        .where(
            Notification.tenant_id == tenant_id,
            Notification.voided_at.is_(None),
            Notification.status == NotificationStatus.ENVIANDO,
            or_(Notification.locked_at.is_(None), Notification.locked_at < now - STALE_AFTER),
        )
        .with_for_update(skip_locked=True)
    )
    for lost in stale.all():
        lost.status, lost.last_error = NotificationStatus.INCIERTO, NO_ANSWER
    row = await session.scalar(
        select(Notification)
        .where(
            Notification.tenant_id == tenant_id,
            Notification.voided_at.is_(None),
            Notification.status == NotificationStatus.PENDIENTE,
            Notification.next_attempt_at <= now,
        )
        .order_by(Notification.next_attempt_at, Notification.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if row is None:
        await session.flush()
        return None
    row.status, row.locked_at = NotificationStatus.ENVIANDO, now
    await session.flush()
    return row.id


def _clean(value: str) -> str:
    """Meta no admite saltos de línea, tabs ni muchos espacios en una variable."""
    return " ".join(value.split())


def _cancel(row: Notification, reason: str) -> None:
    row.status, row.last_error = NotificationStatus.CANCELADO, reason


def _wait(row: Notification, reason: str, now: datetime) -> None:
    """Más tarde, sin gastar intentos; a los 7 días se cancela."""
    if now - as_aware(row.created_at) > GIVE_UP_AFTER:
        _cancel(row, reason)
        return
    row.status, row.last_error = NotificationStatus.PENDIENTE, reason
    row.next_attempt_at = now + POSTPONE


def _retry(row: Notification, reason: str, now: datetime) -> None:
    if row.attempts >= len(RETRY_DELAYS):
        row.status = NotificationStatus.FALLIDO
    else:
        row.status = NotificationStatus.PENDIENTE
        row.next_attempt_at = now + timedelta(seconds=RETRY_DELAYS[row.attempts])
        row.attempts += 1
    row.last_error = reason


async def _account(session: AsyncSession, tenant_id: uuid.UUID) -> WhatsappAccount | None:
    found: WhatsappAccount | None = await session.scalar(
        select(WhatsappAccount).where(
            WhatsappAccount.tenant_id == tenant_id, WhatsappAccount.voided_at.is_(None)
        )
    )
    return found


async def _refresh_templates(account: WhatsappAccount, token: str, client: meta.MetaClient) -> None:
    """El webhook avisa cuando Meta aprueba; si se perdió, se pregunta acá."""
    try:
        remote = {t.name: t for t in await client.templates(account.waba_id, token)}
    except meta.MetaAuthError:
        raise
    except meta.MetaError as error:
        logger.warning("whatsapp.templates_failed", meta_code=error.code)
        return
    updated = dict(account.templates)
    for kind, template in TEMPLATES.items():
        found = remote.get(template.name)
        if found is not None:
            updated[kind.value] = {
                "name": template.name,
                "status": found.status,
                "category": found.category,
            }
    account.templates = updated
    settle_templates(account)


async def _content(
    session: AsyncSession, row: Notification, customer: Customer, now: datetime
) -> tuple[list[str], bytes | None] | str:
    """Las variables del mensaje y su imagen, o el motivo para cancelarlo."""
    tenant = await session.get(Tenant, row.tenant_id)
    assert tenant is not None  # noqa: S101  # FK
    today = now.astimezone(ZoneInfo(tenant.timezone)).date()
    words = customer.name.split()
    # "Sin nombre" es el marcador de quien no lo dio: «Hola qué tal», nunca «Hola Sin».
    first = "qué tal" if customer.name == NO_NAME or not words else words[0]
    business = _clean(tenant.name)

    if row.kind == NotificationKind.PREMIO:
        reward = await session.get(Reward, row.reward_id)
        if (
            reward is None
            or reward.voided_at is not None
            or reward.status != RewardStatus.DISPONIBLE
        ):
            return REWARD_GONE
        if is_expired(reward.expires_on, today=today):
            return REWARD_EXPIRED
        service = None
        if reward.reward_service_id is not None:
            found = await session.get(Service, reward.reward_service_id)
            service = found.name if found else None
        label = reward_label(
            reward.kind,
            value=reward.reward_value,
            service_name=service,
            text=reward.reward_text,
        )
        until = f"{reward.expires_on:%d/%m/%Y}" if reward.expires_on else "sin fecha límite"
        return [first, business, _clean(label), reward.code, until], None

    card = await session.get(LoyaltyCard, row.card_id)
    if (
        card is None
        or card.voided_at is not None
        or card.completed_at is not None
        or is_expired(card.expires_on, today=today)
    ):
        return CARD_CLOSED
    promo = await session.get(LoyaltyPromo, card.promo_id)
    version = await session.get(LoyaltyPromoVersion, card.version_id)
    assert promo is not None and version is not None  # noqa: S101  # FK
    if promo.voided_at is not None:
        return CARD_CLOSED
    deltas = await session.scalars(
        select(LoyaltyEntry.delta).where(
            LoyaltyEntry.tenant_id == row.tenant_id, LoyaltyEntry.card_id == card.id
        )
    )
    progress = sum(deltas.all())
    if progress <= 0:
        return CARD_CLOSED
    if promo.earn_type.value == "GASTO":
        amounts = [format_ars(progress), format_ars(version.threshold)]
    else:
        amounts = [str(progress), f"{version.threshold} visitas"]
    image = await card_picture(session, row.tenant_id, card.id)
    return [first, business, *amounts], image


async def _prepare(
    session: AsyncSession,
    row: Notification,
    client: meta.MetaClient,
    now: datetime,
    asked: set[uuid.UUID],
) -> _Message | None:
    """El mensaje listo, o `None` si la fila quedó resuelta (cancelada o pospuesta)."""
    account = await _account(session, row.tenant_id)
    if account is None:
        _cancel(row, DISCONNECTED)
        return None
    customer = await session.get(Customer, row.customer_id)
    if customer is None or customer.voided_at is not None or customer.phone_e164 is None:
        _cancel(row, NO_PHONE)
        return None
    if not await ConsentService(session, row.tenant_id, None).current(customer):
        _cancel(row, NO_PERMISSION)
        return None
    content = await _content(session, row, customer, now)
    if isinstance(content, str):
        _cancel(row, content)
        return None

    expired = account.token_expires_at is not None and as_aware(account.token_expires_at) <= now
    try:
        token = unseal(account.token_encrypted)
    except SecretBoxError:
        token = ""
    if expired or not token or account.problem == PROBLEM_RECONNECT:
        account.problem = PROBLEM_RECONNECT
        _wait(row, NO_CONNECTION, now)
        return None

    template = account.templates.get(row.kind.value, {})
    if template.get("status") != "APPROVED" and row.tenant_id not in asked:
        asked.add(row.tenant_id)  # una consulta por negocio y por vuelta
        try:
            await _refresh_templates(account, token, client)
        except meta.MetaAuthError:
            account.problem = PROBLEM_RECONNECT
            _wait(row, NO_CONNECTION, now)
            return None
        template = account.templates.get(row.kind.value, {})
    if template.get("status") != "APPROVED":
        _wait(row, NO_TEMPLATE, now)
        return None
    params, image = content
    return _Message(
        to=customer.phone_e164,
        template=TEMPLATES[row.kind].name,
        params=params,
        image=image,
        phone_number_id=account.phone_number_id,
        token=token,
    )


async def _deliver(client: meta.MetaClient, message: _Message) -> str:
    image_id = None
    if message.image is not None:
        image_id = await client.upload_media(message.phone_number_id, message.token, message.image)
    return await client.send_template(
        message.phone_number_id,
        message.token,
        to=message.to,
        name=message.template,
        params=message.params,
        language=LANGUAGE,
        image_id=image_id,
    )


async def _record_failure(
    session: AsyncSession, row: Notification, error: Exception, now: datetime
) -> None:
    account = await _account(session, row.tenant_id)
    code = str(error.code) if isinstance(error, meta.MetaError) and error.code else None
    if isinstance(error, meta.MetaRetryable):
        _retry(row, code or NO_ANSWER, now)
    elif isinstance(error, meta.MetaAuthError):
        if account is not None:
            account.problem = PROBLEM_RECONNECT
        _wait(row, NO_CONNECTION, now)
    elif isinstance(error, meta.MetaTemplateUnavailable):
        if account is not None:
            current = dict(account.templates.get(row.kind.value, {}))
            current["status"] = "PAUSED"
            account.templates = {**account.templates, row.kind.value: current}
        _wait(row, NO_TEMPLATE, now)
    elif isinstance(error, meta.MetaPaymentError):
        if account is not None:
            account.problem = PROBLEM_PAYMENT
        row.status, row.last_error = NotificationStatus.FALLIDO, code
    elif isinstance(error, meta.MetaRejected):
        row.status, row.last_error = NotificationStatus.FALLIDO, code
    else:
        # `MetaUncertain` o un error nuestro a mitad del envío: puede haber salido.
        row.status, row.last_error = NotificationStatus.INCIERTO, NO_ANSWER


async def _send_one(
    factory: SessionFactory,
    tenant_id: uuid.UUID,
    notification_id: uuid.UUID,
    client: meta.MetaClient,
    now: datetime,
    asked: set[uuid.UUID],
) -> None:
    try:
        async with _tx(factory, tenant_id) as session:
            row = await session.get(Notification, notification_id)
            assert row is not None  # noqa: S101  # recién tomada
            message = await _prepare(session, row, client, now, asked)
    except Exception as error:  # noqa: BLE001  # nada salió todavía: cuenta como intento
        logger.error("whatsapp.prepare_failed", error=type(error).__name__)
        async with _tx(factory, tenant_id) as session:
            row = await session.get(Notification, notification_id)
            assert row is not None  # noqa: S101
            _retry(row, INTERNAL, now)
        return
    if message is None:
        return

    failure: Exception | None = None
    message_id: str | None = None
    try:
        message_id = await _deliver(client, message)
    except Exception as error:  # noqa: BLE001
        failure = error
        logger.warning("whatsapp.send_failed", error=type(error).__name__)

    async with _tx(factory, tenant_id) as session:
        row = await session.get(Notification, notification_id)
        assert row is not None  # noqa: S101
        if failure is not None:
            await _record_failure(session, row, failure, now)
            return
        row.status, row.meta_message_id = NotificationStatus.ENVIADO, message_id
        row.last_error = None
        account = await _account(session, tenant_id)
        if account is not None and account.problem == PROBLEM_PAYMENT:
            account.problem = None


async def run_once(
    factory: SessionFactory,
    client: meta.MetaClient,
    *,
    now: datetime,
    stop: Callable[[], bool] = lambda: False,
) -> int:
    """Una vuelta. Devuelve cuántos avisos tomó; la falla de un negocio no frena a los demás.

    La hora **avanza** con la vuelta (si no, lo tomado al final de una larga nacería «colgado»),
    y con `stop` no se toma ninguno más: un apagado no deja envíos a medias en la cola.
    """
    started = monotonic()

    def clock() -> datetime:
        return now + timedelta(seconds=monotonic() - started)

    taken = 0
    asked: set[uuid.UUID] = set()  # a quién ya se le preguntó por sus plantillas
    for tenant_id in await _pending_tenants(factory, now):
        try:
            for _ in range(BATCH):
                if stop():
                    return taken
                moment = clock()
                async with _tx(factory, tenant_id) as session:
                    notification_id = await _claim(session, tenant_id, moment)
                if notification_id is None:
                    break
                taken += 1
                await _send_one(factory, tenant_id, notification_id, client, moment, asked)
        except Exception as error:  # noqa: BLE001
            logger.error("whatsapp.tenant_failed", error=type(error).__name__)
    return taken
