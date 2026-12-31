#!/usr/bin/env python3
"""Seed SINTÉTICO de staging — ADR-0012, punto 3.

Crea dos tenants de mentira, cada uno con un OWNER, un STAFF (Cajero, entra con usuario)
y el dominio del lavadero. El alta pasa por `provision_tenant` (FASE-4-CONTRATO Y3).
Todo es inventado: emails bajo el dominio reservado `.invalid`
(RFC 2606), clientes sin nombres de personas ("Cliente Demo n"), y teléfonos y patentes
**inconfundiblemente falsos**: `11 0000-00xx` (`+549110000xxxx`, una numeración que no se
asigna) y `ZZ0xxZZ` (serie Mercosur que no se emitirá en décadas). Pasan los CHECK de
formato (E.164 y patente normalizada) sin poder coincidir con una persona o un auto reales.

**Prohibido** alimentar staging con datos de producción, ni restaurando un
volcado ni copiando filas: nombres, teléfonos y patentes son PII bajo la
Ley 25.326, y la patente es el PII fuerte de este dominio. Si staging necesita
más datos, se agregan ACÁ, inventados. El seed es la fuente de staging; lo que
alguien cargue a mano se puede perder en cualquier reset.

Idempotente: si el tenant ya existe (se busca por nombre) no se duplica, pero la
contraseña de sus usuarios se re-aplica desde `SEED_STAGING_PASSWORD` (obligatoria).
Lo corre `scripts/migrate.sh` solo cuando `APP_ENV=staging`, después de
`alembic upgrade head`, con `DATABASE_URL` (rol `carwash_app`, RLS activo).
Se niega a correr con cualquier otro `APP_ENV`.

Cobertura del esquema: `app/tests/scripts/test_seed_staging.py` exige al menos
una fila en toda tabla con `tenant_id`. Cuando una fase agregue una tabla de
negocio, este archivo la tiene que poblar o ese test se pone rojo.

Dominio (Fase 3, adenda A9): el lavadero se siembra **a través de los servicios de
aplicación** (`app/application/services`), no con INSERTs sueltos, para que el seed
también ejercite las máquinas de estado: catálogo, puestos, franjas, medios de pago,
clientes, vehículos y su vínculo, turnos en varios estados, un bloqueo, jobs que
recorren la máquina (con eventos, inspección, cobros, anulación y retención), una
cotización aceptada y otra rechazada, cancelaciones con su seña resuelta y los
movimientos de caja. Teléfonos `11 0000-00xx` y patentes `ZZ0xxZZ` (ver arriba).
El dominio se siembra una vez por tenant, en la misma transacción: si el tenant ya
tiene catálogo, no se toca (re-correr no duplica).

Uso local (contra el Postgres de docker compose):
    SEED_STAGING_PASSWORD=... make seed-staging
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from datetime import UTC, datetime, time, timedelta  # noqa: E402

from sqlalchemy import func, select, text  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.application.services import (  # noqa: E402
    AgendaService,
    BookingService,
    CashService,
    ConsentService,
    CustomerService,
    DepositResolutionService,
    EmployeeService,
    ExpenseService,
    JobService,
    LoyaltyService,
    PaymentInput,
    PromoRule,
    QuoteService,
    StaffPaymentService,
    VehicleService,
    WithdrawalService,
)
from app.application.services.agenda_service import LocalRange  # noqa: E402
from app.application.services.onboarding_service import (  # noqa: E402
    OnboardingIncompleteError,
    OnboardingService,
)
from app.application.services.raffle_service import RaffleService  # noqa: E402
from app.application.services.service_catalog_service import (  # noqa: E402
    RuleInput,
    ServiceCatalogService,
)
from app.application.services.tenant_provisioning import provision_tenant  # noqa: E402
from app.application.services.vehicle_catalog_service import (  # noqa: E402
    VehicleCatalogService,
    copy_vehicle_base,
)
from app.domain.enums import (  # noqa: E402
    BookingSource,
    Channel,
    ConsentSource,
    DepositStatus,
    DirtLevel,
    EarnType,
    NotificationKind,
    NotificationStatus,
    PricingMode,
    RewardKind,
    StaffPaymentModality,
)
from app.domain.roles import Role  # noqa: E402
from app.domain.vehicle_catalog import VehicleBodyType  # noqa: E402
from app.persistence.models.agenda import (  # noqa: E402
    Booking,
    CustomerIncidentMark,
    ScheduleBlock,
    ScheduleOpening,
)
from app.persistence.models.catalog import (  # noqa: E402
    Resource,
    Service,
    ServiceScheduleRule,
    VehicleSize,
)
from app.persistence.models.customer import Customer  # noqa: E402
from app.persistence.models.idempotency_key import IdempotencyKey  # noqa: E402
from app.persistence.models.tenant import TenantSettings  # noqa: E402
from app.persistence.models.user import User  # noqa: E402
from app.persistence.models.vehicle_catalog import BodyTypeSize, VehicleMake  # noqa: E402
from app.persistence.models.whatsapp import Notification, WhatsappAccount  # noqa: E402
from app.utils.security import hash_password  # noqa: E402

#: Nombre de la variable con la contraseña de los usuarios sintéticos. NO hay
#: default: una contraseña versionada en el repo es una contraseña pública, y
#: staging es alcanzable desde internet. Se define en el panel de Railway.
PASSWORD_ENV = "SEED_STAGING_PASSWORD"

#: Lunes 5/10/2026 10:00 en Córdoba (13:00 UTC): la mañana de los turnos sintéticos.
BASE = datetime(2026, 10, 5, 13, tzinfo=UTC)
#: "Ahora" del server al reservar: el día anterior.
RESERVA = BASE - timedelta(days=1)

TENANTS: list[dict[str, object]] = [
    {
        "name": "Lavadero Demo Norte",
        "owner": "owner@norte.staging.invalid",
        "staff": "staff@norte.staging.invalid",
        "staff_username": "cajero.norte",
    },
    {
        "name": "Lavadero Demo Sur",
        "owner": "owner@sur.staging.invalid",
        "staff": "staff@sur.staging.invalid",
        "staff_username": "cajero.sur",
    },
]


def _p(msg: str) -> None:
    print(f"[seed-staging] {msg}", flush=True)


def _async_url(raw: str) -> str:
    """El engine async exige `postgresql+asyncpg://`; Railway entrega `postgresql://`."""
    for prefix in ("postgresql+psycopg2://", "postgresql://", "postgres://"):
        if raw.startswith(prefix):
            return "postgresql+asyncpg://" + raw[len(prefix) :]
    return raw


async def _set_tenant(session: AsyncSession, tenant_id: uuid.UUID) -> None:
    # Con RLS forzado (ADR-0002) el WITH CHECK rechaza escrituras y el USING oculta
    # filas si el contexto no está puesto. `true` = LOCAL a la transacción.
    await session.execute(
        text("SELECT set_config('app.tenant_id', :tid, true)"), {"tid": str(tenant_id)}
    )


async def _seed_tenant(session: AsyncSession, spec: dict[str, object], pw_hash: str) -> None:
    emails = {str(spec["owner"]): Role.OWNER, str(spec["staff"]): Role.STAFF}
    owner_email = str(spec["owner"])
    # El seed corre como carwash_app, con RLS forzado en TODAS las tablas —
    # `tenants` incluida—, así que sin contexto no ve nada: buscar por nombre o por
    # email devolvería siempre 0 filas y duplicaría. Se usa lo mismo que el login:
    # la función SECURITY DEFINER `auth_lookup_user(email)`, que devuelve el
    # tenant_id del usuario sin abrir la tabla al rol de runtime.
    existing = await session.scalar(
        text("SELECT tenant_id FROM auth_lookup_user(:email)"), {"email": owner_email}
    )
    if existing is not None:
        # Idempotente, pero no congelado: la contraseña se re-aplica en CADA
        # corrida. Rotar SEED_STAGING_PASSWORD en Railway + redeploy = rotada.
        await _set_tenant(session, existing)
        users = (
            await session.scalars(
                select(User).where(User.tenant_id == existing, User.email.in_(list(emails)))
            )
        ).all()
        for user in users:
            user.password_hash = pw_hash
            # Staging sembrado antes de F4: el empleado todavía no tenía usuario.
            if user.role == Role.STAFF and user.username is None:
                user.username = str(spec["staff_username"])
        await session.flush()
        _p(f"{spec['name']}: ya existe; contraseña actualizada en {len(users)} usuarios")
        # Un staging sembrado antes de la Fase 3 tiene el tenant pero no el dominio.
        por_rol = {u.role: u.id for u in users}
        if (
            Role.OWNER in por_rol
            and Role.STAFF in por_rol
            and await _seed_domain(session, existing, por_rol[Role.OWNER], por_rol[Role.STAFF])
        ):
            _p(f"{spec['name']}: dominio sembrado")
        if Role.OWNER in por_rol and await _seed_vehicles(session, existing, por_rol[Role.OWNER]):
            _p(f"{spec['name']}: catálogo de vehículos completado")
        if Role.OWNER in por_rol:
            await _seed_onboarding(session, existing, por_rol[Role.OWNER], str(spec["name"]))
            if await _seed_agenda(session, existing, por_rol[Role.OWNER]):
                _p(f"{spec['name']}: agenda de la F5 completada")
        return

    # El mismo camino que el registro: tenant, OWNER y perfiles por defecto.
    provisioned = await provision_tenant(
        session, name=str(spec["name"]), owner_email=owner_email, owner_password_hash=pw_hash
    )
    tenant = provisioned.tenant
    # Sin `must_change_password`: es una cuenta de prueba compartida, con la clave del seed.
    staff = User(
        tenant_id=tenant.id,
        email=str(spec["staff"]),
        username=str(spec["staff_username"]),
        password_hash=pw_hash,
        role=Role.STAFF,
        permission_profile_id=provisioned.profiles["Cajero"].id,
    )
    session.add(staff)
    # Una clave de idempotencia de ejemplo: el test de cobertura del seed exige
    # al menos una fila en TODA tabla con tenant_id, y esta también lo es.
    session.add(IdempotencyKey(tenant_id=tenant.id, key=f"seed-{tenant.id}", action="seed"))
    await session.flush()
    await _seed_domain(session, tenant.id, provisioned.owner.id, staff.id)
    await _seed_vehicles(session, tenant.id, provisioned.owner.id)
    await _seed_onboarding(session, tenant.id, provisioned.owner.id, str(spec["name"]))
    await _seed_agenda(session, tenant.id, provisioned.owner.id)
    _p(f"{spec['name']}: creado (2 usuarios, 3 perfiles, dominio sembrado)")


async def _seed_onboarding(
    session: AsyncSession, tenant_id: uuid.UUID, owner_id: uuid.UUID, name: str
) -> None:
    """Deja el alta terminada (PR 4.6): el catálogo del seed cumple los requisitos de §6 (tamaños,
    servicios con precio para cada uno, puestos, franjas y un medio de cobro). Idempotente: con el
    alta ya terminada no cambia la fecha. Si algún día el seed dejara de cumplir, lo dice y sigue:
    el dueño de prueba pasaría por el wizard."""
    try:
        await OnboardingService(session, tenant_id, owner_id).complete()
    except OnboardingIncompleteError as exc:
        _p(f"{name}: alta sin terminar ({exc})")


#: Qué tamaño del seed sugiere cada carrocería (PR 4.4); el resto queda sin sugerencia.
_SEED_BODY_TYPES = {
    VehicleBodyType.SEDAN: "AUTO",
    VehicleBodyType.HATCHBACK: "AUTO",
    VehicleBodyType.RURAL: "AUTO",
    VehicleBodyType.SUV: "SUV",
    VehicleBodyType.PICKUP: "SUV",
}


async def _seed_vehicles(session: AsyncSession, tenant_id: uuid.UUID, owner_id: uuid.UUID) -> bool:
    """Catálogo de vehículos (PR 4.4): copia la base si el negocio no tiene marcas (staging
    sembrado antes de la `0008`) y carga el mapa carrocería → tamaño si está vacío.

    `False` si no hizo nada.
    """
    hizo = False
    marcas = await session.scalar(
        select(func.count()).select_from(VehicleMake).where(VehicleMake.tenant_id == tenant_id)
    )
    if not marcas:
        await copy_vehicle_base(session, tenant_id)
        hizo = True
    mapa = await session.scalar(
        select(func.count())
        .select_from(BodyTypeSize)
        .where(BodyTypeSize.tenant_id == tenant_id, BodyTypeSize.voided_at.is_(None))
    )
    if not mapa:
        tamanos = {
            size.code: size.id
            for size in await session.scalars(
                select(VehicleSize).where(
                    VehicleSize.tenant_id == tenant_id, VehicleSize.voided_at.is_(None)
                )
            )
        }
        pares = [(bt, tamanos[code]) for bt, code in _SEED_BODY_TYPES.items() if code in tamanos]
        if pares:
            await VehicleCatalogService(session, tenant_id, owner_id).replace_body_type_sizes(pares)
            hizo = True
    return hizo


#: Instrucciones de seña de prueba (F5, D5-1): inventadas, sin alias ni CBU reales.
_SEED_DEPOSIT_INSTRUCTIONS = (
    "Cuenta de prueba de staging: no transferir. Alias: demo.staging.invalid"
)
_SEED_BLOCK_REASON = "Mantenimiento programado (demo)"
_SEED_OPENING_REASON = "Domingo especial (demo)"


async def _seed_agenda(session: AsyncSession, tenant_id: uuid.UUID, owner_id: uuid.UUID) -> bool:
    """Agenda de la F5 (FASE-5-CONTRATO §3): una regla horaria (vie–sáb) en el lavado premium,
    instrucciones de seña, un bloqueo y una apertura **a futuro** y una marca de incidencia.

    Idempotente por pieza: cada una se agrega solo si falta (el bloqueo y la apertura, si no hay
    uno vigente del seed: los anteriores van quedando en el pasado). `False` si no hizo nada.
    """
    hizo = False
    ajustes = await session.scalar(
        select(TenantSettings).where(TenantSettings.tenant_id == tenant_id)
    )
    if ajustes is not None and ajustes.deposit_instructions is None:
        ajustes.deposit_instructions = _SEED_DEPOSIT_INSTRUCTIONS
        hizo = True
    premium = await session.scalar(
        select(Service).where(
            Service.tenant_id == tenant_id,
            Service.name == "Lavado premium",
            Service.voided_at.is_(None),
        )
    )
    reglas = await session.scalar(
        select(func.count())
        .select_from(ServiceScheduleRule)
        .where(ServiceScheduleRule.tenant_id == tenant_id, ServiceScheduleRule.voided_at.is_(None))
    )
    if premium is not None and not reglas:
        await ServiceCatalogService(session, tenant_id, owner_id).update_service(
            premium.id,
            schedule_rules=[RuleInput(5, time(9), time(16)), RuleInput(6, time(9), time(16))],
        )
        hizo = True

    ahora = datetime.now(UTC)
    agenda = AgendaService(session, tenant_id, owner_id)
    hoy = ahora.date()
    bloqueo = await session.scalar(
        select(func.count())
        .select_from(ScheduleBlock)
        .where(
            ScheduleBlock.tenant_id == tenant_id,
            ScheduleBlock.reason == _SEED_BLOCK_REASON,
            ScheduleBlock.ends_at > ahora,
            ScheduleBlock.voided_at.is_(None),
        )
    )
    puesto_2 = await session.scalar(
        select(Resource).where(
            Resource.tenant_id == tenant_id,
            Resource.name == "Puesto 2",
            Resource.voided_at.is_(None),
        )
    )
    if not bloqueo:
        await agenda.create_block(
            LocalRange(hoy + timedelta(days=7)),
            resource_id=puesto_2.id if puesto_2 is not None else None,
            reason=_SEED_BLOCK_REASON,
        )
        hizo = True
    apertura = await session.scalar(
        select(func.count())
        .select_from(ScheduleOpening)
        .where(
            ScheduleOpening.tenant_id == tenant_id,
            ScheduleOpening.reason == _SEED_OPENING_REASON,
            ScheduleOpening.ends_at > ahora,
            ScheduleOpening.voided_at.is_(None),
        )
    )
    if not apertura:
        domingo = hoy + timedelta(days=(6 - hoy.weekday()) % 7 or 7)
        await agenda.create_opening(
            LocalRange(domingo, start_time=time(10), end_time=time(14)),
            reason=_SEED_OPENING_REASON,
        )
        hizo = True
    marcas = await session.scalar(
        select(func.count())
        .select_from(CustomerIncidentMark)
        .where(CustomerIncidentMark.tenant_id == tenant_id)
    )
    cliente = await session.scalar(
        select(Customer).where(Customer.tenant_id == tenant_id, Customer.name == "Cliente Demo 5")
    )
    if not marcas and cliente is not None:
        session.add(
            CustomerIncidentMark(
                tenant_id=tenant_id,
                customer_id=cliente.id,
                reason="No avisó que no venía (demo)",
                created_by_user_id=owner_id,
            )
        )
        await session.flush()
        hizo = True
    return hizo


def _en(minutos: int) -> datetime:
    return BASE + timedelta(minutes=minutos)


async def _seed_domain(
    session: AsyncSession, tenant_id: uuid.UUID, owner_id: uuid.UUID, staff_id: uuid.UUID
) -> bool:
    """Siembra el dominio del lavadero con los servicios. `False` si ya estaba sembrado."""
    ya = await session.scalar(
        select(func.count()).select_from(VehicleSize).where(VehicleSize.tenant_id == tenant_id)
    )
    if ya:
        return False

    catalogo = ServiceCatalogService(session, tenant_id, owner_id)
    auto = await catalogo.create_vehicle_size("AUTO", "Auto")
    suv = await catalogo.create_vehicle_size("SUV", "SUV", sort_order=1)
    lavado = await catalogo.create_service("Lavado completo", PricingMode.PRECIO_FIJO)
    premium = await catalogo.create_service("Lavado premium", PricingMode.PRECIO_FIJO)
    motor = await catalogo.create_service("Lavado de motor", PricingMode.PRECIO_FIJO)
    tapizado = await catalogo.create_service(
        "Limpieza de tapizados", PricingMode.A_COTIZAR, notes="Se cotiza al ver el auto"
    )
    # F4.3: las categorías del negocio (las del glosario: una por sección).
    cat_lavado = await catalogo.create_category("Lavado", sort_order=1)
    cat_interior = await catalogo.create_category("Interior", sort_order=2)
    for servicio, categoria in (
        (lavado, cat_lavado),
        (premium, cat_lavado),
        (motor, cat_lavado),
        (tapizado, cat_interior),
    ):
        servicio.category_id = categoria.id
    await session.flush()
    for size, extra in ((auto, 0), (suv, 500_000)):
        await catalogo.set_price(lavado.id, size.id, price_cents=2_000_000 + extra, duration_min=60)
        await catalogo.set_price(motor.id, size.id, price_cents=800_000 + extra, duration_min=30)
        await catalogo.set_price(
            premium.id, size.id, price_cents=3_000_000 + extra, duration_min=90
        )
        # D4-6: el servicio a cotizar también lleva precio base ("desde $X").
        await catalogo.set_price(
            tapizado.id, size.id, price_cents=1_500_000 + extra, duration_min=120
        )
    puesto_1 = await catalogo.create_resource("Puesto 1")
    puesto_2 = await catalogo.create_resource("Puesto 2", sort_order=1)
    for weekday in range(1, 7):
        await catalogo.add_business_hours(weekday, time(9), time(13))
        await catalogo.add_business_hours(weekday, time(15), time(19))
    efectivo = await catalogo.create_payment_method(
        "EFECTIVO", "Efectivo", settlement_account="Caja"
    )
    transferencia = await catalogo.create_payment_method(
        "TRANSFERENCIA", "Transferencia", settlement_account="Banco", for_expense=True
    )
    credito = await catalogo.create_payment_method(
        "CREDITO", "Crédito", commission_bps=500, settlement_account="Mercado Pago Point"
    )

    clientes = CustomerService(session, tenant_id, owner_id)
    vehiculos = VehicleService(session, tenant_id, owner_id)
    gente = []
    for n in range(1, 6):
        cliente = await clientes.resolve_by_phone(
            f"11 0000-00{n:02d}", name=f"Cliente Demo {n}", channel=Channel.WHATSAPP
        )
        auto_n = await vehiculos.resolve_by_plate(
            f"ZZ0{n:02d}ZZ", vehicle_size_id=auto.id, brand_model="Sedán demo", color="Gris"
        )
        await vehiculos.link_customer(cliente.customer.id, auto_n.vehicle.id, is_primary=True)
        gente.append((cliente.customer.id, auto_n.vehicle.id))
    walk_in_auto = await vehiculos.resolve_by_plate("ZZ000ZZ", vehicle_size_id=suv.id)

    turnos = BookingService(session, tenant_id, staff_id)
    jobs = JobService(session, tenant_id, staff_id)
    await turnos.add_block(
        starts_at=_en(24 * 60),
        ends_at=_en(25 * 60),
        resource_id=puesto_2.id,
        reason="Mantenimiento",
    )

    codigos = iter(range(1, 100))

    ajustes = await session.scalar(
        select(TenantSettings).where(TenantSettings.tenant_id == tenant_id)
    )
    assert ajustes is not None  # la crea `provision_tenant` (FASE-4-CONTRATO Y3)

    async def turno(
        n: int,
        minutos: int,
        servicio: uuid.UUID,
        puesto: uuid.UUID,
        *,
        con_sena: bool = False,
        hold_min: int | None = None,
    ) -> Booking:
        # La seña es global (D4-4) y su % se guarda en cada ítem al reservar: se prende solo para
        # los turnos que la necesitan y se vuelve al estado anterior. Lo mismo con la retención.
        antes = (ajustes.deposit_enabled, ajustes.deposit_bps, ajustes.hold_min)
        if con_sena:
            ajustes.deposit_enabled, ajustes.deposit_bps = True, 3000
        if hold_min is not None:
            ajustes.hold_min = hold_min
        await session.flush()
        cliente_id, vehiculo_id = gente[n]
        try:
            return await turnos.create(
                code=f"DEMO-{next(codigos):03d}",
                source=BookingSource.PANEL,
                channel=Channel.WHATSAPP,
                resource_id=puesto,
                start_at=_en(minutos),
                customer_id=cliente_id,
                vehicle_id=vehiculo_id,
                service_ids=[servicio],
                vehicle_size_id=auto.id,
                now=RESERVA,
            )
        finally:
            ajustes.deposit_enabled, ajustes.deposit_bps, ajustes.hold_min = antes
            await session.flush()

    def pago(monto: int, clave: str, cuando: datetime, medio: uuid.UUID) -> PaymentInput:
        return PaymentInput(monto, medio, f"seed-{tenant_id}-{clave}", cuando)

    def clave(nombre: str) -> str:
        return f"seed-{tenant_id}-{nombre}"

    # 1. Turno con seña que recorre toda la máquina del job hasta RETIRADO.
    completo = await turno(0, 0, premium.id, puesto_1.id, con_sena=True)
    await turnos.confirm_deposit(
        completo.id, pago(900_000, "sena-1", RESERVA, efectivo.id), now=RESERVA
    )
    job = await jobs.receive(
        idempotency_key=clave("rec-1"), arrived_at=_en(5), booking_id=completo.id
    )
    await jobs.record_inspection(
        job.id,
        idempotency_key=clave("insp-1"),
        occurred_at=_en(6),
        dirt_level=DirtLevel.BARRO,
        photo_consent=True,
        checklist={"llantas": True, "tapizado": False},
    )
    await jobs.start(job.id, idempotency_key=clave("ini-1"), occurred_at=_en(10))
    await jobs.adjust_price(
        job.id,
        idempotency_key=clave("ajuste-1"),
        occurred_at=_en(20),
        surcharge_cents=200_000,
        discount_cents=0,
        reason="Barro extra",
    )
    await jobs.finish(job.id, idempotency_key=clave("fin-1"), occurred_at=_en(95))
    duplicado = await jobs.record_payment(job.id, pago(500_000, "cobro-dup", _en(96), efectivo.id))
    await jobs.void_payment(
        duplicado.id, idempotency_key=clave("anula-1"), occurred_at=_en(97), reason="Cargado mal"
    )
    await jobs.record_payment(job.id, pago(2_300_000, "cobro-1", _en(98), credito.id))
    await jobs.pick_up(job.id, idempotency_key=clave("retiro-1"), occurred_at=_en(120))
    # F7: una propina en tarjeta sobre un servicio cobrado en tarjeta (bolsa común, D-013) y el
    # cierre opcional de la caja de efectivo del día sembrado (el del checkpoint lo carga el dueño).
    await jobs.record_tip(job.id, pago(150_000, "propina-1", _en(121), credito.id))
    caja = CashService(session, tenant_id, owner_id)
    dia = await caja.day(BASE.date())
    en_caja = next((m.net_cents for m in dia.methods if m.payment_method_id == efectivo.id), 0)
    await caja.close(
        business_date=BASE.date(),
        payment_method_id=efectivo.id,
        opening_cents=0,
        counted_cents=max(en_caja, 0),  # cuadra: el staging no debe mostrar un faltante falso
        notes="Cierre sintético",
        idempotency_key=clave("cierre-1"),
    )

    # 2. Llegó tarde: cancelado por demora, con la retención revertida.
    tarde = await turno(1, 0, lavado.id, puesto_2.id)
    job_tarde = await jobs.receive(
        idempotency_key=clave("rec-2"), arrived_at=_en(40), booking_id=tarde.id
    )
    await jobs.cancel_for_delay(
        job_tarde.id, idempotency_key=clave("demora-2"), occurred_at=_en(41)
    )
    await jobs.reverse_retention(
        job_tarde.id, idempotency_key=clave("revierte-2"), occurred_at=_en(60), reason="Avisó"
    )

    # 3. Cancelado por el cliente con seña: la seña se devuelve.
    cancelado = await turno(2, 180, premium.id, puesto_1.id, con_sena=True)
    await turnos.confirm_deposit(
        cancelado.id, pago(900_000, "sena-3", RESERVA, efectivo.id), now=RESERVA
    )
    cancelacion = await turnos.cancel_by_client(cancelado.id, now=RESERVA, reason="Viaje")
    await DepositResolutionService(session, tenant_id, owner_id).resolve(
        cancelacion.id,
        status=DepositStatus.DEVUELTA,
        reason="Transferido al cliente",
        resolved_at=RESERVA + timedelta(hours=2),
        refund=pago(900_000, "devolucion-3", RESERVA + timedelta(hours=2), efectivo.id),
    )

    # 4. A cotizar: cotizado y aceptado, queda confirmado para el día siguiente.
    cotizado = await turno(3, 24 * 60 + 180, tapizado.id, puesto_1.id)
    cotizaciones = QuoteService(session, tenant_id, owner_id)
    assert cotizado.quote_id is not None
    await cotizaciones.quote(
        cotizado.quote_id, agreed_price_cents=4_500_000, agreed_duration_min=150, quoted_at=RESERVA
    )
    await cotizaciones.accept(cotizado.quote_id, decided_at=RESERVA, now=RESERVA)
    suelta = await cotizaciones.create(
        customer_id=gente[3][0],
        service_id=tapizado.id,
        vehicle_size_id=auto.id,
        requested_at=RESERVA,
    )
    await cotizaciones.quote(
        suelta.id, agreed_price_cents=6_000_000, agreed_duration_min=240, quoted_at=RESERVA
    )
    await cotizaciones.reject(suelta.id, decided_at=RESERVA)

    # 5. Pendiente de seña (hold vigente), vencido y no asistió.
    await turno(4, 2 * 24 * 60, premium.id, puesto_1.id, con_sena=True, hold_min=30 * 24 * 60)
    vencible = await turno(4, 2 * 24 * 60, premium.id, puesto_2.id, con_sena=True)
    await turnos.expire_holds(vencible.resource_id, RESERVA + timedelta(hours=1))
    ausente = await turno(0, 3 * 24 * 60, lavado.id, puesto_1.id)
    # Sintético: el seed marca la inasistencia "después" de la hora del turno (5.3 lo exige).
    await turnos.mark_no_show(ausente.id, now=ausente.end_at)

    # 6. Walk-in presente, sin turno.
    await jobs.receive(
        idempotency_key=clave("walk-6"),
        arrived_at=_en(300),
        vehicle_id=walk_in_auto.vehicle.id,
        vehicle_size_id=suv.id,
        # Los servicios se suman (adenda C1): lavado + motor.
        service_ids=[lavado.id, motor.id],
        channel=Channel.CALLE,
    )

    # 7. F7B · costos: un gasto, un retiro y un pago al personal ya pagado (todo sintético).
    hoy = datetime.now(UTC).date()
    await ExpenseService(session, tenant_id, owner_id).create(
        expense_date=hoy,
        category="Insumos",
        description="Shampoo y paños (demo)",
        amount_cents=450_000,
        payment_method_id=transferencia.id,
        idempotency_key=clave("gasto-7"),
    )
    await WithdrawalService(session, tenant_id, owner_id).create(
        withdrawal_date=hoy,
        concept="Retiro demo",
        amount_cents=300_000,
        payment_method_id=transferencia.id,
        idempotency_key=clave("retiro-7"),
    )
    persona = await EmployeeService(session, tenant_id, owner_id).create(
        name="Persona Demo", user_id=None, notes=None
    )
    pagos = StaffPaymentService(session, tenant_id, owner_id)
    pendiente = await pagos.create(
        employee_id=persona.id,
        amount_cents=600_000,
        period_from=hoy,
        period_to=hoy,
        modality=StaffPaymentModality.POR_DIA,
        is_tip_share=False,
        notes=None,
        idempotency_key=clave("pago-personal-7"),
    )
    await pagos.pay(
        pendiente.id,
        payment_method_id=transferencia.id,
        paid_on=hoy,
        idempotency_key=clave("pagar-personal-7"),
    )

    # 8. F7C · fidelidad: una promo activa, sellos cargados a mano y un regalo (todo sintético).
    fidelidad = LoyaltyService(session, tenant_id, owner_id)
    promo = await fidelidad.create_promo(
        name="Lavados 4+1 (demo)",
        earn_type=EarnType.VISITAS,
        rule=PromoRule(
            threshold=4,
            service_ids=frozenset({lavado.id}),
            reward_kind=RewardKind.SERVICIO_GRATIS,
            reward_service_id=lavado.id,
        ),
        now=BASE,
    )
    await fidelidad.adjust(gente[0][0], promo.id, delta=2, reason="Tarjeta en papel (demo)")
    regalo = await fidelidad.grant_reward(
        customer_id=gente[1][0],
        kind=RewardKind.PORCENTAJE,
        value=1_000,
        reason="Cumpleaños (demo)",
    )

    # 9. F7C · un sorteo ya hecho, entre los que pagaron algo desde la fecha base del seed. Las
    # fechas van en el día **del negocio**, y el rango no pasa del año que admite un sorteo.
    sorteos = RaffleService(session, tenant_id, owner_id)
    ahora = datetime.now(UTC)
    desde = await sorteos.local_day(BASE)
    sorteo = await sorteos.create(
        name="Sorteo (demo)",
        date_from=desde,
        date_to=min(await sorteos.local_day(ahora), desde + timedelta(days=364)),
        min_visits=1,
        kind=RewardKind.TEXTO,
        text="Un aromatizante",
    )
    # Con «mañana» el período ya cerró y entran los trabajos cargados hoy.
    await sorteos.draw(sorteo.id, now=ahora + timedelta(days=1))

    # 10. F7C · WhatsApp: una cuenta **desconectada** (el worker no la usa y conectar una de verdad
    # no choca), un cliente que no quiere avisos y un aviso cancelado.
    session.add(
        WhatsappAccount(
            tenant_id=tenant_id,
            waba_id=f"demo-{tenant_id}",
            phone_number_id=f"demo-{tenant_id}",
            display_phone="+54 9 11 0000-0000",
            verified_name="Cuenta de demostración",
            token_encrypted="demo-sin-token",
            templates={},
            voided_at=ahora,
            void_reason="DESACTIVADO",
        )
    )
    cliente = await session.get(Customer, gente[1][0])
    assert cliente is not None  # recién sembrado
    await ConsentService(session, tenant_id, owner_id).record(cliente, False, ConsentSource.FICHA)
    session.add(
        Notification(
            tenant_id=tenant_id,
            customer_id=cliente.id,
            kind=NotificationKind.PREMIO,
            reward_id=regalo.id,
            status=NotificationStatus.CANCELADO,
            last_error="DESCONECTADO",
        )
    )
    await session.flush()
    return True


async def main() -> int:
    env = os.environ.get("APP_ENV", "")
    if env != "staging":
        _p(f"APP_ENV={env!r}: este seed solo corre en staging. No se hace nada.")
        return 1 if env == "production" else 0

    raw = os.environ.get("DATABASE_URL", "")
    if not raw:
        _p("falta DATABASE_URL")
        return 1

    password = os.environ.get(PASSWORD_ENV, "")
    if len(password) < 12:
        _p(f"falta {PASSWORD_ENV} (o tiene menos de 12 caracteres): no hay contraseña por defecto")
        return 1
    pw_hash = hash_password(password)

    engine = create_async_engine(_async_url(raw))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        for spec in TENANTS:
            # Una transacción por tenant: `set_config(..., true)` es LOCAL y no
            # puede sobrevivir de un tenant al siguiente.
            async with factory() as session, session.begin():
                await _seed_tenant(session, spec, pw_hash)
    finally:
        await engine.dispose()
    _p("OK")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
