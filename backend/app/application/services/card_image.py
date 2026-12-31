"""La tarjeta de fidelidad dibujada, para el aviso por WhatsApp (FASE-7C-CONTRATO §5).

PNG de 1125×600 con la paleta del negocio. La fuente va en el repo (`data/fonts`) porque la
que trae Pillow no dibuja ñ ni acentos.
"""

import io
import uuid
from datetime import date
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.services.errors import NotFoundError
from app.application.services.operation_service import NO_NAME
from app.domain.branding import DEFAULT_PALETTE, PALETTES, oklch_to_srgb
from app.domain.enums import EarnType
from app.domain.loyalty import reward_label as describe_reward
from app.domain.money import format_ars
from app.persistence.models.catalog import Service
from app.persistence.models.customer import Customer
from app.persistence.models.loyalty import (
    LoyaltyCard,
    LoyaltyEntry,
    LoyaltyPromo,
    LoyaltyPromoVersion,
)
from app.persistence.models.tenant import Tenant, TenantSettings

SIZE = (1125, 600)
_MARGIN = 64
_WIDTH = SIZE[0] - 2 * _MARGIN
_HEADER = 150
#: Hasta acá se dibuja un círculo por visita; más, una barra.
_MAX_DOTS = 20
_DOT_GAP = 16
_INK = (24, 30, 42)
_MUTED = (100, 110, 125)
_TRACK = (214, 219, 226)
_FONT = Path(__file__).resolve().parents[2] / "data" / "fonts" / "DejaVuSans.ttf"


@lru_cache
def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(_FONT), size)


def _line(draw: ImageDraw.ImageDraw, y: int, text: str, size: int, fill: tuple[int, ...]) -> None:
    """Una línea que nunca pasa del margen: lo que no entra termina en «…»."""
    text = " ".join(text.split())  # un salto de línea no se puede medir ni centrar
    font = _font(size)
    if draw.textlength(text, font=font) > _WIDTH:
        while text and draw.textlength(f"{text}…", font=font) > _WIDTH:
            text = text[:-1]
        text = f"{text.rstrip()}…"
    draw.text((_MARGIN, y), text, font=font, fill=fill)


def render_card(
    *,
    business: str,
    customer_first_name: str,
    progress: int,
    threshold: int,
    reward_label: str,
    expires_on: date | None,
    by_spend: bool = False,
    palette: str = DEFAULT_PALETTE,
) -> bytes:
    colors = PALETTES.get(palette, PALETTES[DEFAULT_PALETTE])
    primary = oklch_to_srgb(colors.primary)
    image = Image.new("RGB", SIZE, oklch_to_srgb(colors.background))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, SIZE[0], _HEADER), fill=primary)
    _line(draw, 48, business, 52, oklch_to_srgb(colors.on_primary))
    _line(
        draw,
        180,
        f"Tarjeta de {customer_first_name}" if customer_first_name else "Tu tarjeta",
        40,
        _INK,
    )

    done = min(max(progress, 0), threshold)
    if not by_spend and threshold <= _MAX_DOTS:
        count = f"{done} de {threshold} visitas"
        dot = min(88, (_WIDTH - _DOT_GAP * (threshold - 1)) // threshold)
        for i in range(threshold):
            x = _MARGIN + i * (dot + _DOT_GAP)
            box = (x, 260, x + dot, 260 + dot)
            if i < done:
                draw.ellipse(box, fill=primary)
            else:
                draw.ellipse(box, outline=primary, width=4)
    else:
        count = (
            f"{format_ars(done)} de {format_ars(threshold)}"
            if by_spend
            else f"{done} de {threshold} visitas"
        )
        draw.rounded_rectangle((_MARGIN, 280, _MARGIN + _WIDTH, 328), radius=24, fill=_TRACK)
        filled = _WIDTH * done // threshold
        if filled:
            end = _MARGIN + max(filled, 48)
            draw.rounded_rectangle((_MARGIN, 280, end, 328), radius=24, fill=primary)

    _line(draw, 374, count, 36, _INK)
    _line(draw, 448, f"Premio: {reward_label}", 40, primary)
    if expires_on is not None:
        _line(draw, 520, f"Vence el {expires_on:%d/%m/%Y}", 28, _MUTED)

    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue()


async def card_picture(session: AsyncSession, tenant_id: uuid.UUID, card_id: uuid.UUID) -> bytes:
    """La imagen de una tarjeta viva del negocio; ajena o anulada, `NotFoundError`."""
    row = (
        await session.execute(
            select(LoyaltyCard, LoyaltyPromo, LoyaltyPromoVersion, Customer.name, Tenant.name)
            .join(LoyaltyPromo, LoyaltyPromo.id == LoyaltyCard.promo_id)
            .join(LoyaltyPromoVersion, LoyaltyPromoVersion.id == LoyaltyCard.version_id)
            .join(Customer, Customer.id == LoyaltyCard.customer_id)
            .join(Tenant, Tenant.id == LoyaltyCard.tenant_id)
            .where(
                LoyaltyCard.tenant_id == tenant_id,
                LoyaltyCard.id == card_id,
                LoyaltyCard.voided_at.is_(None),
            )
        )
    ).one_or_none()
    if row is None:
        raise NotFoundError("loyalty_cards", card_id)
    card, promo, version, customer, business = row
    progress = await session.scalar(
        select(func.coalesce(func.sum(LoyaltyEntry.delta), 0)).where(
            LoyaltyEntry.tenant_id == tenant_id, LoyaltyEntry.card_id == card_id
        )
    )
    service = None
    if version.reward_service_id is not None:
        service = await session.scalar(
            select(Service.name).where(
                Service.tenant_id == tenant_id, Service.id == version.reward_service_id
            )
        )
    palette = await session.scalar(
        select(TenantSettings.palette).where(TenantSettings.tenant_id == tenant_id)
    )
    return render_card(
        business=business,
        customer_first_name="" if customer == NO_NAME else (customer.split() or [""])[0],
        progress=int(progress or 0),
        threshold=version.threshold,
        reward_label=describe_reward(
            version.reward_kind,
            value=version.reward_value,
            service_name=service,
            text=version.reward_text,
        ),
        expires_on=card.expires_on,
        by_spend=promo.earn_type == EarnType.GASTO,
        palette=palette or DEFAULT_PALETTE,
    )
