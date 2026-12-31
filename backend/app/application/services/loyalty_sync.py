"""El libro de sellos — FASE-7C-CONTRATO §1.2 y §1.3.

`sync_job` compara lo que un trabajo **debería** aportar a cada promo con lo que ya tiene
anotado y agrega la diferencia. Es idempotente y nunca reconstruye una tarjeta: los
movimientos son append-only y el avance es su suma.
"""

import uuid
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text

from app.application.services._base import ServiceBase, as_aware
from app.application.services.errors import NotFoundError
from app.application.services.notifications import enqueue
from app.domain.deposit import SERVICE_PAYMENT_KINDS, balance_due, total_agreed
from app.domain.enums import (
    EarnType,
    JobStatus,
    LoyaltyEntrySource,
    NotificationKind,
    PaymentKind,
    RewardKind,
    RewardOrigin,
    RewardStatus,
)
from app.domain.loyalty import (
    MAX_CARDS_PER_MOVEMENT,
    CardState,
    Item,
    is_expired,
    new_reward_code,
    plan_rebalance,
    qualifying_paid,
    split_progress,
)
from app.domain.void import VoidReason
from app.persistence.models import (
    Job,
    JobItem,
    LoyaltyCard,
    LoyaltyEntry,
    LoyaltyPromo,
    LoyaltyPromoPeriod,
    LoyaltyPromoVersion,
    Payment,
    Reward,
    Tenant,
)
from app.utils.datetime_utils import utcnow

_PAID_STATUSES = (JobStatus.COBRADO, JobStatus.RETIRADO)


class LoyaltyLedger(ServiceBase):
    """Las operaciones sobre tarjetas y sellos. La comparten la sincronización y el panel."""

    # ── Lecturas ──────────────────────────────────────────────────────────────

    async def local_day(self, instant: object = None) -> date:
        """El día **del negocio** de un instante (por defecto, ahora)."""
        tenant = await self._session.get(Tenant, self._tenant_id)
        if tenant is None:  # pragma: no cover  # el del token
            raise NotFoundError("tenants", self._tenant_id)
        moment = utcnow() if instant is None else as_aware(instant)  # type: ignore[arg-type]
        return moment.astimezone(ZoneInfo(tenant.timezone)).date()

    async def _lock_customer(self, customer_id: uuid.UUID) -> None:
        """Dos trabajos del mismo cliente no abren dos tarjetas. SQLite: una sola conexión."""
        if self._session.get_bind().dialect.name == "postgresql":
            await self._session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"loyalty:{self._tenant_id}:{customer_id}"},
            )

    async def _lock_customers(self, *customer_ids: uuid.UUID | None) -> None:
        """Siempre en el mismo orden y **antes** de tomar filas de premios: si no, se traban."""
        for customer in sorted({c for c in customer_ids if c is not None}):
            await self._lock_customer(customer)

    async def _latest_version(self, promo_id: uuid.UUID) -> LoyaltyPromoVersion:
        row = await self._session.scalar(
            select(LoyaltyPromoVersion)
            .where(
                LoyaltyPromoVersion.tenant_id == self._tenant_id,
                LoyaltyPromoVersion.promo_id == promo_id,
            )
            .order_by(LoyaltyPromoVersion.number.desc())
            .limit(1)
        )
        if row is None:  # pragma: no cover  # toda promo nace con su versión
            raise NotFoundError("loyalty_promo_versions", promo_id)
        return row

    async def _version(self, version_id: uuid.UUID) -> LoyaltyPromoVersion:
        row = await self._session.get(LoyaltyPromoVersion, version_id)
        if row is None or row.tenant_id != self._tenant_id:  # pragma: no cover  # FK compuesta
            raise NotFoundError("loyalty_promo_versions", version_id)
        return row

    async def _cards(self, customer_id: uuid.UUID, promo_id: uuid.UUID) -> list[LoyaltyCard]:
        """Las tarjetas vivas, de la más vieja a la más nueva."""
        rows = await self._session.scalars(
            select(LoyaltyCard)
            .where(
                LoyaltyCard.tenant_id == self._tenant_id,
                LoyaltyCard.customer_id == customer_id,
                LoyaltyCard.promo_id == promo_id,
                LoyaltyCard.voided_at.is_(None),
            )
            .order_by(LoyaltyCard.opened_on, LoyaltyCard.created_at, LoyaltyCard.id)
        )
        return list(rows.all())

    async def _progress(self, card_id: uuid.UUID) -> int:
        total = await self._session.scalar(
            select(func.coalesce(func.sum(LoyaltyEntry.delta), 0)).where(
                LoyaltyEntry.tenant_id == self._tenant_id, LoyaltyEntry.card_id == card_id
            )
        )
        return int(total or 0)

    async def _card_reward(self, card_id: uuid.UUID) -> Reward | None:
        """El premio que consume la tarjeta: disponible, canjeado, o anulado **por el dueño**
        (lleva motivo; el que anula el sistema al reabrir una tarjeta, no)."""
        row: Reward | None = await self._session.scalar(
            select(Reward)
            .where(
                Reward.tenant_id == self._tenant_id,
                Reward.card_id == card_id,
                Reward.voided_at.is_(None),
                (Reward.status != RewardStatus.ANULADO) | Reward.reason.is_not(None),
            )
            .limit(1)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return row

    async def _new_code(self) -> str:
        while True:
            code = new_reward_code()
            taken = await self._session.scalar(
                select(Reward.id).where(Reward.tenant_id == self._tenant_id, Reward.code == code)
            )
            if taken is None:
                return code

    # ── Escritura ─────────────────────────────────────────────────────────────

    async def _entry(
        self,
        card: LoyaltyCard,
        delta: int,
        source: LoyaltyEntrySource,
        *,
        job_id: uuid.UUID | None = None,
        reason: str | None = None,
    ) -> None:
        self._session.add(
            LoyaltyEntry(
                tenant_id=self._tenant_id,
                card_id=card.id,
                job_id=job_id,
                delta=delta,
                source=source,
                reason=reason,
                actor_user_id=self._actor_user_id,
            )
        )
        await self._session.flush()

    async def _add(
        self,
        customer_id: uuid.UUID,
        promo: LoyaltyPromo,
        amount: int,
        *,
        day: date,
        source: LoyaltyEntrySource,
        job_id: uuid.UUID | None = None,
        reason: str | None = None,
        version: LoyaltyPromoVersion | None = None,
    ) -> None:
        """Suma `amount` en la tarjeta abierta y, si sobra, en las siguientes (§1.3).

        `version`: la regla con la que se midió el trabajo (`None` en un ajuste a mano)."""
        amount = await self._refill(
            customer_id,
            promo.id,
            amount,
            version=version,
            source=source,
            job_id=job_id,
            reason=reason,
        )
        if amount <= 0:
            return
        latest = await self._latest_version(promo.id)
        current: LoyaltyCard | None = None
        room = 0
        for card in reversed(await self._cards(customer_id, promo.id)):
            if card.completed_at is None and not is_expired(card.expires_on, today=day):
                current = card
                threshold = (await self._version(card.version_id)).threshold
                room = max(threshold - await self._progress(card.id), 0)
                break
        chunks = split_progress(amount=amount, room=room, threshold=latest.threshold)
        # El tope es de tarjetas, no de importe: un umbral que baja no abre cientos. Las que el
        # trabajo ya tiene cuentan, así que sincronizar de nuevo no agrega otras.
        used = await self._job_cards(job_id)
        for index, chunk in enumerate(chunks):
            opened = False
            if index == 0 and room > 0 and current is not None:
                card = current
                if card.id not in used and len(used) >= MAX_CARDS_PER_MOVEMENT:
                    break
            elif len(used) >= MAX_CARDS_PER_MOVEMENT:
                break
            else:
                card = LoyaltyCard(
                    tenant_id=self._tenant_id,
                    promo_id=promo.id,
                    version_id=latest.id,
                    customer_id=customer_id,
                    opened_on=day,
                    expires_on=(
                        day + timedelta(days=latest.card_days) if latest.card_days else None
                    ),
                )
                self._session.add(card)
                await self._session.flush()
                opened = True
            used.add(card.id)
            await self._entry(card, chunk, source, job_id=job_id, reason=reason)
            await self._complete_if_full(card)
            # Solo la que queda abierta: a lo sumo una por movimiento. La que nace completa
            # avisa el premio.
            if opened and card.completed_at is None:
                await enqueue(
                    self._session,
                    self._tenant_id,
                    NotificationKind.TARJETA,
                    customer_id=customer_id,
                    card_id=card.id,
                )

    async def _job_cards(self, job_id: uuid.UUID | None) -> set[uuid.UUID]:
        """Las tarjetas donde el trabajo tiene sellos netos."""
        if job_id is None:
            return set()
        rows = await self._session.scalars(
            select(LoyaltyEntry.card_id)
            .where(LoyaltyEntry.tenant_id == self._tenant_id, LoyaltyEntry.job_id == job_id)
            .group_by(LoyaltyEntry.card_id)
            .having(func.sum(LoyaltyEntry.delta) > 0)
        )
        return set(rows.all())

    async def _refill(
        self,
        customer_id: uuid.UUID,
        promo_id: uuid.UUID,
        amount: int,
        *,
        version: LoyaltyPromoVersion | None,
        source: LoyaltyEntrySource,
        job_id: uuid.UUID | None,
        reason: str | None,
    ) -> int:
        """Una tarjeta con el premio usado que quedó `revisar` recupera sus sellos antes de que
        se abra otra: corregir un cobro no puede fabricar un premio. Devuelve lo que sobra."""
        for card in await self._cards(customer_id, promo_id):
            if amount <= 0 or not card.needs_review:
                continue
            rule = await self._version(card.version_id)
            # Con otro alcance, el evento siguiente mediría el trabajo distinto y lo borraría.
            if version is not None and set(rule.service_ids) != set(version.service_ids):
                continue
            threshold = rule.threshold
            take = min(amount, max(threshold - await self._progress(card.id), 0))
            if take:
                await self._entry(card, take, source, job_id=job_id, reason=reason)
                amount -= take
            card.needs_review = await self._progress(card.id) < threshold
        await self._session.flush()
        return amount

    async def _complete_if_full(self, card: LoyaltyCard) -> None:
        version = await self._version(card.version_id)
        if card.completed_at is not None or await self._progress(card.id) < version.threshold:
            return
        card.completed_at = utcnow()
        today = await self.local_day()
        expires_on = today + timedelta(days=version.reward_days) if version.reward_days else None
        # El que anuló el sistema vuelve con su código: el cliente ya lo puede tener (corregir un
        # cobro no lo cambia). Si el trabajo era el único de la tarjeta, ella quedó descartada.
        previous: Reward | None = await self._session.scalar(
            select(Reward)
            .join(LoyaltyCard, LoyaltyCard.id == Reward.card_id)
            .where(
                Reward.tenant_id == self._tenant_id,
                Reward.customer_id == card.customer_id,
                Reward.promo_id == card.promo_id,
                Reward.voided_at.is_(None),
                Reward.status == RewardStatus.ANULADO,
                Reward.reason.is_(None),
                (Reward.card_id == card.id) | LoyaltyCard.voided_at.is_not(None),
            )
            .order_by((Reward.card_id == card.id).desc(), Reward.created_at, Reward.id)
            .limit(1)
        )
        if previous is not None:
            previous.card_id = card.id
            previous.kind = version.reward_kind
            previous.reward_value = version.reward_value
            previous.reward_service_id = version.reward_service_id
            previous.reward_text = version.reward_text
            previous.service_ids = list(version.service_ids)
            previous.status = RewardStatus.DISPONIBLE
            previous.expires_on = expires_on
            await self._session.flush()
            await self._notify_reward(card.customer_id, previous.id)
            return
        reward = Reward(
            tenant_id=self._tenant_id,
            code=await self._new_code(),
            customer_id=card.customer_id,
            origin=RewardOrigin.TARJETA,
            promo_id=card.promo_id,
            card_id=card.id,
            kind=version.reward_kind,
            reward_value=version.reward_value,
            reward_service_id=version.reward_service_id,
            reward_text=version.reward_text,
            service_ids=list(version.service_ids),
            expires_on=expires_on,
            status=RewardStatus.DISPONIBLE,
            actor_user_id=self._actor_user_id,
        )
        self._session.add(reward)
        await self._session.flush()
        await self._notify_reward(card.customer_id, reward.id)

    async def _notify_reward(self, customer_id: uuid.UUID, reward_id: uuid.UUID) -> None:
        await enqueue(
            self._session,
            self._tenant_id,
            NotificationKind.PREMIO,
            customer_id=customer_id,
            reward_id=reward_id,
        )

    async def _remove(
        self,
        customer_id: uuid.UUID,
        promo: LoyaltyPromo,
        amount: int,
        *,
        source: LoyaltyEntrySource,
        job_id: uuid.UUID | None = None,
        reason: str | None = None,
    ) -> None:
        """Descuenta `amount`: primero de las tarjetas donde lo había puesto ese trabajo."""
        cards = await self._cards(customer_id, promo.id)
        own = await self._job_cards(job_id)
        ordered = list(reversed(cards))
        ordered.sort(key=lambda c: c.id not in own)
        for card in ordered:
            take = min(amount, await self._progress(card.id))
            if take <= 0:
                continue
            await self._entry(card, -take, source, job_id=job_id, reason=reason)
            amount -= take
        await self._rebalance(customer_id, promo.id)

    async def release(self, reward: Reward) -> None:
        """Al quitar un canje, su tarjeta puede haber quedado incompleta: ahí el premio, que
        ya no está usado, se anula (§1.3)."""
        if reward.card_id is None or reward.customer_id is None or reward.promo_id is None:
            return
        await self._lock_customers(reward.customer_id)
        await self._rebalance(reward.customer_id, reward.promo_id)

    async def _rebalance(self, customer_id: uuid.UUID, promo_id: uuid.UUID) -> None:
        """§1.3 «Al descontar»."""
        cards = await self._cards(customer_id, promo_id)
        states = []
        rewards = []
        for card in cards:
            reward = await self._card_reward(card.id)
            rewards.append(reward)
            states.append(
                CardState(
                    progress=await self._progress(card.id),
                    threshold=(await self._version(card.version_id)).threshold,
                    completed=card.completed_at is not None,
                    locked=reward is not None and reward.status != RewardStatus.DISPONIBLE,
                )
            )
        plan = plan_rebalance(states)
        for move in plan.transfers:
            await self._entry(cards[move.source], -move.amount, LoyaltyEntrySource.TRASPASO)
            await self._entry(cards[move.target], move.amount, LoyaltyEntrySource.TRASPASO)
        for index in plan.reopened:
            cards[index].completed_at = None
            reward = rewards[index]
            if reward is not None:
                reward.status = RewardStatus.ANULADO
        for card, state in zip(cards, states, strict=True):
            progress = await self._progress(card.id)
            card.needs_review = state.locked and progress < state.threshold
            if progress == 0 and card.completed_at is None:
                card.voided_at = utcnow()
                card.void_reason = VoidReason.ERROR_DE_CARGA
        await self._session.flush()

    # ── Sincronización (§1.2) ─────────────────────────────────────────────────

    async def _job_entries(self, job_id: uuid.UUID) -> dict[tuple[uuid.UUID, uuid.UUID], int]:
        """Lo que el trabajo tiene anotado, por (promo, cliente)."""
        rows = await self._session.execute(
            select(LoyaltyCard.promo_id, LoyaltyCard.customer_id, func.sum(LoyaltyEntry.delta))
            .join(LoyaltyCard, LoyaltyCard.id == LoyaltyEntry.card_id)
            .where(LoyaltyEntry.tenant_id == self._tenant_id, LoyaltyEntry.job_id == job_id)
            .group_by(LoyaltyCard.promo_id, LoyaltyCard.customer_id)
        )
        return {(promo, customer): int(total or 0) for promo, customer, total in rows.all()}

    async def _in_period(self, promo_id: uuid.UUID, job: Job) -> bool:
        periods = await self._session.scalars(
            select(LoyaltyPromoPeriod).where(
                LoyaltyPromoPeriod.tenant_id == self._tenant_id,
                LoyaltyPromoPeriod.promo_id == promo_id,
                LoyaltyPromoPeriod.voided_at.is_(None),
            )
        )
        arrived = as_aware(job.arrived_at)
        return any(
            as_aware(p.activated_at) <= arrived
            and (p.deactivated_at is None or arrived < as_aware(p.deactivated_at))
            for p in periods.all()
        )

    async def _job_facts(self, job: Job) -> tuple[int, int, list[Item], uuid.UUID | None]:
        """(total acordado, saldo, servicios, servicio regalado por un premio)."""
        return (await self._jobs_facts([job]))[job.id]

    async def _jobs_facts(
        self, jobs: Sequence[Job]
    ) -> dict[uuid.UUID, tuple[int, int, list[Item], uuid.UUID | None]]:
        """`_job_facts` de muchos trabajos, sin consultar uno por uno."""
        paid: dict[uuid.UUID, list[tuple[PaymentKind, int, bool]]] = {}
        items: dict[uuid.UUID, list[Item]] = {}
        freed: dict[uuid.UUID, uuid.UUID | None] = {}
        ids = [job.id for job in jobs]
        # En tandas: Postgres admite un número limitado de parámetros por consulta.
        for start in range(0, len(ids), 5000):
            chunk = ids[start : start + 5000]
            payments = await self._session.scalars(
                select(Payment).where(
                    Payment.tenant_id == self._tenant_id,
                    Payment.job_id.in_(chunk),
                    Payment.voided_at.is_(None),
                    Payment.kind.in_(SERVICE_PAYMENT_KINDS),
                )
            )
            for p in payments.all():
                assert p.job_id is not None  # se filtró por `job_id`
                paid.setdefault(p.job_id, []).append((p.kind, p.amount_cents, False))
            rows = await self._session.scalars(
                select(JobItem).where(
                    JobItem.tenant_id == self._tenant_id,
                    JobItem.job_id.in_(chunk),
                    JobItem.voided_at.is_(None),
                )
            )
            for i in rows.all():
                items.setdefault(i.job_id, []).append(Item(i.service_id, i.price_cents))
            gifts = await self._session.execute(
                select(Reward.job_id, Reward.reward_service_id).where(
                    Reward.tenant_id == self._tenant_id,
                    Reward.job_id.in_(chunk),
                    Reward.voided_at.is_(None),
                    Reward.status == RewardStatus.CANJEADO,
                    Reward.kind == RewardKind.SERVICIO_GRATIS,
                )
            )
            for job_id, service in gifts.all():
                assert job_id is not None  # se filtró por `job_id`
                freed[job_id] = service

        facts = {}
        for job in jobs:
            total = total_agreed(
                job.base_price_cents,
                job.surcharge_cents,
                job.discount_cents,
                job.reward_discount_cents,
            )
            balance = balance_due(total, paid.get(job.id, []))
            facts[job.id] = (total, balance, items.get(job.id, []), freed.get(job.id))
        return facts

    async def sync(self, job: Job) -> None:
        current = await self._job_entries(job.id)
        if job.customer_id is None and not current:
            return
        promos = list(
            (
                await self._session.scalars(
                    select(LoyaltyPromo)
                    .where(
                        LoyaltyPromo.tenant_id == self._tenant_id,
                        LoyaltyPromo.voided_at.is_(None),
                    )
                    .order_by(LoyaltyPromo.id)
                )
            ).all()
        )
        if not promos:
            return
        customers = {c for _, c in current}
        if job.customer_id is not None:
            customers.add(job.customer_id)
        await self._lock_customers(*customers)
        current = await self._job_entries(job.id)  # releído con el candado tomado

        total, balance, items, freed = await self._job_facts(job)
        qualifies = job.customer_id is not None and job.status in _PAID_STATUSES and balance <= 0
        day = await self.local_day(job.arrived_at)

        def counted(rule: LoyaltyPromoVersion) -> int:
            scope = frozenset(uuid.UUID(s) for s in rule.service_ids)
            return qualifying_paid(total, items, scope=scope, freed=freed)

        for promo in promos:
            desired = 0
            version: LoyaltyPromoVersion | None = None
            if qualifies and job.customer_id is not None and await self._in_period(promo.id, job):
                version = await self._version_for(
                    promo.id, job.customer_id, job.id, day, counts=counted
                )
                paid = counted(version)
                desired = paid if promo.earn_type == EarnType.GASTO else int(paid > 0)
            annotated = {c: n for (p, c), n in current.items() if p == promo.id}
            if job.customer_id is not None:
                annotated.setdefault(job.customer_id, 0)
            # Primero lo que sobra (incluido el cliente anterior), después lo que falta.
            for customer, amount in sorted(
                annotated.items(), key=lambda x: x[0] == job.customer_id
            ):
                target = desired if customer == job.customer_id else 0
                if amount > target:
                    await self._remove(
                        customer,
                        promo,
                        amount - target,
                        source=LoyaltyEntrySource.TRABAJO,
                        job_id=job.id,
                    )
                elif target > amount:
                    await self._add(
                        customer,
                        promo,
                        target - amount,
                        day=day,
                        source=LoyaltyEntrySource.TRABAJO,
                        job_id=job.id,
                        version=version,
                    )

    async def _version_for(
        self,
        promo_id: uuid.UUID,
        customer_id: uuid.UUID,
        job_id: uuid.UUID,
        day: date,
        *,
        counts: Callable[[LoyaltyPromoVersion], int] | None = None,
    ) -> LoyaltyPromoVersion:
        """La regla con la que se mide el trabajo: la de la tarjeta donde ya está; la de una
        `revisar` que le toca reponer; la de la tarjeta abierta; o la vigente."""
        version_id = await self._session.scalar(
            select(LoyaltyCard.version_id)
            .join(LoyaltyEntry, LoyaltyEntry.card_id == LoyaltyCard.id)
            .where(
                LoyaltyEntry.tenant_id == self._tenant_id,
                LoyaltyEntry.job_id == job_id,
                LoyaltyCard.promo_id == promo_id,
                LoyaltyCard.customer_id == customer_id,
            )
            .order_by(LoyaltyCard.opened_on, LoyaltyCard.created_at)
            .limit(1)
        )
        if version_id is None and counts is not None:
            for card in await self._cards(customer_id, promo_id):
                if card.needs_review and counts(await self._version(card.version_id)):
                    version_id = card.version_id
                    break
        if version_id is None:
            for card in reversed(await self._cards(customer_id, promo_id)):
                if card.completed_at is None and not is_expired(card.expires_on, today=day):
                    version_id = card.version_id
                    break
        if version_id is None:
            return await self._latest_version(promo_id)
        return await self._version(version_id)


async def lock_reward_customers(
    session: object, tenant_id: uuid.UUID, actor_user_id: uuid.UUID | None, *ids: uuid.UUID | None
) -> None:
    """Punto de entrada de `JobService` antes de tocar la fila de un premio."""
    ledger = LoyaltyLedger(session, tenant_id, actor_user_id)  # type: ignore[arg-type]
    await ledger._lock_customers(*ids)


async def release_reward_card(
    session: object, tenant_id: uuid.UUID, actor_user_id: uuid.UUID | None, reward: Reward
) -> None:
    """Punto de entrada de `JobService` al quitar o liberar un canje."""
    ledger = LoyaltyLedger(session, tenant_id, actor_user_id)  # type: ignore[arg-type]
    await ledger._enter()
    await ledger.release(reward)


async def sync_job(
    session: object, tenant_id: uuid.UUID, actor_user_id: uuid.UUID | None, job: Job
) -> None:
    """Punto de entrada de `JobService` (§1.2)."""
    ledger = LoyaltyLedger(session, tenant_id, actor_user_id)  # type: ignore[arg-type]
    await ledger._enter()
    await ledger.sync(job)
