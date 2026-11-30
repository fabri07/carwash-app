"""Caja de la F7: la propina y el cierre de caja opcional.

Revision ID: 0012_caja_f7
Revises: 0011_operacion_f6
Create Date: 2026-12-01

Por qué (FASE-7-CONTRATO §2): D-013 pide propinas a una bolsa común, con su propio medio, fuera del
total del servicio pero dentro de la caja (D7-1: un `payments` con `kind = PROPINA`), y la
respuesta 10 de la F3 pide apertura y cierre de caja opcionales (D7-3).

1. `payment_kind` y `cash_movement_kind` suman `PROPINA`. `ALTER TYPE … ADD VALUE` no puede usarse
   en la misma transacción que lo estrena: esta migración **no inserta** ninguna propina.
2. `payments`: `CHECK (kind <> 'PROPINA' OR job_id IS NOT NULL)`, con `kind::text` para no usar el
   valor nuevo del enum dentro de la misma transacción que lo agrega.
3. Tabla `cash_closings` (cierre y arqueo por medio y día), con RLS y permisos del rol de runtime.

Idempotente (A6): `ADD VALUE IF NOT EXISTS`, la tabla solo si falta, el CHECK por `pg_constraint`.

**Downgrade con corte explícito:** si hay propinas o cierres vivos, **corta y lo dice**: bajar
borraría plata registrada. Postgres no puede quitar un valor de un enum; el valor `PROPINA` queda en
los tipos (inofensivo sin filas) y la tabla se elimina.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import SchemaItem

from app.persistence.db.rls import enable_rls, grant_app_role

revision: str = "0012_caja_f7"
down_revision: str | None = "0011_operacion_f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '5s'"
# Congelados acá: la migración describe lo que agregó. `test_esquema_dominio_pg.py` los suma a lo
# que congeló la 0003 y lo compara con `app/domain/enums.py`.
PAYMENT_KIND_ADDED = ("PROPINA",)
CASH_MOVEMENT_KIND_ADDED = ("PROPINA",)
VOID_REASONS = ("ERROR_DE_CARGA", "PEDIDO_DEL_USUARIO", "DESACTIVADO")
CLOSINGS = "cash_closings"
PROPINA_CHECK = "ck_payments_propina_con_job"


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
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=f"fk_{table}_tenant_id_tenants", ondelete="RESTRICT"
        ),
        sa.CheckConstraint(
            "(voided_at IS NULL) = (void_reason IS NULL)", name=op.f(f"ck_{table}_void_coherente")
        ),
    ]


def _tenant_fk(column: str, parent: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{parent}.tenant_id", f"{parent}.id"],
        name=f"fk_{CLOSINGS}_tenant_id_{column}_{parent}",
        ondelete="RESTRICT",
    )


def _check(name: str, sql: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(sql, name=op.f(f"ck_{CLOSINGS}_{name}"))


def _create_closings() -> None:
    if not _has_table(CLOSINGS):
        op.create_table(
            CLOSINGS,
            *_base_columns(CLOSINGS),
            sa.Column("business_date", sa.Date(), nullable=False),
            sa.Column("payment_method_id", sa.UUID(), nullable=False),
            sa.Column("opening_cents", sa.BigInteger(), nullable=False),
            sa.Column("expected_cents", sa.BigInteger(), nullable=False),
            sa.Column("counted_cents", sa.BigInteger(), nullable=False),
            sa.Column("difference_cents", sa.BigInteger(), nullable=False),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column("actor_user_id", sa.UUID(), nullable=False),
            sa.Column("idempotency_key", sa.Text(), nullable=False),
            sa.UniqueConstraint(
                "tenant_id", "idempotency_key", name=f"uq_{CLOSINGS}_tenant_id_idempotency_key"
            ),
            _tenant_fk("payment_method_id", "payment_methods"),
            _tenant_fk("actor_user_id", "users"),
            _check("apertura_no_negativa", "opening_cents >= 0"),
            _check("contado_no_negativo", "counted_cents >= 0"),
            _check("diferencia_coherente", "difference_cents = counted_cents - expected_cents"),
        )
    op.create_index(f"ix_{CLOSINGS}_tenant_id", CLOSINGS, ["tenant_id"], if_not_exists=True)
    for column in ("payment_method_id", "actor_user_id"):
        op.create_index(
            f"ix_{CLOSINGS}_tenant_id_{column}",
            CLOSINGS,
            ["tenant_id", column],
            if_not_exists=True,
        )
    op.create_index(
        f"ux_{CLOSINGS}_tenant_id_business_date_payment_method_id",
        CLOSINGS,
        ["tenant_id", "business_date", "payment_method_id"],
        unique=True,
        postgresql_where=sa.text("voided_at IS NULL"),
        if_not_exists=True,
    )
    for statement in [*enable_rls(CLOSINGS), *grant_app_role([CLOSINGS])]:
        op.execute(statement)


def upgrade() -> None:
    op.execute(LOCK_TIMEOUT)
    # El valor nuevo no se usa en esta transacción: solo se agrega.
    for tipo, valores in (
        ("payment_kind", PAYMENT_KIND_ADDED),
        ("cash_movement_kind", CASH_MOVEMENT_KIND_ADDED),
    ):
        for valor in valores:
            op.execute(f"ALTER TYPE {tipo} ADD VALUE IF NOT EXISTS '{valor}'")
    _create_closings()
    _add_constraint(
        "payments", PROPINA_CHECK, "CHECK (kind::text <> 'PROPINA' OR job_id IS NOT NULL)"
    )


def downgrade() -> None:
    """Vuelve al esquema de 0011. Corta, diciendo por qué, si perdería plata registrada."""
    op.execute(LOCK_TIMEOUT)
    # `NO FORCE` para que el chequeo vea todas las filas (con FORCE y sin tenant en contexto: 0).
    for table in ("payments", "cash_movements", CLOSINGS):
        if _has_table(table):
            op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    bind = op.get_bind()
    tips = int(
        bind.scalar(
            sa.text(
                "SELECT count(*) FROM payments WHERE voided_at IS NULL AND kind::text = 'PROPINA'"
            )
        )
        or 0
    )
    closings = (
        int(bind.scalar(sa.text(f"SELECT count(*) FROM {CLOSINGS} WHERE voided_at IS NULL")) or 0)
        if _has_table(CLOSINGS)
        else 0
    )
    if tips or closings:
        raise RuntimeError(
            f"downgrade 0012: se perderia plata registrada ({tips} propinas vivas, {closings} "
            "cierres de caja vivos). Anularlos a mano (UPDATE … SET voided_at = now(), "
            "void_reason = 'ERROR_DE_CARGA') y reintentar."
        )
    op.execute(f"ALTER TABLE payments DROP CONSTRAINT IF EXISTS {PROPINA_CHECK}")
    op.drop_table(CLOSINGS, if_exists=True)
    # El valor PROPINA queda en los enums: Postgres no puede quitarlo. Sin filas, es inofensivo.
    for table in ("payments", "cash_movements"):
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
