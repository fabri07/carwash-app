"""Poblador de aislamiento — FASE-3-CONTRATO §6 y adenda A9 (Tester-aislamiento de T3).

`poblar(admin_engine, tenant_id)` inserta **exactamente una fila válida en cada tabla con
`tenant_id`** de `Base.metadata` para ese lavadero y devuelve `{tabla: id}`. Es la base de
B7/B14 (`test_aislamiento_dominio_pg.py`) y de los tests de F2 (`test_aislamiento_tenants_pg.py`).

Decisiones:

- **Superusuario y Core, sin servicios.** El poblador no puede depender del código que los tests
  verifican: inserta con `insert(tabla)` sobre la metadata del ORM (los enums, `jsonb` y `text[]`
  los adapta SQLAlchemy) con el superusuario, que se saltea RLS.
- **Todas las FKs llenas**, también las opcionales, y el ciclo `bookings.quote_id` ↔
  `quotes.booking_id` cerrado con un `UPDATE` posterior: con datos en cada FK, el grafo de A es
  el más rico posible y B14 lo recorre entero.
- **Enums con `Ñ`** a propósito: el turno queda en `PENDIENTE_SEÑA` y el cobro es una `SEÑA`.
- **Únicos derivados del tenant** (email, códigos, `idempotency_key`, teléfono, patente): dos
  lavaderos poblados no chocan ni siquiera en un único que por error fuera global.
- **Mismo horario en todos los lavaderos.** Los turnos de A y B se solapan en el tiempo (cada
  uno en su puesto): si el `EXCLUDE` no discriminara por tenant, poblar B fallaría.
- **Una tabla nueva sin receta falla**, no se saltea: `TablaSinPoblarError` con el nombre.

Datos sintéticos siempre (adenda A10): `@ejemplo.invalid`, `1144445555`, `AB123CD`.
"""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta
from typing import Any

from sqlalchemy import Table, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

import app.persistence.models  # noqa: F401  (registra todas las tablas en la metadata)
from app.persistence.db.base import Base

#: El turno de todos los lavaderos: mismo intervalo, a propósito (ver docstring).
INICIO_TURNO = datetime(2026, 10, 1, 13, 0, tzinfo=UTC)
FIN_TURNO = INICIO_TURNO + timedelta(minutes=60)
LLEGADA = INICIO_TURNO + timedelta(minutes=5)

PRECIO_CENTS = 2_000_000  # $ 20.000,00: el caso de `parseMoney_`
SENA_BPS = 3000
SENA_CENTS = 600_000


class TablaSinPoblarError(RuntimeError):
    """Hay una tabla con `tenant_id` que el poblador no sabe llenar."""


def tablas_tenant() -> list[Table]:
    """Toda tabla con `tenant_id`, en orden de dependencia (el ciclo con `use_alter` se ignora)."""
    return [t for t in Base.metadata.sorted_tables if "tenant_id" in t.c]


class _Contexto:
    """Ids ya insertados y valores únicos derivados del tenant."""

    def __init__(self, tenant_id: uuid.UUID) -> None:
        self.tenant_id = tenant_id
        self.tag = tenant_id.hex[:12]
        self.TAG = self.tag.upper()
        # 8 dígitos estables por tenant para teléfono; 3 para la patente.
        self.digitos = f"{tenant_id.int % 10**8:08d}"
        self.ids: dict[str, uuid.UUID] = {}

    def __getitem__(self, tabla: str) -> uuid.UUID:
        return self.ids[tabla]


Receta = Callable[[_Contexto], dict[str, Any]]


RECETAS: dict[str, Receta] = {
    # ── F2 ──
    # ── F4 · cuentas ──
    # `users` es el OWNER: sin perfil (CHECK `perfil_segun_rol`). La FK `users` →
    # `permission_profiles` la recorren los tests de `test_cuentas_pg.py` con un STAFF.
    "permission_profiles": lambda c: {"name": f"perfil de {c.tag}", "permissions": ["AGENDA_VER"]},
    "users": lambda c: {
        "email": f"usuario-{c.tag}@ejemplo.invalid",
        "password_hash": "no-es-un-hash",
        "role": "OWNER",
    },
    "idempotency_keys": lambda c: {"key": f"clave-{c.tag}", "action": "poblar"},
    # ── F4 · configuración ── 1:1 con el tenant: la crea `pg_tenant_factory` (como
    # `provision_tenant`), así que `poblar` reusa la que ya existe en vez de insertar otra.
    "tenant_settings": lambda c: {"address": f"Calle Falsa {c.tag}"},
    # ── 1.1 Catálogo ──
    "vehicle_sizes": lambda c: {"code": f"AUTO_{c.TAG}", "label": "Auto", "sort_order": 1},
    # ── F4 · servicios ── la categoría va antes que el servicio (FK compuesta).
    "service_categories": lambda c: {"name": f"Lavado {c.tag}", "sort_order": 1},
    "services": lambda c: {
        "name": f"Lavado completo {c.tag}",
        "category_id": c["service_categories"],
        # `glossary_code` único entre vivos: lleva el tag del tenant, como los demás únicos.
        "glossary_code": f"lavado_completo_{c.tag}",
        "search_key": f"lavado completo {c.tag}",
        "pricing_mode": "PRECIO_FIJO",
        "notes": "sintético",
    },
    "service_prices": lambda c: {
        "service_id": c["services"],
        "vehicle_size_id": c["vehicle_sizes"],
        "price_cents": PRECIO_CENTS,
        "duration_min": 60,
    },
    # ── F5 · agenda ── regla horaria del servicio (vie 09–16).
    "service_schedule_rules": lambda c: {
        "service_id": c["services"],
        "weekday": 5,
        "window_start": time(9, 0),
        "last_start": time(16, 0),
    },
    "resources": lambda c: {"name": f"Puesto 1 {c.tag}", "sort_order": 1},
    "business_hours": lambda c: {
        "weekday": 4,
        "opens_at": time(9, 0),
        "closes_at": time(13, 0),
    },
    "payment_methods": lambda c: {
        "code": f"EFECTIVO_{c.TAG}",
        "label": "Efectivo",
        "commission_bps": 0,
        "settlement_account": "Caja",
        "for_income": True,
        "for_expense": True,
    },
    # ── F4 · vehículos ── el catálogo va antes que `vehicles` (FKs compuestas). Nombres con el tag
    # del tenant: los únicos son por `search_key`, como los demás únicos derivados.
    "vehicle_makes": lambda c: {
        "name": f"Marca {c.tag}",
        "search_key": f"marca {c.tag}",
        "is_custom": True,
    },
    "vehicle_models": lambda c: {
        "make_id": c["vehicle_makes"],
        "name": f"Modelo {c.tag}",
        "body_type": "PICKUP",
        "search_key": f"modelo {c.tag}",
        "is_custom": True,
        "hidden_at": INICIO_TURNO,
    },
    "vehicle_colors": lambda c: {"name": f"Gris {c.tag}", "search_key": f"gris {c.tag}"},
    "body_type_sizes": lambda c: {"body_type": "PICKUP", "vehicle_size_id": c["vehicle_sizes"]},
    # ── 1.2 Clientes y vehículos ──
    "customers": lambda c: {
        "name": f"Cliente {c.tag}",
        "phone_e164": f"+54911{c.digitos}",
        "phone_raw": f"11{c.digitos}",
        "email": f"cliente-{c.tag}@ejemplo.invalid",
        "acquisition_channel": "WHATSAPP",
        "notes": "sintético",
        "legacy_ids": [f"CLI-{c.tag}"],
    },
    "vehicles": lambda c: {
        "plate": f"AB {c.digitos[-3:]} CD",
        "plate_normalized": f"AB{c.digitos[-3:]}CD",
        "plate_format": "MERCOSUR",
        "vehicle_size_id": c["vehicle_sizes"],
        "make_id": c["vehicle_makes"],
        "model_id": c["vehicle_models"],
        "color_id": c["vehicle_colors"],
        "brand_model": "Fiat Cronos",
        "color": "Gris",
        "notes": "sintético",
        "legacy_id": f"VEH-{c.tag}",
    },
    "customer_vehicles": lambda c: {
        "customer_id": c["customers"],
        "vehicle_id": c["vehicles"],
        "valid_from": INICIO_TURNO - timedelta(days=30),
        "is_primary": True,
    },
    # ── 1.3 Agenda ──
    "bookings": lambda c: {
        "code": f"TUR-{c.TAG}",
        "source": "TURNERO_WEB",
        "channel": "TURNERO_WEB",
        "status": "PENDIENTE_SEÑA",
        "resource_id": c["resources"],
        "start_at": INICIO_TURNO,
        "end_at": FIN_TURNO,
        "hold_expires_at": INICIO_TURNO - timedelta(hours=1),
        "customer_id": c["customers"],
        "vehicle_id": c["vehicles"],
        "vehicle_size_id": c["vehicle_sizes"],
        "duration_min": 60,
        "price_cents": PRECIO_CENTS,
        "deposit_required_cents": SENA_CENTS,
        "quote_id": None,  # se cierra el ciclo después de crear la cotización
        "terms_version": "v1",
        "terms_accepted_at": INICIO_TURNO - timedelta(days=1),
        "notes": "sintético",
        "legacy_id": f"TUR-LEG-{c.tag}",
    },
    "booking_items": lambda c: {
        "booking_id": c["bookings"],
        "service_id": c["services"],
        "position": 0,
        "service_name_snapshot": "Lavado completo",
        "duration_min": 60,
        "pricing_mode": "PRECIO_FIJO",
        "price_cents": PRECIO_CENTS,
        "deposit_bps": SENA_BPS,
    },
    "schedule_blocks": lambda c: {
        "resource_id": c["resources"],
        "starts_at": INICIO_TURNO + timedelta(days=1),
        "ends_at": INICIO_TURNO + timedelta(days=2),
        "reason": "Bloqueo operativo",
        "created_by_user_id": c["users"],
    },
    "schedule_openings": lambda c: {
        "resource_id": c["resources"],
        "starts_at": INICIO_TURNO + timedelta(days=3),
        "ends_at": INICIO_TURNO + timedelta(days=3, hours=2),
        "reason": "Apertura especial",
        "created_by_user_id": c["users"],
    },
    "customer_incident_marks": lambda c: {
        "customer_id": c["customers"],
        "booking_id": c["bookings"],
        "reason": "No avisó",
        "created_by_user_id": c["users"],
    },
    # ── 1.4 Operación ──
    "quotes": lambda c: {
        "customer_id": c["customers"],
        "vehicle_id": c["vehicles"],
        "service_id": c["services"],
        "vehicle_size_id": c["vehicle_sizes"],
        "booking_id": c["bookings"],
        "status": "ACEPTADO",
        "requested_at": INICIO_TURNO - timedelta(days=3),
        "agreed_price_cents": PRECIO_CENTS,
        "agreed_duration_min": 60,
        "supplies_purchaser": "CLIENTE",
        "supplies_cost_cents": 0,
        "expires_at": INICIO_TURNO,
        "quoted_at": INICIO_TURNO - timedelta(days=2),
        "decided_at": INICIO_TURNO - timedelta(days=2),
        "decided_by_user_id": c["users"],
        "notes": "sintético",
        "legacy_id": f"COT-{c.tag}",
    },
    "jobs": lambda c: {
        "booking_id": c["bookings"],
        "quote_id": c["quotes"],
        "customer_id": c["customers"],
        "vehicle_id": c["vehicles"],
        "vehicle_size_id": c["vehicle_sizes"],
        "resource_id": c["resources"],
        "responsible_user_id": c["users"],
        "channel": "TURNERO_WEB",
        "status": "PRESENTE",
        "base_price_cents": PRECIO_CENTS,
        "surcharge_cents": 0,
        "discount_cents": 0,
        "deposit_required_cents": SENA_CENTS,
        "scheduled_at": INICIO_TURNO,
        "arrived_at": LLEGADA,
        "arrival_delay_min": 5,
        "notes": "sintético",
        "legacy_id": f"JOB-{c.tag}",
        "legacy_review_flags": ["sintetico"],
    },
    "job_items": lambda c: {
        "job_id": c["jobs"],
        "service_id": c["services"],
        "position": 0,
        "service_name_snapshot": "Lavado completo",
        "duration_min": 60,
        "pricing_mode": "PRECIO_FIJO",
        "price_cents": PRECIO_CENTS,
    },
    "job_events": lambda c: {
        "job_id": c["jobs"],
        "event_type": "JOB_RECEIVED",
        "from_status": None,
        "to_status": "PRESENTE",
        "occurred_at": LLEGADA,
        "actor_user_id": c["users"],
        "idempotency_key": f"evento-{c.tag}",
        "metadata": {"source": "poblar"},
    },
    "job_inspections": lambda c: {
        "job_id": c["jobs"],
        "dirt_level": "NORMAL",
        "pre_existing_damage": "ninguno",
        "valuables": "ninguno",
        "photo_consent": True,
        "checklist": {"ruedas": True},
        "inspected_by_user_id": c["users"],
        "inspected_at": LLEGADA,
    },
    # ── 1.5 Dinero ──
    "payments": lambda c: {
        "job_id": c["jobs"],
        "booking_id": c["bookings"],
        "kind": "SEÑA",
        "amount_cents": SENA_CENTS,
        "payment_method_id": c["payment_methods"],
        "commission_bps": 0,
        "commission_cents": 0,
        "occurred_at": INICIO_TURNO - timedelta(days=1),
        "actor_user_id": c["users"],
        "idempotency_key": f"cobro-{c.tag}",
        "reference": "sintético",
        "notes": "sintético",
        "legacy_id": f"PAG-{c.tag}",
        "legacy_review_flags": ["sintetico"],
    },
    "cancellations": lambda c: {
        "booking_id": c["bookings"],
        "initiator": "CLIENTE",
        "classification": "NORMAL",
        "requested_at": INICIO_TURNO - timedelta(days=2),
        "anticipation_min": 2880,
        "reason": "Prefiere no informarlo",
        "previous_status": "PENDIENTE_SEÑA",
        "resulting_status": "CANCELADO_CLIENTE",
        "deposit_paid_cents": SENA_CENTS,
        "deposit_status": "DEVUELTA",
        "resolved_at": INICIO_TURNO - timedelta(days=1),
        "resolved_by_user_id": c["users"],
        "resolution_reason": "devolución sintética",
        "refund_payment_id": c["payments"],
        "actor_user_id": c["users"],
        "terms_version": "v1",
    },
    "cash_movements": lambda c: {
        "direction": "ENTRADA",
        "kind": "COBRO",
        "amount_cents": SENA_CENTS,
        "payment_method_id": c["payment_methods"],
        "payment_id": c["payments"],
        "occurred_at": INICIO_TURNO - timedelta(days=1),
        "actor_user_id": c["users"],
        "idempotency_key": f"caja-{c.tag}",
        "notes": "sintético",
    },
    # ── F7 · cierre de caja ──
    "cash_closings": lambda c: {
        "business_date": INICIO_TURNO.date(),
        "payment_method_id": c["payment_methods"],
        "opening_cents": 0,
        "expected_cents": SENA_CENTS,
        "counted_cents": SENA_CENTS,
        "difference_cents": 0,
        "notes": "sintético",
        "actor_user_id": c["users"],
        "idempotency_key": f"cierre-{c.tag}",
    },
    # ── F7B · costos mínimos ──
    "employees": lambda c: {
        "name": f"Persona {c.tag}",
        "user_id": c["users"],
        "notes": "sintético",
    },
    "staff_payments": lambda c: {
        "employee_id": c["employees"],
        "amount_cents": 500_000,
        "period_from": INICIO_TURNO.date() - timedelta(days=1),
        "period_to": INICIO_TURNO.date(),
        "modality": "POR_DIA",
        "status": "PAGADO",
        "is_tip_share": True,
        "paid_at": INICIO_TURNO - timedelta(days=1),
        "payment_method_id": c["payment_methods"],
        "actor_user_id": c["users"],
        "idempotency_key": f"pago-personal-{c.tag}",
        "notes": "sintético",
    },
    "expenses": lambda c: {
        "expense_date": INICIO_TURNO.date(),
        "category": "Insumos",
        "description": "sintético",
        "amount_cents": 120_000,
        "payment_method_id": c["payment_methods"],
        "actor_user_id": c["users"],
        "idempotency_key": f"gasto-{c.tag}",
        "notes": "sintético",
    },
    "withdrawals": lambda c: {
        "withdrawal_date": INICIO_TURNO.date(),
        "concept": "sintético",
        "amount_cents": 80_000,
        "payment_method_id": c["payment_methods"],
        "actor_user_id": c["users"],
        "idempotency_key": f"retiro-{c.tag}",
        "notes": "sintético",
    },
    # ── F7C · fidelidad ──
    "loyalty_promos": lambda c: {"name": f"Promo {c.tag}", "earn_type": "VISITAS"},
    "loyalty_promo_versions": lambda c: {
        "promo_id": c["loyalty_promos"],
        "number": 1,
        "threshold": 4,
        "service_ids": [str(c["services"])],
        "reward_kind": "SERVICIO_GRATIS",
        "reward_service_id": c["services"],
    },
    "loyalty_promo_periods": lambda c: {
        "promo_id": c["loyalty_promos"],
        "activated_at": INICIO_TURNO - timedelta(days=30),
    },
    "loyalty_cards": lambda c: {
        "promo_id": c["loyalty_promos"],
        "version_id": c["loyalty_promo_versions"],
        "customer_id": c["customers"],
        "opened_on": INICIO_TURNO.date(),
        "completed_at": INICIO_TURNO,
    },
    "loyalty_entries": lambda c: {
        "card_id": c["loyalty_cards"],
        "job_id": c["jobs"],
        "delta": 4,
        "source": "AJUSTE",
        "reason": "sintético",
        "actor_user_id": c["users"],
    },
    "rewards": lambda c: {
        "code": f"P-{c.TAG}",
        "customer_id": c["customers"],
        "origin": "TARJETA",
        "promo_id": c["loyalty_promos"],
        "card_id": c["loyalty_cards"],
        "kind": "SERVICIO_GRATIS",
        "reward_service_id": c["services"],
        "service_ids": [],
        "status": "CANJEADO",
        "job_id": c["jobs"],
        "redeemed_at": INICIO_TURNO,
        "actor_user_id": c["users"],
    },
    "whatsapp_accounts": lambda c: {
        "waba_id": f"waba-{c.tag}",
        "phone_number_id": f"pn-{c.tag}",
        "display_phone": "+54 9 11 5555-0000",
        "verified_name": "Lavadero Demo",
        "token_encrypted": "cifrado",
    },
    "customer_consents": lambda c: {
        "customer_id": c["customers"],
        "granted": True,
        "phone_e164": "+5491155550000",
        "source": "FICHA",
        "actor_user_id": c["users"],
    },
    "notifications": lambda c: {
        "customer_id": c["customers"],
        "kind": "PREMIO",
        "reward_id": c["rewards"],
        "status": "PENDIENTE",
    },
    "raffles": lambda c: {
        "name": f"Sorteo {c.TAG}",
        "date_from": INICIO_TURNO.date(),
        "date_to": INICIO_TURNO.date(),
        "min_visits": 1,
        "reward_kind": "SERVICIO_GRATIS",
        "reward_service_id": c["services"],
        "drawn_at": INICIO_TURNO,
        "winner_customer_id": c["customers"],
        "reward_id": c["rewards"],
        "actor_user_id": c["users"],
    },
    "raffle_entries": lambda c: {
        "raffle_id": c["raffles"],
        "customer_id": c["customers"],
        "visits": 1,
    },
}


#: FKs cuya columna está atada a otra por un CHECK: para apuntarla a otro padre hay que mover
#: también la otra, o el CHECK corta antes que la FK y el test no prueba la FK. La fila de
#: `users` es el OWNER (sin perfil, `perfil_segun_rol`): para probar la FK de su perfil pasa
#: a STAFF en el mismo UPDATE.
_SET_ACOMPANANTE: dict[tuple[str, str], str] = {
    ("users", "permission_profile_id"): "role = 'STAFF', ",
    # F7B: el movimiento sembrado es un COBRO con `payment_id`; `origen_coherente` exige que un
    # egreso tenga su origen y ningún pago.
    ("cash_movements", "expense_id"): "kind = 'GASTO', direction = 'SALIDA', payment_id = NULL, ",
    ("cash_movements", "withdrawal_id"): (
        "kind = 'RETIRO', direction = 'SALIDA', payment_id = NULL, "
    ),
    ("cash_movements", "staff_payment_id"): (
        "kind = 'PAGO_EMPLEADO', direction = 'SALIDA', payment_id = NULL, "
    ),
    # F7C: el aviso sembrado es de premio; `tarjeta_coherente` exige cambiar el tipo entero.
    ("notifications", "card_id"): "kind = 'TARJETA', reward_id = NULL, ",
}


def set_que_apunta(tabla: str, columna: str, parametro: str = ":padre_a") -> str:
    """Cláusula `SET` que apunta `tabla.columna` a `parametro` sin chocar con un CHECK."""
    return f"{_SET_ACOMPANANTE.get((tabla, columna), '')}{columna} = {parametro}"


def verificar_recetas() -> None:
    """Falla con un mensaje claro si la metadata y las recetas no coinciden."""
    en_metadata = {t.name for t in tablas_tenant()}
    faltan = sorted(en_metadata - set(RECETAS))
    if faltan:
        raise TablaSinPoblarError(
            f"tablas con tenant_id sin receta en _poblar_dominio.RECETAS: {faltan}. "
            "Agregá una fila válida para cada una: sin eso el aislamiento de esa tabla "
            "no se prueba (FASE-3-CONTRATO B7/B14)."
        )
    sobran = sorted(set(RECETAS) - en_metadata)
    if sobran:
        raise TablaSinPoblarError(
            f"recetas de tablas que ya no existen o no tienen tenant: {sobran}"
        )


async def _insertar(conn: AsyncConnection, tabla: Table, valores: dict[str, Any]) -> uuid.UUID:
    fila_id = uuid.uuid4()
    await conn.execute(insert(tabla).values(id=fila_id, **valores))
    return fila_id


async def poblar(
    admin_engine: AsyncEngine, tenant_id: uuid.UUID, *, user_id: uuid.UUID | None = None
) -> dict[str, uuid.UUID]:
    """Una fila válida por tabla con `tenant_id` para `tenant_id`. Devuelve `{tabla: id}`.

    `user_id`: usuario ya existente del tenant (p. ej. creado con `pg_user_factory` para
    poder loguearse). Si viene, no se crea otro y se devuelve en `"users"`.
    """
    verificar_recetas()
    ctx = _Contexto(tenant_id)
    async with admin_engine.begin() as conn:
        for tabla in tablas_tenant():
            if tabla.name == "users" and user_id is not None:
                ctx.ids["users"] = user_id
                continue
            if tabla.name == "tenant_settings":
                existente = await conn.scalar(
                    select(tabla.c.id).where(tabla.c.tenant_id == tenant_id)
                )
                if existente is not None:
                    ctx.ids["tenant_settings"] = existente
                    continue
            valores = {"tenant_id": tenant_id, **RECETAS[tabla.name](ctx)}
            desconocidas = set(valores) - set(tabla.c.keys())
            if desconocidas:
                raise TablaSinPoblarError(
                    f"la receta de {tabla.name} usa columnas que no existen: {sorted(desconocidas)}"
                )
            ctx.ids[tabla.name] = await _insertar(conn, tabla, valores)
        # Ciclo `bookings.quote_id` ↔ `quotes.booking_id` (FK con `use_alter`).
        bookings = Base.metadata.tables["bookings"]
        await conn.execute(
            update(bookings).where(bookings.c.id == ctx["bookings"]).values(quote_id=ctx["quotes"])
        )
    return dict(ctx.ids)
