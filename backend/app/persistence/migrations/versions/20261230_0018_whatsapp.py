"""WhatsApp de la F7C: cuenta del negocio, permisos y cola de avisos.

Revision ID: 0018_whatsapp
Revises: 0017_sorteos
Create Date: 2026-12-30

Por qué (FASE-7C-CONTRATO §5 y enmienda 2026-12-30): avisar la tarjeta y los premios. Las tres
tablas van con RLS forzado; `customer_consents` es append-only. El webhook y el worker no tienen
sesión: dos funciones `SECURITY DEFINER` les dan **solo ids de negocio**. Guarda de slugs:
`privacidad` pasa a ser una ruta del front (patrón de la 0010). Idempotente. **La bajada corta**
si hay consentimientos: es la constancia de quién aceptó que le escriban. Sin relleno de datos.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.persistence.db.rls import (
    append_only_trigger,
    create_whatsapp_lookups,
    drop_append_only_trigger,
    drop_whatsapp_lookups,
    enable_rls,
    grant_app_role,
    grant_app_role_append_only,
)

revision: str = "0018_whatsapp"
down_revision: str | None = "0017_sorteos"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '5s'"
ALIVE = "voided_at IS NULL"
NEW_RESERVED_SLUGS = ("privacidad",)
VOID_REASONS = ("ERROR_DE_CARGA", "PEDIDO_DEL_USUARIO", "DESACTIVADO")
ENUMS: dict[str, tuple[str, ...]] = {
    "consent_source": ("TURNERO", "RECEPCION", "FICHA", "BAJA"),
    "notification_kind": ("TARJETA", "PREMIO"),
    "notification_status": (
        "PENDIENTE",
        "ENVIANDO",
        "ENVIADO",
        "ENTREGADO",
        "FALLIDO",
        "INCIERTO",
        "CANCELADO",
    ),
}
ACCOUNTS = "whatsapp_accounts"
CONSENTS = "customer_consents"
NOTIFICATIONS = "notifications"


def _enum(name: str) -> postgresql.ENUM:
    return postgresql.ENUM(*ENUMS[name], name=name, create_type=False)


def _uuid(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.UUID(), nullable=nullable)


def _text(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.Text(), nullable=nullable)


def _when(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=True)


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


def _voidable(table: str) -> list:
    return [
        _now("created_at"),
        _now("updated_at"),
        _when("voided_at"),
        sa.Column(
            "void_reason",
            postgresql.ENUM(*VOID_REASONS, name="void_reason", create_type=False),
            nullable=True,
        ),
        _check(table, "void_coherente", "(voided_at IS NULL) = (void_reason IS NULL)"),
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
            "upgrade 0018: hay negocios vivos con un slug que ahora es una ruta de la app "
            f"({', '.join(taken)}). Cambiarles el slug a mano "
            "(UPDATE tenants SET slug = '<otro>' WHERE slug = '<reservado>') y reintentar."
        )


def upgrade() -> None:
    op.execute(LOCK_TIMEOUT)
    _guard_new_slugs()
    bind = op.get_bind()
    for name, values in ENUMS.items():
        postgresql.ENUM(*values, name=name).create(bind, checkfirst=True)
    inspector = sa.inspect(bind)

    if not inspector.has_table(ACCOUNTS):
        op.create_table(
            ACCOUNTS,
            *_common(ACCOUNTS),
            *_voidable(ACCOUNTS),
            _text("waba_id"),
            _text("phone_number_id"),
            _text("display_phone"),
            _text("verified_name"),
            _text("token_encrypted"),
            _when("token_expires_at"),
            _text("pin_encrypted", nullable=True),
            sa.Column("coexistence", sa.Boolean(), server_default=sa.text("false"), nullable=False),
            sa.Column(
                "templates", postgresql.JSONB(), server_default=sa.text("'{}'"), nullable=False
            ),
            _text("problem", nullable=True),
        )
    _indexes(ACCOUNTS)
    for column in ("tenant_id", "waba_id", "phone_number_id"):
        op.create_index(
            f"ux_{ACCOUNTS}_{column}",
            ACCOUNTS,
            [column],
            unique=True,
            postgresql_where=sa.text(ALIVE),
            if_not_exists=True,
        )
    for statement in [*enable_rls(ACCOUNTS), *grant_app_role([ACCOUNTS])]:
        op.execute(statement)

    if not inspector.has_table(CONSENTS):
        op.create_table(
            CONSENTS,
            *_common(CONSENTS),
            _uuid("customer_id"),
            sa.Column("granted", sa.Boolean(), nullable=False),
            _text("phone_e164"),
            sa.Column("source", _enum("consent_source"), nullable=False),
            _uuid("actor_user_id", nullable=True),
            _now("created_at"),
            _fk(CONSENTS, "customer_id", "customers"),
            _fk(CONSENTS, "actor_user_id", "users"),
        )
    _indexes(CONSENTS, "customer_id", "actor_user_id")
    for statement in [
        *enable_rls(CONSENTS),
        *grant_app_role_append_only([CONSENTS]),
        *append_only_trigger(CONSENTS),
    ]:
        op.execute(statement)

    if not inspector.has_table(NOTIFICATIONS):
        op.create_table(
            NOTIFICATIONS,
            *_common(NOTIFICATIONS),
            *_voidable(NOTIFICATIONS),
            _uuid("customer_id"),
            sa.Column("kind", _enum("notification_kind"), nullable=False),
            _uuid("card_id", nullable=True),
            _uuid("reward_id", nullable=True),
            sa.Column("status", _enum("notification_status"), nullable=False),
            sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
            _now("next_attempt_at"),
            _when("locked_at"),
            _text("meta_message_id", nullable=True),
            _text("last_error", nullable=True),
            sa.UniqueConstraint(
                "tenant_id",
                "reward_id",
                "kind",
                name=f"uq_{NOTIFICATIONS}_tenant_id_reward_id_kind",
            ),
            sa.UniqueConstraint(
                "tenant_id", "card_id", "kind", name=f"uq_{NOTIFICATIONS}_tenant_id_card_id_kind"
            ),
            _fk(NOTIFICATIONS, "customer_id", "customers"),
            _fk(NOTIFICATIONS, "card_id", "loyalty_cards"),
            _fk(NOTIFICATIONS, "reward_id", "rewards"),
            _check(
                NOTIFICATIONS, "tarjeta_coherente", "(kind = 'TARJETA') = (card_id IS NOT NULL)"
            ),
            _check(
                NOTIFICATIONS, "premio_coherente", "(kind = 'PREMIO') = (reward_id IS NOT NULL)"
            ),
            _check(NOTIFICATIONS, "intentos_no_negativos", "attempts >= 0"),
        )
    _indexes(NOTIFICATIONS, "customer_id", "card_id", "reward_id")
    op.create_index(
        "ix_notifications_status_next_attempt_at",
        NOTIFICATIONS,
        ["status", "next_attempt_at"],
        if_not_exists=True,
    )
    op.create_index(
        "ix_notifications_meta_message_id",
        NOTIFICATIONS,
        ["meta_message_id"],
        if_not_exists=True,
    )
    for statement in [*enable_rls(NOTIFICATIONS), *grant_app_role([NOTIFICATIONS])]:
        op.execute(statement)

    for statement in create_whatsapp_lookups():
        op.execute(statement)


def downgrade() -> None:
    op.execute(LOCK_TIMEOUT)
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table(CONSENTS):
        # `NO FORCE` para que el chequeo vea todas las filas sin tenant en contexto.
        op.execute(f"ALTER TABLE {CONSENTS} NO FORCE ROW LEVEL SECURITY")
        kept = int(op.get_bind().scalar(sa.text(f"SELECT count(*) FROM {CONSENTS}")) or 0)
        if kept:
            raise RuntimeError(f"downgrade 0018: se perderían {kept} consentimientos.")
        for statement in drop_append_only_trigger(CONSENTS):
            op.execute(statement)
    if inspector.has_table(ACCOUNTS) and inspector.has_table(NOTIFICATIONS):
        for statement in drop_whatsapp_lookups():
            op.execute(statement)
    for table in (NOTIFICATIONS, CONSENTS, ACCOUNTS):
        op.drop_table(table, if_exists=True)
    bind = op.get_bind()
    for name, values in ENUMS.items():
        postgresql.ENUM(*values, name=name).drop(bind, checkfirst=True)
