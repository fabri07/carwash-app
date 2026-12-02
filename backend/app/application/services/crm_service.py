"""Clientes y vehículos: búsqueda, ficha, historial y correcciones — FASE-7-CONTRATO §3.3 y §5.

- La **ficha** y las **estadísticas** (lavados cobrados, facturado, última visita, deuda) se
  derivan al leer (D7-6): nada se guarda ni se reconstruye (la trampa de `CLIENTES`).
- Una **escritura nunca resuelve "por teléfono" en silencio** (la trampa de las tres
  normalizaciones): el teléfono se normaliza con `domain/phone.py` y, si no es un móvil argentino
  válido, se rechaza (`INVALID_PHONE`); uno ya usado por otro cliente vivo es `PHONE_TAKEN`. No hay
  fusión ni baja (D7-6).
- Corregir una patente no cambia el `id` del vehículo (**[corregir]** R-C-008); una repetida es
  `PLATE_TAKEN`.
"""

import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from app.application.services._base import ServiceBase, alive_unique, as_aware
from app.application.services.customer_service import (
    MAX_BRAND_MODEL_LENGTH,
    VehicleService,
    _clean_name,
)
from app.application.services.errors import AlreadyExistsError, NotFoundError
from app.domain.enums import Channel, PlateFormat
from app.domain.exceptions import GuardFailedError, InvalidPlateError
from app.domain.phone import normalize_phone_ar
from app.domain.plate import classify_plate, normalize_plate
from app.domain.search import normalize
from app.persistence.db._savepoint import SavepointConflictError, guarded_savepoint
from app.persistence.models.customer import Customer, Vehicle
from app.persistence.repositories.base import BaseRepository
from app.persistence.repositories.catalog import VehicleSizeRepository
from app.persistence.repositories.crm import CrmRepository, HistoryRow, Stats
from app.persistence.repositories.customers import (
    CustomerRepository,
    CustomerVehicleRepository,
    VehicleRepository,
)
from app.persistence.repositories.inbox import InboxBookingRepository
from app.persistence.repositories.vehicle_catalog import (
    VehicleColorRepository,
    VehicleMakeRepository,
    VehicleModelRepository,
)
from app.utils.datetime_utils import utcnow

#: Tope de filas del CSV de clientes (§3.3).
CSV_MAX_ROWS = 10_000
_NOTES_MAX = 500


class PhoneTakenError(AlreadyExistsError):
    """Otro cliente vivo del negocio ya tiene ese teléfono (409 `PHONE_TAKEN`)."""


class PlateTakenError(AlreadyExistsError):
    """Otro vehículo vivo del negocio ya tiene esa patente (409 `PLATE_TAKEN`)."""


class InvalidPhoneInputError(GuardFailedError):
    """El teléfono no es un móvil argentino válido (422 `INVALID_PHONE`). No se adivina."""


@dataclass(frozen=True, slots=True)
class CustomerCard:
    customer: Customer
    vehicles: list[tuple[Vehicle, bool]]
    stats: Stats


@dataclass(frozen=True, slots=True)
class HistoryLine:
    row: HistoryRow
    services: list[str]
    plate: str | None


@dataclass(frozen=True, slots=True)
class VehicleLookup:
    vehicle: Vehicle
    customers: list[Customer]
    last_job: HistoryLine | None


@dataclass(frozen=True, slots=True)
class CustomerPage:
    cards: list[CustomerCard]
    total: int


def _phone_of(raw: str) -> tuple[str, str]:
    """`(e164, lo tipeado)` de un teléfono que se va a guardar; rechaza lo que no normaliza."""
    result = normalize_phone_ar(raw)
    if result.e164 is None:
        reason = result.reason.value if result.reason is not None else "unknown"
        raise InvalidPhoneInputError(f"phone is not a valid Argentine mobile number: {reason}")
    return result.e164, raw.strip()


class CrmService(ServiceBase):
    # ── Lectura ───────────────────────────────────────────────────────────────

    async def _cards(self, customers: list[Customer]) -> list[CustomerCard]:
        repo = CrmRepository(self._session)
        ids = [c.id for c in customers]
        vehicles = await repo.vehicles_of(self._tenant_id, ids)
        stats = await repo.stats(self._tenant_id, ids)
        return [
            CustomerCard(c, vehicles.get(c.id, []), stats.get(c.id, Stats())) for c in customers
        ]

    async def search(self, q: str | None, *, limit: int, offset: int) -> CustomerPage:
        """Búsqueda tolerante por nombre, teléfono o patente (§5.5); sin texto, todos por nombre."""
        await self._enter()
        repo = CrmRepository(self._session)
        text = (q or "").strip()
        if not text:
            customers, total = await repo.list_all(self._tenant_id, limit=limit, offset=offset)
        else:
            digits = "".join(ch for ch in text if ch.isdigit())
            try:
                plate = normalize_plate(text)
            except (
                InvalidPlateError
            ):  # más de 10 caracteres (un teléfono, un nombre): no es patente
                plate = None
            customers, total = await repo.search(
                self._tenant_id,
                name_words=normalize(text).split(),
                e164=normalize_phone_ar(text).e164 if digits else None,
                phone_digits=_without_local_15(digits) or None,
                plate=plate,
                limit=limit,
                offset=offset,
            )
        return CustomerPage(await self._cards(customers), total)

    async def get(self, customer_id: uuid.UUID) -> CustomerCard:
        await self._enter()
        customer = await self._require(CustomerRepository(self._session), customer_id)
        return (await self._cards([customer]))[0]

    async def _lines(self, rows: list[HistoryRow]) -> list[HistoryLine]:
        repo = CrmRepository(self._session)
        names = await repo.service_names(self._tenant_id, [r.job.id for r in rows])
        vehicles = await InboxBookingRepository(self._session).vehicles(
            {r.job.vehicle_id for r in rows}, self._tenant_id
        )
        return [
            HistoryLine(
                r,
                names.get(r.job.id, []),
                vehicles[r.job.vehicle_id].plate if r.job.vehicle_id in vehicles else None,
            )
            for r in rows
        ]

    async def history(
        self, customer_id: uuid.UUID, *, limit: int, offset: int
    ) -> tuple[list[HistoryLine], int]:
        await self._enter()
        await self._require(CustomerRepository(self._session), customer_id)
        rows, total = await CrmRepository(self._session).history(
            self._tenant_id, customer_id, limit=limit, offset=offset
        )
        return await self._lines(rows), total

    async def lookup_vehicle(self, plate_raw: str) -> VehicleLookup:
        """La búsqueda del operario: por patente, el auto, su cliente y su último trabajo. Una
        patente sin letras ni números (o el centinela `SIN000`) no identifica a nadie: 404."""
        await self._enter()
        try:
            normalized = normalize_plate(plate_raw)
        except InvalidPlateError:  # más de 10 caracteres: no es una patente, no hay a quién mostrar
            normalized = None
        vehicle = (
            await VehicleRepository(self._session).find_by_plate(normalized, self._tenant_id)
            if normalized is not None
            else None
        )
        if vehicle is None:
            raise NotFoundError("vehicles", plate_raw)
        crm = CrmRepository(self._session)
        last = await crm.last_job_of_vehicle(self._tenant_id, vehicle.id)
        return VehicleLookup(
            vehicle=vehicle,
            customers=await crm.customers_of_vehicle(self._tenant_id, vehicle.id),
            last_job=(await self._lines([last]))[0] if last is not None else None,
        )

    async def export(self) -> tuple[list[CustomerCard], bool]:
        """Todos los clientes con sus estadísticas, con tope (`truncated`)."""
        await self._enter()
        customers, total = await CrmRepository(self._session).list_all(
            self._tenant_id, limit=CSV_MAX_ROWS, offset=0
        )
        return await self._cards(customers), total > CSV_MAX_ROWS

    # ── Clientes: alta y edición ──────────────────────────────────────────────

    async def create(
        self,
        *,
        name: str,
        phone: str | None = None,
        email: str | None = None,
        notes: str | None = None,
        channel: Channel | None = None,
    ) -> CustomerCard:
        await self._enter()
        cleaned = _clean_name(name)
        e164 = raw = None
        if phone is not None and phone.strip():
            e164, raw = _phone_of(phone)
            if await CustomerRepository(self._session).find_by_phone(e164, self._tenant_id):
                raise PhoneTakenError("another customer already has that phone")
        customer = Customer(
            tenant_id=self._tenant_id,
            name=cleaned,
            phone_e164=e164,
            phone_raw=raw,
            email=(email or "").strip() or None,
            notes=_notes(notes),
            acquisition_channel=channel,
        )
        try:
            async with guarded_savepoint(self._session, alive_unique("customers", "phone_e164")):
                self._session.add(customer)
                await self._session.flush()
        except SavepointConflictError as exc:
            raise PhoneTakenError("another customer already has that phone") from exc
        return (await self._cards([customer]))[0]

    async def update(self, customer_id: uuid.UUID, changes: dict[str, Any]) -> CustomerCard:
        """`PATCH`: solo las claves presentes. `phone`/`email`/`notes` en `None` o vacíos limpian el
        dato; el nombre no se puede dejar vacío."""
        await self._enter()
        repo = CustomerRepository(self._session)
        customer = await self._lock(repo, customer_id)
        # Se valida todo antes de asignar y se asigna **dentro** del savepoint: `begin_nested()`
        # hace flush al entrar, y un UPDATE previo se emitiría fuera de la guarda (una carrera por
        # el mismo teléfono daría 500 en vez de `PhoneTakenError`).
        name = _clean_name(changes["name"] or "") if "name" in changes else None
        email = (changes["email"] or "").strip() or None if "email" in changes else None
        notes = _notes(changes["notes"]) if "notes" in changes else None
        phone = (
            await self._checked_phone(repo, customer, changes["phone"])
            if "phone" in changes
            else None
        )
        try:
            async with guarded_savepoint(self._session, alive_unique("customers", "phone_e164")):
                if "name" in changes:
                    customer.name = name  # type: ignore[assignment]
                if "email" in changes:
                    customer.email = email
                if "notes" in changes:
                    customer.notes = notes
                if phone is not None:
                    customer.phone_e164, customer.phone_raw = phone
                await self._session.flush()
        except SavepointConflictError as exc:
            raise PhoneTakenError("another customer already has that phone") from exc
        return (await self._cards([customer]))[0]

    async def _checked_phone(
        self, repo: CustomerRepository, customer: Customer, phone: str | None
    ) -> tuple[str | None, str | None]:
        """Teléfono nuevo como `(e164, crudo)`; `(None, None)` si se limpia; rechaza el repetido."""
        if phone is None or not phone.strip():
            return None, None
        e164, raw = _phone_of(phone)
        if e164 != customer.phone_e164:
            other = await repo.find_by_phone(e164, self._tenant_id)
            if other is not None and other.id != customer.id:
                raise PhoneTakenError("another customer already has that phone")
        return e164, raw

    # ── Vehículos: corrección y vínculos ──────────────────────────────────────

    async def update_vehicle(self, vehicle_id: uuid.UUID, changes: dict[str, Any]) -> Vehicle:
        """`PATCH`: corrige patente (el `id` no cambia), catálogo, texto libre y tamaño habitual.

        Se valida **todo antes de asignar nada**: una corrección rechazada no deja el vehículo a
        medio modificar en la sesión.
        """
        await self._enter()
        repo = VehicleRepository(self._session)
        vehicle = await self._lock(repo, vehicle_id)
        brand_model = (
            (changes["brand_model"] or "").strip() or None if "brand_model" in changes else None
        )
        if brand_model is not None and len(brand_model) > MAX_BRAND_MODEL_LENGTH:
            raise GuardFailedError(f"brand/model must have at most {MAX_BRAND_MODEL_LENGTH} chars")
        notes = _notes(changes["notes"]) if "notes" in changes else None
        plate = await self._checked_plate(repo, vehicle, changes) if "plate" in changes else None
        catalog = await self._checked_catalog(vehicle, changes)
        if changes.get("vehicle_size_id") is not None:
            await self._require(VehicleSizeRepository(self._session), changes["vehicle_size_id"])
        # A partir de acá no se rechaza nada: se asigna, dentro del savepoint (ver `update`).
        try:
            async with guarded_savepoint(
                self._session, alive_unique("vehicles", "plate_normalized")
            ):
                if plate is not None:
                    vehicle.plate, vehicle.plate_normalized, vehicle.plate_format = plate
                for field, value in catalog.items():
                    setattr(vehicle, field, value)
                if "brand_model" in changes:
                    vehicle.brand_model = brand_model
                if "color" in changes:
                    vehicle.color = (changes["color"] or "").strip() or None
                if "notes" in changes:
                    vehicle.notes = notes
                if "vehicle_size_id" in changes:  # `null` limpia el tamaño habitual
                    vehicle.vehicle_size_id = changes["vehicle_size_id"]
                await self._session.flush()
        except SavepointConflictError as exc:
            raise PlateTakenError("another vehicle already has that plate") from exc
        return vehicle

    async def _checked_plate(
        self, repo: VehicleRepository, vehicle: Vehicle, changes: dict[str, Any]
    ) -> tuple[str | None, str | None, PlateFormat | None]:
        """La patente corregida como `(plate, normalizada, formato)`; rechaza la repetida."""
        plate_raw = changes["plate"]
        normalized = normalize_plate(plate_raw)
        if normalized is not None and normalized != vehicle.plate_normalized:
            other = await repo.find_by_plate(normalized, self._tenant_id)
            if other is not None and other.id != vehicle.id:
                raise PlateTakenError("another vehicle already has that plate")
        if normalized is None:
            return None, None, None
        return (plate_raw or "").strip().upper(), normalized, classify_plate(normalized)

    async def _checked_catalog(self, vehicle: Vehicle, changes: dict[str, Any]) -> dict[str, Any]:
        """Marca, modelo y color del catálogo del negocio (los que existen y son de este negocio);
        que el modelo sea de la marca lo valida la aplicación: la FK compuesta no puede."""
        repos: dict[str, BaseRepository[Any]] = {
            "make_id": VehicleMakeRepository(self._session),
            "model_id": VehicleModelRepository(self._session),
            "color_id": VehicleColorRepository(self._session),
        }
        final = {f: getattr(vehicle, f) for f in repos}
        picked: dict[str, Any] = {}
        for field, repo in repos.items():
            if field in changes:
                if changes[field] is not None:
                    await self._require(repo, changes[field])
                picked[field] = final[field] = changes[field]
        if final["model_id"] is not None:
            model = await self._require(VehicleModelRepository(self._session), final["model_id"])
            if model.make_id != final["make_id"]:
                raise GuardFailedError("the model does not belong to the vehicle's make")
        return picked

    async def link_vehicle(
        self, customer_id: uuid.UUID, vehicle_id: uuid.UUID, *, is_primary: bool = False
    ) -> CustomerCard:
        await self._enter()
        # La fila del cliente es el lock: dos altas "principal" en carrera se serializan acá.
        await self._lock(CustomerRepository(self._session), customer_id)
        link = await VehicleService(
            self._session, self._tenant_id, self._actor_user_id
        ).link_customer(customer_id, vehicle_id, is_primary=is_primary)
        if is_primary:
            for other in await CrmRepository(self._session).active_links(
                self._tenant_id, customer_id
            ):
                other.is_primary = other.id == link.id
            await self._session.flush()
        return await self.get(customer_id)

    async def add_vehicle(
        self,
        customer_id: uuid.UUID,
        *,
        plate: str,
        vehicle_size_id: uuid.UUID | None = None,
        brand_model: str | None = None,
        color: str | None = None,
        is_primary: bool = False,
    ) -> CustomerCard:
        """Alta de un auto nuevo desde la ficha: lo crea y lo vincula al cliente.

        Una patente que ya existe **no se reutiliza en silencio** (sería quedarse con el auto de
        otro cliente): levanta `PlateTakenError`, y la pantalla manda a buscarlo y vincularlo.
        """
        await self._enter()
        await self._lock(CustomerRepository(self._session), customer_id)
        if normalize_plate(plate) is None:
            raise GuardFailedError("a plate is required to add a vehicle")
        resolution = await VehicleService(
            self._session, self._tenant_id, self._actor_user_id
        ).resolve_by_plate(
            plate,
            vehicle_size_id=vehicle_size_id,
            brand_model=(brand_model or "").strip() or None,
            color=(color or "").strip() or None,
        )
        if not resolution.created:
            raise PlateTakenError("another vehicle already has that plate")
        return await self.link_vehicle(customer_id, resolution.vehicle.id, is_primary=is_primary)

    async def unlink_vehicle(self, customer_id: uuid.UUID, vehicle_id: uuid.UUID) -> None:
        """Cierra la vigencia del vínculo: el auto no se borra ni deja de existir."""
        await self._enter()
        link = await CustomerVehicleRepository(self._session).find_active_link(
            customer_id, vehicle_id, self._tenant_id
        )
        if link is None:
            raise NotFoundError("customer_vehicles", vehicle_id)
        link.valid_to = max(utcnow(), as_aware(link.valid_from) + timedelta(microseconds=1))
        link.is_primary = False
        await self._session.flush()


def _without_local_15(digits: str) -> str:
    """`0351 15 123-4567` y `351 15 123-4567` (el `15` local con área de 2 a 4 cifras): se queda
    con el abonado, que es el final del E.164 (§5.5). Cualquier otra cosa pasa tal cual."""
    national = digits[1:] if digits.startswith("0") else digits
    if len(national) == 12:  # área + `15` + abonado = 12 cifras
        for area in (2, 3, 4):
            if national[area : area + 2] == "15":
                return national[area + 2 :]
    return digits


def _notes(value: str | None) -> str | None:
    cleaned = (value or "").strip() or None
    if cleaned is not None and len(cleaned) > _NOTES_MAX:
        raise GuardFailedError(f"notes must have at most {_NOTES_MAX} characters")
    return cleaned
