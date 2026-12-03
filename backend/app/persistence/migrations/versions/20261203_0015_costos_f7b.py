"""Costos mínimos de la F7B: gastos, retiros del dueño, personal y sus pagos.

Revision ID: 0015_costos_f7b
Revises: 0014_patente_canonica
Create Date: 2026-12-03

Por qué (FASE-7B-CONTRATO §1): que el negocio cargue lo que sale sin salir de la app. Todo egreso
pasa por el libro de caja (D7B-1): nace una `SALIDA` en `cash_movements` con su propio origen.

1. `cash_movement_kind` suma `GASTO`, `RETIRO` y `PAGO_EMPLEADO`. `ALTER TYPE … ADD VALUE` no puede
   usarse en la misma transacción que lo estrena: esta migración **no inserta** ningún movimiento y
   el CHECK nuevo compara con `kind::text`.
2. Dos tipos nuevos, `staff_payment_status` y `staff_payment_modality`.
3. Tablas `employees`, `staff_payments`, `expenses` y `withdrawals`, con RLS y permisos del rol de
   runtime. **Nombres cortos a propósito:** con `owner_withdrawals` o `employee_payments` el nombre
   de la FK al medio de pago pasaba de los 63 caracteres que Postgres no trunca en silencio.
4. `cash_movements` suma `expense_id`, `withdrawal_id` y `staff_payment_id` (FK compuestas, un
   movimiento vivo por origen) y un CHECK de que a lo sumo uno de los cuatro orígenes está cargado
   y de que cada tipo de egreso exige el suyo.
5. **Guarda de slugs:** `gastos`, `empleados` y `resumen` pasan a ser rutas del front. Si un negocio
   vivo ya usa uno, corta **antes de tocar nada** y dice cuál (patrón de la 0010).

Idempotente (A6): tipos y tablas solo si faltan, `ADD COLUMN IF NOT EXISTS`, restricciones por
`pg_constraint`, índices con `IF NOT EXISTS`.

**Downgrade con corte explícito:** si hay egresos vivos, **corta y lo dice**: bajar borraría plata
registrada. Postgres no puede quitar un valor de un enum; los tres valores nuevos quedan en el tipo
(inofensivos sin filas), y se eliminan las columnas, las tablas y los tipos nuevos.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import SchemaItem

from app.persistence.db.rls import enable_rls, grant_app_role

revision: str = "0015_costos_f7b"
down_revision: str | None = "0014_patente_canonica"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '5s'"
ALIVE = "voided_at IS NULL"
# Congelados acá: la migración describe lo que agregó. `test_esquema_dominio_pg.py` los suma a lo
# que congelaron las anteriores y lo compara con `app/domain/enums.py`.
CASH_MOVEMENT_KIND_ADDED = ("GASTO", "RETIRO", "PAGO_EMPLEADO")
STAFF_PAYMENT_STATUS_ENUM = "staff_payment_status"
STAFF_PAYMENT_STATUSES = ("PENDIENTE", "PAGADO")
STAFF_PAYMENT_MODALITY_ENUM = "staff_payment_modality"
STAFF_PAYMENT_MODALITIES = ("POR_HORA", "POR_DIA", "PORCENTAJE_POR_VEHICULO")
VOID_REASONS = ("ERROR_DE_CARGA", "PEDIDO_DEL_USUARIO", "DESACTIVADO")
#: Rutas del front que desde la F7B ya no pueden ser el slug de un negocio.
NEW_RESERVED_SLUGS = ("empleados", "gastos", "resumen")

EMPLOYEES = "employees"
STAFF_PAYMENTS = "staff_payments"
EXPENSES = "expenses"
WITHDRAWALS = "withdrawals"
NEW_TABLES = (EMPLOYEES, STAFF_PAYMENTS, EXPENSES, WITHDRAWALS)
MOVEMENT_ORIGINS = (
    ("expense_id", EXPENSES),
    ("withdrawal_id", WITHDRAWALS),
    ("staff_payment_id", STAFF_PAYMENTS),
)
ORIGIN_CHECK = "ck_cash_movements_origen_coherente"
ORIGIN_CHECK_SQL = (
    "CHECK (num_nonnulls(payment_id, expense_id, withdrawal_id, staff_payment_id) <= 1 "
    "AND (kind::text <> 'GASTO' OR expense_id IS NOT NULL) "
    "AND (kind::text <> 'RETIRO' OR withdrawal_id IS NOT NULL) "
    "AND (kind::text <> 'PAGO_EMPLEADO' OR staff_payment_id IS NOT NULL) "
    "AND (expense_id IS NULL OR kind::text = 'GASTO') "
    "AND (withdrawal_id IS NULL OR kind::text = 'RETIRO') "
    "AND (staff_payment_id IS NULL OR kind::text = 'PAGO_EMPLEADO'))"
)
STATE_CHECK = "ck_staff_payments_estado_coherente"


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def _add_constraint(table: str, name: str, definition: str) -> None:
    """`ADD CONSTRAINT` idempotente: Postgres no tiene `ADD CONSTRAINT IF NOT EXISTS`."""
    op.execute(
        "DO $$ BEGIN "
        "IF NOT EXISTS (SELECT 1 FROM pg_constraint "
        f"WHERE conname = '{name}' AND conrelid = 'public.{table}'::regclass) THEN "
        f"ALTER TABLE {table} ADD CONSTRAINT {name} {definition}; "
        "END IF; END $$"
    )


def _base_columns(table: str) -> list[SchemaItem]:
    """Lo que trae `TenantScopedModel`: id, tenant, marcas de tiempo y anulación (ADR-0003)."""
    return [
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("voided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "void_reason",
            postgresql.ENUM(*VOID_REASONS, name="void_reason", create_type=False),
            nullable=True,
        ),
        sa.PrimaryKeyConstraint("id", name=f"pk_{table}"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=f"fk_{table}_tenant_id_tenants", ondelete="RESTRICT"
        ),
        sa.CheckConstraint(
            "(voided_at IS NULL) = (void_reason IS NULL)", name=op.f(f"ck_{table}_void_coherente")
        ),
    ]


def _fk(table: str, column: str, parent: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{parent}.tenant_id", f"{parent}.id"],
        name=f"fk_{table}_tenant_id_{column}_{parent}",
        ondelete="RESTRICT",
    )


def _check(table: str, name: str, sql: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(sql, name=op.f(f"ck_{table}_{name}"))


def _idempotency(table: str) -> sa.UniqueConstraint:
    return sa.UniqueConstraint(
        "tenant_id", "idempotency_key", name=f"uq_{table}_tenant_id_idempotency_key"
    )


def _indexes(table: str, *columns: str) -> None:
    op.create_index(f"ix_{table}_tenant_id", table, ["tenant_id"], if_not_exists=True)
    for column in columns:
        op.create_index(
            f"ix_{table}_tenant_id_{column}", table, ["tenant_id", column], if_not_exists=True
        )


def _secure(table: str) -> None:
    for statement in [*enable_rls(table), *grant_app_role([table])]:
        op.execute(statement)


# ── Upgrade ───────────────────────────────────────────────────────────────────


def _guard_new_slugs() -> None:
    """Corta si un negocio vivo usa un slug que pasó a reservado. Antes de tocar nada."""
    op.execute("ALTER TABLE tenants NO FORCE ROW LEVEL SECURITY")
    taken = [
        row[0]
        for row in op.get_bind().execute(
            sa.text(
                f"SELECT slug FROM tenants WHERE {ALIVE} AND slug = ANY(:reserved) ORDER BY slug"
            ),
            {"reserved": list(NEW_RESERVED_SLUGS)},
        )
    ]
    op.execute("ALTER TABLE tenants FORCE ROW LEVEL SECURITY")
    if taken:
        raise RuntimeError(
            "upgrade 0015: hay negocios vivos con un slug que ahora es una ruta de la app "
            f"({', '.join(taken)}). Cambiarles el slug a mano "
            "(UPDATE tenants SET slug = '<otro>' WHERE slug = '<reservado>') y reintentar."
        )


def _create_types() -> None:
    for name, values in (
        (STAFF_PAYMENT_STATUS_ENUM, STAFF_PAYMENT_STATUSES),
        (STAFF_PAYMENT_MODALITY_ENUM, STAFF_PAYMENT_MODALITIES),
    ):
        postgresql.ENUM(*values, name=name).create(op.get_bind(), checkfirst=True)


def _create_employees() -> None:
    if not _has_table(EMPLOYEES):
        op.create_table(
            EMPLOYEES,
            *_base_columns(EMPLOYEES),
            sa.Column("name", sa.Text(), nullable=False),
            sa.Column("user_id", sa.UUID(), nullable=True),
            sa.Column("notes", sa.Text(), nullable=True),
            _fk(EMPLOYEES, "user_id", "users"),
            _check(EMPLOYEES, "nombre_largo", "length(name) BETWEEN 1 AND 100"),
        )
    _indexes(EMPLOYEES, "user_id")
    # Una persona viva por nombre, sin distinguir mayúsculas (índice por expresión).
    op.execute(
        f"CREATE UNIQUE INDEX IF NOT EXISTS ux_{EMPLOYEES}_tenant_id_name_lower "
        f"ON {EMPLOYEES} (tenant_id, lower(name)) WHERE {ALIVE}"
    )
    _secure(EMPLOYEES)


def _create_staff_payments() -> None:
    t = STAFF_PAYMENTS
    if not _has_table(t):
        op.create_table(
            t,
            *_base_columns(t),
            sa.Column("employee_id", sa.UUID(), nullable=False),
            sa.Column("amount_cents", sa.BigInteger(), nullable=False),
            sa.Column("period_from", sa.Date(), nullable=False),
            sa.Column("period_to", sa.Date(), nullable=False),
            sa.Column(
                "modality",
                postgresql.ENUM(
                    *STAFF_PAYMENT_MODALITIES, name=STAFF_PAYMENT_MODALITY_ENUM, create_type=False
                ),
                nullable=False,
            ),
            sa.Column(
                "status",
                postgresql.ENUM(
                    *STAFF_PAYMENT_STATUSES, name=STAFF_PAYMENT_STATUS_ENUM, create_type=False
                ),
                nullable=False,
            ),
            sa.Column(
                "is_tip_share", sa.Boolean(), server_default=sa.text("false"), nullable=False
            ),
            sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("payment_method_id", sa.UUID(), nullable=True),
            sa.Column("actor_user_id", sa.UUID(), nullable=False),
            sa.Column("idempotency_key", sa.Text(), nullable=False),
            sa.Column("notes", sa.Text(), nullable=True),
            _idempotency(t),
            _fk(t, "employee_id", EMPLOYEES),
            _fk(t, "payment_method_id", "payment_methods"),
            _fk(t, "actor_user_id", "users"),
            _check(t, "importe_positivo", "amount_cents > 0"),
            _check(t, "periodo_coherente", "period_to >= period_from"),
            _check(t, "pago_coherente", "(paid_at IS NULL) = (payment_method_id IS NULL)"),
            sa.CheckConstraint(
                "(status::text = 'PAGADO') = (paid_at IS NOT NULL)", name=op.f(STATE_CHECK)
            ),
        )
    _indexes(t, "employee_id", "payment_method_id", "actor_user_id", "period_from")
    _secure(t)


def _create_expenses() -> None:
    t = EXPENSES
    if not _has_table(t):
        op.create_table(
            t,
            *_base_columns(t),
            sa.Column("expense_date", sa.Date(), nullable=False),
            sa.Column("category", sa.Text(), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("amount_cents", sa.BigInteger(), nullable=False),
            sa.Column("payment_method_id", sa.UUID(), nullable=False),
            sa.Column("actor_user_id", sa.UUID(), nullable=False),
            sa.Column("idempotency_key", sa.Text(), nullable=False),
            sa.Column("notes", sa.Text(), nullable=True),
            _idempotency(t),
            _fk(t, "payment_method_id", "payment_methods"),
            _fk(t, "actor_user_id", "users"),
            _check(t, "importe_positivo", "amount_cents > 0"),
            _check(t, "categoria_largo", "length(category) BETWEEN 1 AND 40"),
        )
    _indexes(t, "payment_method_id", "actor_user_id", "expense_date")
    _secure(t)


def _create_withdrawals() -> None:
    t = WITHDRAWALS
    if not _has_table(t):
        op.create_table(
            t,
            *_base_columns(t),
            sa.Column("withdrawal_date", sa.Date(), nullable=False),
            sa.Column("concept", sa.Text(), nullable=False),
            sa.Column("amount_cents", sa.BigInteger(), nullable=False),
            sa.Column("payment_method_id", sa.UUID(), nullable=False),
            sa.Column("actor_user_id", sa.UUID(), nullable=False),
            sa.Column("idempotency_key", sa.Text(), nullable=False),
            sa.Column("notes", sa.Text(), nullable=True),
            _idempotency(t),
            _fk(t, "payment_method_id", "payment_methods"),
            _fk(t, "actor_user_id", "users"),
            _check(t, "importe_positivo", "amount_cents > 0"),
            _check(t, "concepto_largo", "length(concept) BETWEEN 1 AND 200"),
        )
    _indexes(t, "payment_method_id", "actor_user_id", "withdrawal_date")
    _secure(t)


def _extend_cash_movements() -> None:
    for column, parent in MOVEMENT_ORIGINS:
        op.execute(f"ALTER TABLE cash_movements ADD COLUMN IF NOT EXISTS {column} uuid")
        _add_constraint(
            "cash_movements",
            f"fk_cash_movements_tenant_id_{column}_{parent}",
            f"FOREIGN KEY (tenant_id, {column}) REFERENCES {parent} (tenant_id, id) "
            "ON DELETE RESTRICT",
        )
        op.create_index(
            f"ix_cash_movements_tenant_id_{column}",
            "cash_movements",
            ["tenant_id", column],
            if_not_exists=True,
        )
        # Un movimiento vivo por origen (R2).
        op.create_index(
            f"ux_cash_movements_tenant_id_{column}",
            "cash_movements",
            ["tenant_id", column],
            unique=True,
            postgresql_where=sa.text(f"{column} IS NOT NULL AND {ALIVE}"),
            if_not_exists=True,
        )
    _add_constraint("cash_movements", ORIGIN_CHECK, ORIGIN_CHECK_SQL)


def upgrade() -> None:
    op.execute(LOCK_TIMEOUT)
    _guard_new_slugs()
    # El valor nuevo no se usa en esta transacción: solo se agrega.
    for valor in CASH_MOVEMENT_KIND_ADDED:
        op.execute(f"ALTER TYPE cash_movement_kind ADD VALUE IF NOT EXISTS '{valor}'")
    _create_types()
    _create_employees()
    _create_staff_payments()
    _create_expenses()
    _create_withdrawals()
    _extend_cash_movements()


def downgrade() -> None:
    """Vuelve al esquema de 0014. Corta, diciendo por qué, si perdería plata registrada."""
    op.execute(LOCK_TIMEOUT)
    # `NO FORCE` para que el chequeo vea todas las filas (con FORCE y sin tenant en contexto: 0).
    for table in ("cash_movements", *NEW_TABLES):
        if _has_table(table):
            op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    bind = op.get_bind()

    def _live(table: str) -> int:
        if not _has_table(table):
            return 0
        return int(bind.scalar(sa.text(f"SELECT count(*) FROM {table} WHERE {ALIVE}")) or 0)

    found = {table: _live(table) for table in (EXPENSES, WITHDRAWALS, STAFF_PAYMENTS)}
    if any(found.values()):
        raise RuntimeError(
            "downgrade 0015: se perderia plata registrada "
            f"({found[EXPENSES]} gastos vivos, {found[WITHDRAWALS]} retiros vivos, "
            f"{found[STAFF_PAYMENTS]} pagos al personal vivos). Anularlos a mano "
            "(UPDATE … SET voided_at = now(), void_reason = 'ERROR_DE_CARGA') y reintentar."
        )
    # Sin egresos vivos, lo que queda de estos tipos en el libro son filas anuladas: se borran para
    # que un `upgrade` posterior pueda volver a crear el CHECK de origen (sin esto fallaría).
    if _has_table("cash_movements"):
        op.execute(
            "DELETE FROM cash_movements "
            "WHERE kind::text IN ('GASTO', 'RETIRO', 'PAGO_EMPLEADO') AND voided_at IS NOT NULL"
        )
    op.execute(f"ALTER TABLE cash_movements DROP CONSTRAINT IF EXISTS {ORIGIN_CHECK}")
    for column, parent in MOVEMENT_ORIGINS:
        op.execute(f"DROP INDEX IF EXISTS ux_cash_movements_tenant_id_{column}")
        op.execute(f"DROP INDEX IF EXISTS ix_cash_movements_tenant_id_{column}")
        op.execute(
            "ALTER TABLE cash_movements DROP CONSTRAINT IF EXISTS "
            f"fk_cash_movements_tenant_id_{column}_{parent}"
        )
        op.execute(f"ALTER TABLE cash_movements DROP COLUMN IF EXISTS {column}")
    for table in (STAFF_PAYMENTS, EXPENSES, WITHDRAWALS, EMPLOYEES):
        op.drop_table(table, if_exists=True)
    for name in (STAFF_PAYMENT_STATUS_ENUM, STAFF_PAYMENT_MODALITY_ENUM):
        op.execute(f"DROP TYPE IF EXISTS {name}")
    # Los tres valores de `cash_movement_kind` quedan en el tipo: Postgres no puede quitarlos.
    op.execute("ALTER TABLE cash_movements FORCE ROW LEVEL SECURITY")
