"""Sorteos — FASE-7C-CONTRATO §1.5.

Participa quien juntó las visitas pagas del período; una chance por cliente. Se sortea una sola
vez, con los días ya terminados, y se guardan los participantes y el ganador.
"""

import secrets
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.application.services.agenda_service import LocalRange, check_day
from app.application.services.errors import NotFoundError
from app.application.services.loyalty_reports import MAX_RANGE_DAYS
from app.application.services.loyalty_service import LoyaltyService
from app.application.services.notifications import enqueue
from app.domain.enums import (
    JobStatus,
    NotificationKind,
    RewardKind,
    RewardOrigin,
    RewardStatus,
)
from app.domain.exceptions import GuardFailedError
from app.domain.loyalty import qualifying_paid
from app.domain.void import VoidReason
from app.persistence.models import Customer, Job, Raffle, RaffleEntry, Reward, Tenant
from app.persistence.repositories.cash import CashRepository
from app.utils.datetime_utils import utcnow


@dataclass(frozen=True, slots=True)
class Participant:
    customer_id: uuid.UUID
    name: str
    visits: int


@dataclass(frozen=True, slots=True)
class RaffleLine:
    raffle: Raffle
    winner_name: str | None
    reward_code: str | None


class RaffleService(LoyaltyService):
    async def _raffle(
        self, raffle_id: uuid.UUID, *, lock: bool = False, deleted: bool = False
    ) -> Raffle:
        query = select(Raffle).where(Raffle.tenant_id == self._tenant_id, Raffle.id == raffle_id)
        if not deleted:
            query = query.where(Raffle.voided_at.is_(None))
        if lock:
            query = query.with_for_update().execution_options(populate_existing=True)
        raffle = await self._session.scalar(query)
        if raffle is None:
            raise NotFoundError("raffles", raffle_id)
        return raffle

    async def create(
        self,
        *,
        name: str,
        date_from: date,
        date_to: date,
        min_visits: int,
        kind: RewardKind,
        value: int | None = None,
        service_id: uuid.UUID | None = None,
        text: str | None = None,
        reward_days: int | None = None,
    ) -> Raffle:
        await self._enter()
        check_day(date_from)
        check_day(date_to)
        if date_to < date_from or (date_to - date_from).days >= MAX_RANGE_DAYS:
            raise GuardFailedError(f"the range needs 1 to {MAX_RANGE_DAYS} days")
        if min_visits <= 0:
            raise GuardFailedError("the minimum visits must be positive")
        if reward_days is not None and reward_days <= 0:
            raise GuardFailedError("expiry days must be positive")
        value, service_id, text = await self._check_value(kind, value, service_id, text)
        raffle = Raffle(
            tenant_id=self._tenant_id,
            name=self._name(name),
            date_from=date_from,
            date_to=date_to,
            min_visits=min_visits,
            reward_days=reward_days,
            reward_kind=kind,
            reward_value=value,
            reward_service_id=service_id,
            reward_text=text,
            actor_user_id=self._actor_user_id,
        )
        self._session.add(raffle)
        await self._session.flush()
        return raffle

    async def list_raffles(self) -> list[RaffleLine]:
        """Los más nuevos primero; los eliminados no salen."""
        await self._enter()
        rows = await self._session.execute(
            select(Raffle, Customer.name, Reward.code)
            .outerjoin(
                Customer,
                (Customer.tenant_id == Raffle.tenant_id)
                & (Customer.id == Raffle.winner_customer_id),
            )
            .outerjoin(
                Reward, (Reward.tenant_id == Raffle.tenant_id) & (Reward.id == Raffle.reward_id)
            )
            .where(Raffle.tenant_id == self._tenant_id, Raffle.voided_at.is_(None))
            .order_by(Raffle.date_to.desc(), Raffle.created_at.desc(), Raffle.id)
        )
        return [RaffleLine(raffle, winner, code) for raffle, winner, code in rows.all()]

    async def _eligible(self, raffle: Raffle) -> list[Participant]:
        """Visitas pagas: cobrado, con cliente y con plata (§1.1 puntos 1, 2 y 4).

        Quien está en mora, por un trabajo de este período o de antes, queda afuera (§1.5).
        """
        tenant = await self._session.get(Tenant, self._tenant_id)
        assert tenant is not None  # el del token
        start, end = LocalRange(raffle.date_from, end_day=raffle.date_to).instants(
            ZoneInfo(tenant.timezone)
        )
        rows = await self._session.execute(
            select(Job, Customer.name)
            .join(
                Customer,
                (Customer.tenant_id == Job.tenant_id) & (Customer.id == Job.customer_id),
            )
            .where(
                Job.tenant_id == self._tenant_id,
                Job.voided_at.is_(None),
                Job.status.in_((JobStatus.COBRADO, JobStatus.RETIRADO)),
                Job.arrived_at >= start,
                Job.arrived_at < end,
                Customer.voided_at.is_(None),
            )
        )
        visits: dict[uuid.UUID, int] = {}
        names: dict[uuid.UUID, str] = {}
        debtors = await CashRepository(self._session).debtor_ids(self._tenant_id)
        candidates = [(job, name) for job, name in rows.all() if job.customer_id not in debtors]
        facts = await self._jobs_facts([job for job, _ in candidates])
        for job, name in candidates:
            total, _, items, freed = facts[job.id]
            if qualifying_paid(total, items, scope=frozenset(), freed=freed) > 0:
                assert job.customer_id is not None  # lo garantiza el JOIN
                visits[job.customer_id] = visits.get(job.customer_id, 0) + 1
                names[job.customer_id] = name
        found = [
            Participant(customer, names[customer], count)
            for customer, count in visits.items()
            if count >= raffle.min_visits
        ]
        return sorted(found, key=lambda p: (-p.visits, p.name, str(p.customer_id)))

    async def participants(self, raffle_id: uuid.UUID) -> list[Participant]:
        """Antes de sortear, quiénes participarían hoy; después, la lista guardada."""
        await self._enter()
        raffle = await self._raffle(raffle_id)
        if raffle.drawn_at is None:
            return await self._eligible(raffle)
        rows = await self._session.execute(
            select(RaffleEntry.customer_id, Customer.name, RaffleEntry.visits)
            .join(
                Customer,
                (Customer.tenant_id == RaffleEntry.tenant_id)
                & (Customer.id == RaffleEntry.customer_id),
            )
            .where(RaffleEntry.tenant_id == self._tenant_id, RaffleEntry.raffle_id == raffle.id)
            .order_by(RaffleEntry.visits.desc(), Customer.name, RaffleEntry.customer_id)
        )
        return [Participant(customer, name, visits) for customer, name, visits in rows.all()]

    async def draw(self, raffle_id: uuid.UUID, *, now: datetime | None = None) -> Raffle:
        await self._enter()
        raffle = await self._raffle(raffle_id, lock=True)
        if raffle.drawn_at is not None:
            raise GuardFailedError("the raffle was already drawn")
        moment = now or utcnow()
        today = await self.local_day(moment)
        if today <= raffle.date_to:
            raise GuardFailedError("the raffle period has not finished")
        if raffle.reward_service_id is not None:
            try:
                await self._require_service(raffle.reward_service_id)
            except NotFoundError as exc:
                raise GuardFailedError("the service of the prize is no longer offered") from exc
        found = await self._eligible(raffle)
        if not found:
            raise GuardFailedError("there are no participants")
        winner = secrets.choice(found)
        self._session.add_all(
            RaffleEntry(
                tenant_id=self._tenant_id,
                raffle_id=raffle.id,
                customer_id=p.customer_id,
                visits=p.visits,
            )
            for p in found
        )
        expires = None
        if raffle.reward_days is not None:
            expires = today + timedelta(days=raffle.reward_days)
        reward = Reward(
            tenant_id=self._tenant_id,
            code=await self._new_code(),
            customer_id=winner.customer_id,
            transferable=False,
            origin=RewardOrigin.SORTEO,
            kind=raffle.reward_kind,
            reward_value=raffle.reward_value,
            reward_service_id=raffle.reward_service_id,
            reward_text=raffle.reward_text,
            service_ids=[],
            expires_on=expires,
            status=RewardStatus.DISPONIBLE,
            actor_user_id=self._actor_user_id,
        )
        self._session.add(reward)
        await self._session.flush()
        raffle.drawn_at = moment
        raffle.winner_customer_id = winner.customer_id
        raffle.reward_id = reward.id
        await self._session.flush()
        await enqueue(
            self._session,
            self._tenant_id,
            NotificationKind.PREMIO,
            customer_id=winner.customer_id,
            reward_id=reward.id,
        )
        return raffle

    async def delete(self, raffle_id: uuid.UUID) -> None:
        """Eliminar uno ya eliminado no es un error: es el reintento de una respuesta perdida."""
        await self._enter()
        raffle = await self._raffle(raffle_id, lock=True, deleted=True)
        if raffle.voided_at is not None:
            return
        if raffle.drawn_at is not None:
            raise GuardFailedError("the raffle was already drawn")
        raffle.voided_at = utcnow()
        raffle.void_reason = VoidReason.DESACTIVADO
        await self._session.flush()
