"""Reglas puras de la fidelidad — FASE-7C-CONTRATO §1.

Nada de esto toca la base: cuánto aporta un trabajo, cuánto descuenta un premio y cómo se
reparten los sellos entre tarjetas. Todo en centavos enteros.
"""

import secrets
import uuid
from collections.abc import Callable, Sequence
from datetime import date
from typing import NamedTuple

from app.domain.booking_code import CODE_ALPHABET
from app.domain.enums import RewardKind
from app.domain.exceptions import InvalidAmountError
from app.domain.money import apply_bps, format_ars

#: Tope de tarjetas que puede llenar un movimiento (un umbral o un ajuste mal escritos no
#: abren miles).
MAX_CARDS_PER_MOVEMENT = 20
REWARD_CODE_PREFIX = "P-"
REWARD_CODE_LENGTH = 6


class Item(NamedTuple):
    """Un servicio del trabajo, con su precio de lista."""

    service_id: uuid.UUID
    price_cents: int


class CardState(NamedTuple):
    progress: int
    threshold: int
    completed: bool
    #: El premio ya se usó o lo anuló el dueño: la tarjeta no se reabre ni pide prestado.
    locked: bool = False


class Transfer(NamedTuple):
    source: int
    target: int
    amount: int


class Rebalance(NamedTuple):
    transfers: list[Transfer]
    #: Índices de tarjetas completas que quedan abiertas otra vez.
    reopened: list[int]


def _in_scope(items: Sequence[Item], scope: frozenset[uuid.UUID]) -> int:
    """Precio de lista de los ítems que cuentan. Alcance vacío = todos."""
    return sum(i.price_cents for i in items if not scope or i.service_id in scope)


def qualifying_paid(
    total_cents: int,
    items: Sequence[Item],
    *,
    scope: frozenset[uuid.UUID],
    freed: uuid.UUID | None = None,
) -> int:
    """§1.1 punto 4: la parte del total que corresponde a los servicios que cuentan.

    El servicio regalado (`freed`) no participa: ni suma ni reparte.
    """
    paid_items = [i for i in items if i.service_id != freed]
    base = sum(i.price_cents for i in paid_items)
    if total_cents <= 0 or base <= 0:
        return 0
    return total_cents * _in_scope(paid_items, scope) // base


def reward_discount(
    kind: RewardKind,
    items: Sequence[Item],
    *,
    value: int | None,
    service_id: uuid.UUID | None,
    scope: frozenset[uuid.UUID],
    ceiling_cents: int,
) -> int:
    """§1.4: cuánto descuenta el premio. Sin recargo y nunca más que `ceiling_cents`.

    `value`: puntos básicos si es `PORCENTAJE`, centavos si es `MONTO`.
    """
    if kind == RewardKind.TEXTO:
        return 0
    if kind == RewardKind.SERVICIO_GRATIS:
        price = sum(i.price_cents for i in items if i.service_id == service_id)
        if price <= 0:
            raise InvalidAmountError("the free service is not in this job")
        return min(price, ceiling_cents)
    covered = _in_scope(items, scope)
    if covered <= 0 or value is None:
        raise InvalidAmountError("this reward does not apply to any service of the job")
    amount = apply_bps(covered, value) if kind == RewardKind.PORCENTAJE else min(value, covered)
    return min(amount, ceiling_cents)


def split_progress(*, amount: int, room: int, threshold: int) -> list[int]:
    """§1.3: cómo entra `amount` en la tarjeta abierta (`room`) y en las nuevas que hagan falta.

    El primer tramo es de la abierta si `room > 0`; el resto, de tarjetas nuevas.
    """
    chunks: list[int] = []
    if room > 0:
        chunks.append(min(amount, room))
        amount -= chunks[0]
    while amount > 0:
        chunks.append(min(amount, threshold))
        amount -= chunks[-1]
    return chunks


def plan_rebalance(cards: Sequence[CardState]) -> Rebalance:
    """§1.3 «Al descontar»: una tarjeta completa que quedó corta toma de las siguientes."""
    progress = [c.progress for c in cards]
    transfers: list[Transfer] = []
    reopened: list[int] = []
    for target, card in enumerate(cards):
        if not card.completed or card.locked:
            continue
        for source in range(target + 1, len(cards)):
            missing = card.threshold - progress[target]
            if missing <= 0:
                break
            if cards[source].locked or progress[source] <= 0:
                continue
            amount = min(missing, progress[source])
            progress[source] -= amount
            progress[target] += amount
            transfers.append(Transfer(source, target, amount))
        if progress[target] < card.threshold:
            reopened.append(target)
    return Rebalance(transfers, reopened)


def is_one_away(progress: int, threshold: int, *, by_spend: bool) -> bool:
    """§4: por visitas falta 1; por plata, 20 % o menos."""
    missing = threshold - progress
    if missing <= 0:
        return False
    return missing * 5 <= threshold if by_spend else missing == 1


def is_expired(expires_on: date | None, *, today: date) -> bool:
    """Vale hasta el día `expires_on` inclusive; `None` no vence."""
    return expires_on is not None and today > expires_on


def new_reward_code(choice: Callable[[str], str] = secrets.choice) -> str:
    return REWARD_CODE_PREFIX + "".join(choice(CODE_ALPHABET) for _ in range(REWARD_CODE_LENGTH))


def reward_label(
    kind: RewardKind,
    *,
    value: int | None = None,
    service_name: str | None = None,
    text: str | None = None,
) -> str:
    """Cómo se le nombra el premio al cliente. `value`: puntos básicos o centavos."""
    if kind == RewardKind.PORCENTAJE:
        percent = f"{(value or 0) / 100:.2f}".rstrip("0").rstrip(".")
        return f"{percent.replace('.', ',')} % de descuento"
    if kind == RewardKind.MONTO:
        return f"{format_ars(value or 0)} de descuento"
    if kind == RewardKind.SERVICIO_GRATIS:
        return f"{service_name} gratis" if service_name else "Un servicio gratis"
    return text or "Un premio"
