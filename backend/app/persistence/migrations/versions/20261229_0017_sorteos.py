"""Sorteos de la F7C: `raffles` y `raffle_entries`.

Revision ID: 0017_sorteos
Revises: 0016_fidelidad_f7c
Create Date: 2026-12-29

Por qué (FASE-7C-CONTRATO §1.5): sortear un premio entre los que más vinieron. Las dos tablas van
con RLS forzado; `raffle_entries` es append-only. Idempotente. **La bajada corta** si hay sorteos
ya hechos: perdería la constancia de quién participó y quién ganó. Sin relleno de datos.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.persistence.db.rls import (
    append_only_trigger,
    drop_append_only_trigger,
    enable_rls,
    grant_app_role,
    grant_app_role_append_only,
)

revision: str = "0017_sorteos"
down_revision: str | None = "0016_fidelidad_f7c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '5s'"
VOID_REASONS = ("ERROR_DE_CARGA", "PEDIDO_DEL_USUARIO", "DESACTIVADO")
REWARD_KINDS = ("SERVICIO_GRATIS", "PORCENTAJE", "MONTO", "TEXTO")
RAFFLES = "raffles"
ENTRIES = "raffle_entries"
REWARD_VALUE_SQL = (
    "(reward_kind <> 'PORCENTAJE' OR coalesce(reward_value, 0) BETWEEN 1 AND 10000) "
    "AND (reward_kind <> 'MONTO' OR coalesce(reward_value, 0) > 0) "
    "AND (reward_kind <> 'SERVICIO_GRATIS' OR reward_service_id IS NOT NULL) "
    "AND (reward_kind <> 'TEXTO' OR reward_text IS NOT NULL)"
)


def _uuid(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.UUID(), nullable=nullable)


def _now(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _common(table: str) -> list:
    return [
        _uuid("id"),
        _uuid("tenant_id"),
        sa.PrimaryKeyConstraint("id", name=f"pk_{table}"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=f"fk_{table}_tenant_id_tenants", ondelete="RESTRICT"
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


def _indexes(table: str, *columns: str) -> None:
    op.create_index(f"ix_{table}_tenant_id", table, ["tenant_id"], if_not_exists=True)
    for column in columns:
        op.create_index(
            f"ix_{table}_tenant_id_{column}", table, ["tenant_id", column], if_not_exists=True
        )


def upgrade() -> None:
    op.execute(LOCK_TIMEOUT)
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(RAFFLES):
        op.create_table(
            RAFFLES,
            *_common(RAFFLES),
            _now("created_at"),
            _now("updated_at"),
            sa.Column("voided_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "void_reason",
                postgresql.ENUM(*VOID_REASONS, name="void_reason", create_type=False),
                nullable=True,
            ),
            sa.Column("name", sa.Text(), nullable=False),
            sa.Column("date_from", sa.Date(), nullable=False),
            sa.Column("date_to", sa.Date(), nullable=False),
            sa.Column("min_visits", sa.Integer(), nullable=False),
            sa.Column("reward_days", sa.Integer(), nullable=True),
            sa.Column(
                "reward_kind",
                postgresql.ENUM(*REWARD_KINDS, name="reward_kind", create_type=False),
                nullable=False,
            ),
            sa.Column("reward_value", sa.BigInteger(), nullable=True),
            _uuid("reward_service_id", nullable=True),
            sa.Column("reward_text", sa.Text(), nullable=True),
            sa.Column("drawn_at", sa.DateTime(timezone=True), nullable=True),
            _uuid("winner_customer_id", nullable=True),
            _uuid("reward_id", nullable=True),
            _uuid("actor_user_id"),
            _fk(RAFFLES, "reward_service_id", "services"),
            _fk(RAFFLES, "winner_customer_id", "customers"),
            _fk(RAFFLES, "reward_id", "rewards"),
            _fk(RAFFLES, "actor_user_id", "users"),
            _check(RAFFLES, "void_coherente", "(voided_at IS NULL) = (void_reason IS NULL)"),
            _check(RAFFLES, "nombre_largo", "length(name) BETWEEN 1 AND 60"),
            _check(RAFFLES, "periodo_ordenado", "date_from <= date_to"),
            _check(RAFFLES, "visitas_positivas", "min_visits > 0"),
            _check(RAFFLES, "vence_premio_positivo", "reward_days IS NULL OR reward_days > 0"),
            _check(RAFFLES, "premio_coherente", REWARD_VALUE_SQL),
            _check(
                RAFFLES,
                "sorteo_coherente",
                "(drawn_at IS NULL) = (winner_customer_id IS NULL) "
                "AND (drawn_at IS NULL) = (reward_id IS NULL)",
            ),
        )
    _indexes(RAFFLES, "reward_service_id", "winner_customer_id", "reward_id", "actor_user_id")
    for statement in [*enable_rls(RAFFLES), *grant_app_role([RAFFLES])]:
        op.execute(statement)

    if not inspector.has_table(ENTRIES):
        op.create_table(
            ENTRIES,
            *_common(ENTRIES),
            _uuid("raffle_id"),
            _uuid("customer_id"),
            sa.Column("visits", sa.Integer(), nullable=False),
            _now("created_at"),
            sa.UniqueConstraint(
                "tenant_id",
                "raffle_id",
                "customer_id",
                name=f"uq_{ENTRIES}_tenant_id_raffle_id_customer_id",
            ),
            _fk(ENTRIES, "raffle_id", RAFFLES),
            _fk(ENTRIES, "customer_id", "customers"),
            _check(ENTRIES, "visitas_positivas", "visits > 0"),
        )
    _indexes(ENTRIES, "raffle_id", "customer_id")
    for statement in [
        *enable_rls(ENTRIES),
        *grant_app_role_append_only([ENTRIES]),
        *append_only_trigger(ENTRIES),
    ]:
        op.execute(statement)


def downgrade() -> None:
    op.execute(LOCK_TIMEOUT)
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table(RAFFLES):
        # `NO FORCE` para que el chequeo vea todas las filas sin tenant en contexto.
        op.execute(f"ALTER TABLE {RAFFLES} NO FORCE ROW LEVEL SECURITY")
        drawn = int(
            op.get_bind().scalar(
                sa.text(f"SELECT count(*) FROM {RAFFLES} WHERE drawn_at IS NOT NULL")
            )
            or 0
        )
        if drawn:
            raise RuntimeError(
                f"downgrade 0017: se perdería la constancia de {drawn} sorteos ya hechos."
            )
    if inspector.has_table(ENTRIES):
        for statement in drop_append_only_trigger(ENTRIES):
            op.execute(statement)
    op.drop_table(ENTRIES, if_exists=True)
    op.drop_table(RAFFLES, if_exists=True)
