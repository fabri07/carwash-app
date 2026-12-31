"""Clientes y vehículos — FASE-7-CONTRATO §3.3. Todo importe es un entero en centavos (M9)."""

import datetime as dt
import uuid
from typing import Annotated

from pydantic import BeforeValidator, Field

from app.application.services.crm_service import (
    CustomerCard,
    HistoryLine,
    VehicleLookup,
)
from app.domain.enums import Channel, ConsentSource, JobStatus, PlateFormat
from app.persistence.models.customer import Customer, Vehicle
from app.persistence.models.whatsapp import CustomerConsent
from app.schemas.auth import _sin_nul
from app.schemas.bookings import CustomerBrief
from app.schemas.catalog import _Body
from app.schemas.common import CamelModel

Text = Annotated[str, BeforeValidator(_sin_nul)]
Name = Annotated[Text, Field(max_length=80)]
Phone = Annotated[Text, Field(max_length=40)]
Email = Annotated[Text, Field(max_length=120)]
Notes = Annotated[Text, Field(max_length=500)]
Plate = Annotated[Text, Field(max_length=20)]
FreeText = Annotated[Text, Field(max_length=40)]


class VehicleResponse(CamelModel):
    id: uuid.UUID
    #: La patente es PII fuerte: solo para el negocio, nunca en logs.
    plate: str | None
    plate_format: PlateFormat | None
    vehicle_size_id: uuid.UUID | None
    make_id: uuid.UUID | None
    model_id: uuid.UUID | None
    color_id: uuid.UUID | None
    brand_model: str | None
    color: str | None
    notes: str | None

    @classmethod
    def of(cls, v: Vehicle) -> "VehicleResponse":
        return cls(
            id=v.id,
            plate=v.plate,
            plate_format=v.plate_format,
            vehicle_size_id=v.vehicle_size_id,
            make_id=v.make_id,
            model_id=v.model_id,
            color_id=v.color_id,
            brand_model=v.brand_model,
            color=v.color,
            notes=v.notes,
        )


class CustomerVehicleResponse(VehicleResponse):
    is_primary: bool


class CustomerStatsResponse(CamelModel):
    #: Lavados cobrados (§5.4), derivados al leer.
    washes: int
    invoiced_cents: int
    last_visit_at: dt.datetime | None
    #: Σ de saldos > 0 de sus trabajos terminados.
    debt_cents: int


class CustomerResponse(CamelModel):
    id: uuid.UUID
    name: str
    phone_e164: str | None
    phone_raw: str | None
    email: str | None
    notes: str | None
    acquisition_channel: Channel | None
    vehicles: list[CustomerVehicleResponse]
    stats: CustomerStatsResponse

    @classmethod
    def of(cls, card: CustomerCard) -> "CustomerResponse":
        c: Customer = card.customer
        return cls(
            id=c.id,
            name=c.name,
            phone_e164=c.phone_e164,
            phone_raw=c.phone_raw,
            email=c.email,
            notes=c.notes,
            acquisition_channel=c.acquisition_channel,
            vehicles=[
                CustomerVehicleResponse(**VehicleResponse.of(v).model_dump(), is_primary=primary)
                for v, primary in card.vehicles
            ],
            stats=CustomerStatsResponse(
                washes=card.stats.washes,
                invoiced_cents=card.stats.invoiced_cents,
                last_visit_at=card.stats.last_visit_at,
                debt_cents=card.stats.debt_cents,
            ),
        )


class HistoryLineResponse(CamelModel):
    job_id: uuid.UUID
    status: JobStatus
    #: Cuándo terminó; sin terminar, cuándo llegó.
    date: dt.datetime
    services: list[str]
    vehicle_plate: str | None
    total_cents: int
    paid_cents: int
    balance_cents: int

    @classmethod
    def of(cls, line: HistoryLine) -> "HistoryLineResponse":
        j = line.row.job
        return cls(
            job_id=j.id,
            status=j.status,
            date=j.finished_at or j.arrived_at,
            services=line.services,
            vehicle_plate=line.plate,
            total_cents=(
                j.base_price_cents + j.surcharge_cents - j.discount_cents - j.reward_discount_cents
            ),
            paid_cents=line.row.paid_cents,
            balance_cents=line.row.balance_cents,
        )


class VehicleLookupResponse(CamelModel):
    vehicle: VehicleResponse
    customers: list[CustomerBrief]
    last_job: HistoryLineResponse | None

    @classmethod
    def of(cls, lookup: VehicleLookup) -> "VehicleLookupResponse":
        return cls(
            vehicle=VehicleResponse.of(lookup.vehicle),
            customers=[
                CustomerBrief(id=c.id, name=c.name, phone_e164=c.phone_e164)
                for c in lookup.customers
            ],
            last_job=HistoryLineResponse.of(lookup.last_job) if lookup.last_job else None,
        )


class CustomerCreateBody(_Body):
    name: Name
    phone: Phone | None = None
    email: Email | None = None
    notes: Notes | None = None
    channel: Channel | None = None


class CustomerPatchBody(_Body):
    """Solo cambian las claves presentes: `null` limpia teléfono, email o notas."""

    name: Name | None = None
    phone: Phone | None = None
    email: Email | None = None
    notes: Notes | None = None


class VehiclePatchBody(_Body):
    """Solo cambian las claves presentes: `null` limpia (en la patente, deja el auto anónimo)."""

    plate: Plate | None = None
    vehicle_size_id: uuid.UUID | None = None
    make_id: uuid.UUID | None = None
    model_id: uuid.UUID | None = None
    color_id: uuid.UUID | None = None
    brand_model: FreeText | None = None
    color: FreeText | None = None
    notes: Notes | None = None


class NewVehicleBody(_Body):
    """Alta de un auto nuevo en la ficha del cliente: la patente es obligatoria."""

    plate: Plate = Field(min_length=1)
    vehicle_size_id: uuid.UUID | None = None
    brand_model: FreeText | None = None
    color: FreeText | None = None
    is_primary: bool = False


class LinkVehicleBody(_Body):
    vehicle_id: uuid.UUID
    is_primary: bool = False


class ConsentBody(_Body):
    granted: bool


class ConsentResponse(CamelModel):
    """El permiso vigente para el número actual del cliente."""

    granted: bool
    source: ConsentSource | None
    recorded_at: dt.datetime | None

    @classmethod
    def of(cls, row: CustomerConsent | None) -> "ConsentResponse":
        if row is None:
            return cls(granted=False, source=None, recorded_at=None)
        return cls(granted=row.granted, source=row.source, recorded_at=row.created_at)
