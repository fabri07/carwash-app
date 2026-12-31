"""Permiso para avisar por WhatsApp (FASE-7C-CONTRATO §5).

Append-only: el último registro manda y vale solo para el número con el que se dio. La casilla
del turnero y de recepción nace destildada: sin tildar no registra nada, y no revierte una baja;
la ficha sí.
"""

import uuid

from sqlalchemy import ColumnElement, select

from app.application.services._base import ServiceBase
from app.domain.enums import ConsentSource
from app.domain.exceptions import GuardFailedError
from app.persistence.models.customer import Customer
from app.persistence.models.whatsapp import CustomerConsent
from app.persistence.repositories.customers import CustomerRepository


class ConsentService(ServiceBase):
    async def _last(
        self, customer_id: uuid.UUID, *where: ColumnElement[bool]
    ) -> CustomerConsent | None:
        found: CustomerConsent | None = await self._session.scalar(
            select(CustomerConsent)
            .where(
                CustomerConsent.tenant_id == self._tenant_id,
                CustomerConsent.customer_id == customer_id,
                *where,
            )
            .order_by(CustomerConsent.created_at.desc(), CustomerConsent.id.desc())
            .limit(1)
        )
        return found

    async def state(self, customer: Customer) -> CustomerConsent | None:
        """El último registro del cliente para su número actual."""
        await self._enter()
        if customer.phone_e164 is None:
            return None
        return await self._last(customer.id, CustomerConsent.phone_e164 == customer.phone_e164)

    async def current(self, customer: Customer) -> bool:
        last = await self.state(customer)
        return last is not None and last.granted

    async def _blocked(self, phone: str) -> bool:
        """El número dio de baja o se le sacó el permiso en una ficha, y ninguna ficha lo volvió
        a activar. Sigue al **número**, aunque cambie de ficha."""
        last = await self._session.scalar(
            select(CustomerConsent)
            .where(
                CustomerConsent.tenant_id == self._tenant_id,
                CustomerConsent.phone_e164 == phone,
                CustomerConsent.source.in_((ConsentSource.BAJA, ConsentSource.FICHA)),
            )
            .order_by(CustomerConsent.created_at.desc(), CustomerConsent.id.desc())
            .limit(1)
        )
        return last is not None and (last.source == ConsentSource.BAJA or not last.granted)

    async def _add(
        self, customer_id: uuid.UUID, phone: str, granted: bool, source: ConsentSource
    ) -> None:
        self._session.add(
            CustomerConsent(
                tenant_id=self._tenant_id,
                customer_id=customer_id,
                granted=granted,
                phone_e164=phone,
                source=source,
                actor_user_id=self._actor_user_id,
            )
        )
        await self._session.flush()

    async def opt_out(self, phone: str) -> None:
        """«BAJA» desde un número: para sus fichas de hoy y las que alguna vez lo tuvieron."""
        await self._enter()
        current = await self._session.scalars(
            select(Customer.id).where(
                Customer.tenant_id == self._tenant_id,
                Customer.phone_e164 == phone,
                Customer.voided_at.is_(None),
            )
        )
        past = await self._session.scalars(
            select(CustomerConsent.customer_id).where(
                CustomerConsent.tenant_id == self._tenant_id,
                CustomerConsent.phone_e164 == phone,
            )
        )
        for customer_id in {*current.all(), *past.all()}:
            last = await self._last(customer_id, CustomerConsent.phone_e164 == phone)
            if last is None or last.source != ConsentSource.BAJA:
                await self._add(customer_id, phone, False, ConsentSource.BAJA)

    async def record(self, customer: Customer, granted: bool, source: ConsentSource) -> None:
        await self._enter()
        from_checkbox = source in (ConsentSource.TURNERO, ConsentSource.RECEPCION)
        if from_checkbox and not granted:
            return
        if customer.phone_e164 is None:
            if source == ConsentSource.FICHA:
                raise GuardFailedError("the customer has no WhatsApp number")
            return
        phone = customer.phone_e164
        if from_checkbox and (await self.current(customer) or await self._blocked(phone)):
            return
        await self._add(customer.id, phone, granted, source)

    async def require_customer(self, customer_id: uuid.UUID) -> Customer:
        await self._enter()
        return await self._require(CustomerRepository(self._session), customer_id)

    async def record_from_counter(self, customer_id: uuid.UUID | None) -> None:
        """La casilla tildada al recibir: con el cliente que quedó en el trabajo."""
        if customer_id is None:
            return
        customer = await self.require_customer(customer_id)
        await self.record(customer, True, ConsentSource.RECEPCION)
