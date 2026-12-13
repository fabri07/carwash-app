"""Fidelidad de la F7C: promos, sellos y premios; total en 0 con premio.

Revision ID: 0016_fidelidad_f7c
Revises: 0015_costos_f7b
Create Date: 2026-12-13

Por qué (FASE-7C-CONTRATO §2): cada negocio arma sus promos.

1. `jobs.reward_discount_cents`, y `total_positivo` pasa a admitir total 0 **solo** con premio.
2. `job_event_type` suma `REWARD_APPLIED`, `REWARD_REMOVED` y `CUSTOMER_ASSIGNED` (no se usan en
   esta transacción).
3. Tablas `loyalty_promos`, `loyalty_promo_versions`, `loyalty_promo_periods`, `loyalty_cards`,
   `loyalty_entries` (append-only) y `rewards`, con RLS y permisos del rol de runtime.
4. **Guarda de slugs:** `fidelidad` pasa a ser una ruta del front (patrón de la 0010).

Idempotente. **La bajada corta** si hay premios vivos o trabajos con premio aplicado: perdería lo
que un cliente tiene ganado. Sin relleno de datos: no necesita `NO FORCE` al subir.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import SchemaItem

from app.persistence.db.rls import (
    append_only_trigger,
    drop_append_only_trigger,
    enable_rls,
    grant_app_role,
    grant_app_role_append_only,
)

revision: str = "0016_fidelidad_f7c"
down_revision: str | None = "0015_costos_f7b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '5s'"
ALIVE = "voided_at IS NULL"
# Congelados acá: la migración describe lo que creó.
JOB_EVENT_TYPE_ADDED = ("REWARD_APPLIED", "REWARD_REMOVED", "CUSTOMER_ASSIGNED")
ENUMS: dict[str, tuple[str, ...]] = {
    "loyalty_earn_type": ("VISITAS", "GASTO"),
    "reward_kind": ("SERVICIO_GRATIS", "PORCENTAJE", "MONTO", "TEXTO"),
    "reward_status": ("DISPONIBLE", "CANJEADO", "ANULADO"),
    "reward_origin": ("TARJETA", "MANUAL", "SORTEO", "CAMPANA"),
    "loyalty_entry_source": ("TRABAJO", "AJUSTE", "TRASPASO"),
}
VOID_REASONS = ("ERROR_DE_CARGA", "PEDIDO_DEL_USUARIO", "DESACTIVADO")
NEW_RESERVED_SLUGS = ("fidelidad",)

PROMOS = "loyalty_promos"
VERSIONS = "loyalty_promo_versions"
PERIODS = "loyalty_promo_periods"
CARDS = "loyalty_cards"
ENTRIES = "loyalty_entries"
REWARDS = "rewards"
#: En orden de creación; la bajada los borra al revés.
NEW_TABLES = (PROMOS, VERSIONS, PERIODS, CARDS, ENTRIES, REWARDS)

_NET = "base_price_cents + surcharge_cents - discount_cents"
TOTAL_CHECK = "ck_jobs_total_positivo"
TOTAL_CHECK_NEW = (
    f"CHECK ({_NET} - reward_discount_cents > 0 "
    f"OR (reward_discount_cents > 0 AND {_NET} - reward_discount_cents = 0))"
)
TOTAL_CHECK_OLD = f"CHECK ({_NET} > 0)"
REWARD_VALUE_SQL = (
    "({k} <> 'PORCENTAJE' OR coalesce(reward_value, 0) BETWEEN 1 AND 10000) "
    "AND ({k} <> 'MONTO' OR coalesce(reward_value, 0) > 0) "
    "AND ({k} <> 'SERVICIO_GRATIS' OR reward_service_id IS NOT NULL) "
    "AND ({k} <> 'TEXTO' OR reward_text IS NOT NULL)"
)


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def _enum(name: str) -> postgresql.ENUM:
    return postgresql.ENUM(*ENUMS[name], name=name, create_type=False)


def _uuid(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.UUID(), nullable=nullable)


def _ts(name: str, *, nullable: bool = True) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _common(table: str) -> list[SchemaItem]:
    """id, tenant y su `UNIQUE (tenant_id, id)`."""
    return [
        _uuid("id"),
        _uuid("tenant_id"),
        sa.PrimaryKeyConstraint("id", name=f"pk_{table}"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=f"fk_{table}_tenant_id_tenants", ondelete="RESTRICT"
        ),
    ]


def _base_columns(table: str) -> list[SchemaItem]:
    """Lo que trae `TenantScopedModel` (ADR-0003)."""
    return [
        *_common(table),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        _ts("voided_at"),
        sa.Column(
            "void_reason",
            postgresql.ENUM(*VOID_REASONS, name="void_reason", create_type=False),
            nullable=True,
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


def _create(table: str, *items: SchemaItem) -> None:
    if not _has_table(table):
        op.create_table(table, *items)


def _indexes(table: str, *columns: tuple[str, ...]) -> None:
    op.create_index(f"ix_{table}_tenant_id", table, ["tenant_id"], if_not_exists=True)
    for cols in columns:
        op.create_index(
            f"ix_{table}_tenant_id_{'_'.join(cols)}",
            table,
            ["tenant_id", *cols],
            if_not_exists=True,
        )


def _secure(table: str) -> None:
    for statement in [*enable_rls(table), *grant_app_role([table])]:
        op.execute(statement)


# ── Upgrade ───────────────────────────────────────────────────────────────────


def _guard_new_slugs() -> None:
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
            "upgrade 0016: hay negocios vivos con un slug que ahora es una ruta de la app "
            f"({', '.join(taken)}). Cambiarles el slug a mano "
            "(UPDATE tenants SET slug = '<otro>' WHERE slug = '<reservado>') y reintentar."
        )


def _extend_jobs() -> None:
    op.execute(
        "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS reward_discount_cents bigint "
        "NOT NULL DEFAULT 0"
    )
    op.execute("ALTER TABLE jobs DROP CONSTRAINT IF EXISTS ck_jobs_premio_no_negativo")
    op.execute(
        "ALTER TABLE jobs ADD CONSTRAINT ck_jobs_premio_no_negativo "
        "CHECK (reward_discount_cents >= 0)"
    )
    op.execute(f"ALTER TABLE jobs DROP CONSTRAINT IF EXISTS {TOTAL_CHECK}")
    op.execute(f"ALTER TABLE jobs ADD CONSTRAINT {TOTAL_CHECK} {TOTAL_CHECK_NEW}")


def _create_promos() -> None:
    t = PROMOS
    _create(
        t,
        *_base_columns(t),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("earn_type", _enum("loyalty_earn_type"), nullable=False),
        _check(t, "nombre_largo", "length(name) BETWEEN 1 AND 60"),
    )
    _indexes(t)
    _secure(t)


def _create_versions() -> None:
    t = VERSIONS
    _create(
        t,
        *_base_columns(t),
        _uuid("promo_id"),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("threshold", sa.BigInteger(), nullable=False),
        sa.Column("service_ids", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("card_days", sa.Integer(), nullable=True),
        sa.Column("reward_days", sa.Integer(), nullable=True),
        sa.Column("reward_kind", _enum("reward_kind"), nullable=False),
        sa.Column("reward_value", sa.BigInteger(), nullable=True),
        _uuid("reward_service_id", nullable=True),
        sa.Column("reward_text", sa.Text(), nullable=True),
        sa.UniqueConstraint(
            "tenant_id", "promo_id", "number", name=f"uq_{t}_tenant_id_promo_id_number"
        ),
        _fk(t, "promo_id", PROMOS),
        _fk(t, "reward_service_id", "services"),
        _check(t, "umbral_positivo", "threshold > 0"),
        _check(t, "vence_tarjeta_positivo", "card_days IS NULL OR card_days > 0"),
        _check(t, "vence_premio_positivo", "reward_days IS NULL OR reward_days > 0"),
        _check(t, "premio_coherente", REWARD_VALUE_SQL.format(k="reward_kind")),
    )
    _indexes(t, ("promo_id",), ("reward_service_id",))
    _secure(t)


def _create_periods() -> None:
    t = PERIODS
    _create(
        t,
        *_base_columns(t),
        _uuid("promo_id"),
        _ts("activated_at", nullable=False),
        _ts("deactivated_at"),
        _fk(t, "promo_id", PROMOS),
    )
    _indexes(t, ("promo_id",))
    op.create_index(
        f"ux_{t}_tenant_id_promo_id",
        t,
        ["tenant_id", "promo_id"],
        unique=True,
        postgresql_where=sa.text(f"deactivated_at IS NULL AND {ALIVE}"),
        if_not_exists=True,
    )
    _secure(t)


def _create_cards() -> None:
    t = CARDS
    _create(
        t,
        *_base_columns(t),
        _uuid("promo_id"),
        _uuid("version_id"),
        _uuid("customer_id"),
        sa.Column("opened_on", sa.Date(), nullable=False),
        sa.Column("expires_on", sa.Date(), nullable=True),
        _ts("completed_at"),
        sa.Column("needs_review", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        _fk(t, "promo_id", PROMOS),
        _fk(t, "version_id", VERSIONS),
        _fk(t, "customer_id", "customers"),
    )
    _indexes(t, ("promo_id",), ("version_id",), ("customer_id", "promo_id"))
    _secure(t)


def _create_entries() -> None:
    t = ENTRIES
    _create(
        t,
        *_common(t),
        _uuid("card_id"),
        _uuid("job_id", nullable=True),
        sa.Column("delta", sa.BigInteger(), nullable=False),
        sa.Column("source", _enum("loyalty_entry_source"), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        _uuid("actor_user_id", nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        _fk(t, "card_id", CARDS),
        _fk(t, "job_id", "jobs"),
        _fk(t, "actor_user_id", "users"),
        _check(t, "delta_no_nulo", "delta <> 0"),
        _check(t, "ajuste_con_motivo", "source <> 'AJUSTE' OR reason IS NOT NULL"),
    )
    _indexes(t, ("card_id",), ("job_id",), ("actor_user_id",))
    for statement in [
        *enable_rls(t),
        *grant_app_role_append_only([t]),
        *append_only_trigger(t),
    ]:
        op.execute(statement)


def _create_rewards() -> None:
    t = REWARDS
    _create(
        t,
        *_base_columns(t),
        sa.Column("code", sa.Text(), nullable=False),
        _uuid("customer_id", nullable=True),
        sa.Column("transferable", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("origin", _enum("reward_origin"), nullable=False),
        _uuid("promo_id", nullable=True),
        _uuid("card_id", nullable=True),
        sa.Column("kind", _enum("reward_kind"), nullable=False),
        sa.Column("reward_value", sa.BigInteger(), nullable=True),
        _uuid("reward_service_id", nullable=True),
        sa.Column("reward_text", sa.Text(), nullable=True),
        sa.Column("service_ids", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("expires_on", sa.Date(), nullable=True),
        sa.Column("status", _enum("reward_status"), nullable=False),
        _uuid("job_id", nullable=True),
        _ts("redeemed_at"),
        sa.Column("reason", sa.Text(), nullable=True),
        _uuid("actor_user_id", nullable=True),
        sa.UniqueConstraint("tenant_id", "code", name=f"uq_{t}_tenant_id_code"),
        _fk(t, "customer_id", "customers"),
        _fk(t, "promo_id", PROMOS),
        _fk(t, "card_id", CARDS),
        _fk(t, "reward_service_id", "services"),
        _fk(t, "job_id", "jobs"),
        _fk(t, "actor_user_id", "users"),
        _check(t, "canje_coherente", "(status = 'CANJEADO') = (job_id IS NOT NULL)"),
        _check(t, "con_cliente_o_vale", "customer_id IS NOT NULL OR transferable"),
        _check(t, "premio_coherente", REWARD_VALUE_SQL.format(k="kind")),
    )
    _indexes(
        t,
        ("customer_id",),
        ("promo_id",),
        ("card_id",),
        ("reward_service_id",),
        ("job_id",),
        ("actor_user_id",),
    )
    op.create_index(
        f"ux_{t}_canjeado_tenant_id_job_id",
        t,
        ["tenant_id", "job_id"],
        unique=True,
        postgresql_where=sa.text(f"status = 'CANJEADO' AND {ALIVE}"),
        if_not_exists=True,
    )
    _secure(t)


def upgrade() -> None:
    op.execute(LOCK_TIMEOUT)
    _guard_new_slugs()
    for valor in JOB_EVENT_TYPE_ADDED:
        op.execute(f"ALTER TYPE job_event_type ADD VALUE IF NOT EXISTS '{valor}'")
    for name, values in ENUMS.items():
        postgresql.ENUM(*values, name=name).create(op.get_bind(), checkfirst=True)
    _extend_jobs()
    _create_promos()
    _create_versions()
    _create_periods()
    _create_cards()
    _create_entries()
    _create_rewards()


def downgrade() -> None:
    op.execute(LOCK_TIMEOUT)
    # `NO FORCE` para que el chequeo vea todas las filas sin tenant en contexto.
    checked = [t for t in ("jobs", REWARDS) if _has_table(t)]
    for table in checked:
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    bind = op.get_bind()
    rewards = 0
    if _has_table(REWARDS):
        rewards = int(bind.scalar(sa.text(f"SELECT count(*) FROM {REWARDS} WHERE {ALIVE}")) or 0)
    jobs = int(
        bind.scalar(
            sa.text(
                "SELECT count(*) FROM jobs j WHERE "
                "coalesce((to_jsonb(j)->>'reward_discount_cents')::bigint, 0) > 0"
            )
        )
        or 0
    )
    if rewards or jobs:
        raise RuntimeError(
            f"downgrade 0016: se perderian premios ({rewards} premios vivos, {jobs} trabajos con "
            "premio aplicado). Anularlos a mano y reintentar."
        )
    for statement in drop_append_only_trigger(ENTRIES):
        if _has_table(ENTRIES):
            op.execute(statement)
    for table in reversed(NEW_TABLES):
        op.drop_table(table, if_exists=True)
    for name in ENUMS:
        op.execute(f"DROP TYPE IF EXISTS {name}")
    op.execute(f"ALTER TABLE jobs DROP CONSTRAINT IF EXISTS {TOTAL_CHECK}")
    op.execute("ALTER TABLE jobs DROP CONSTRAINT IF EXISTS ck_jobs_premio_no_negativo")
    op.execute("ALTER TABLE jobs DROP COLUMN IF EXISTS reward_discount_cents")
    op.execute(f"ALTER TABLE jobs ADD CONSTRAINT {TOTAL_CHECK} {TOTAL_CHECK_OLD}")
    op.execute("ALTER TABLE jobs FORCE ROW LEVEL SECURITY")
    # Los valores de `job_event_type` quedan en el tipo: Postgres no puede quitarlos.
