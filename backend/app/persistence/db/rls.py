"""SQL de Row Level Security y de la búsqueda de identidad — ADR-0002. Lo usan las migraciones.

Vive acá y no inline en cada migración para que la forma de la política sea UNA:
`ENABLE` + `FORCE` + `USING` **y** `WITH CHECK`, las dos con la misma expresión y
sin excepciones. Referencia de lo que no se hace: Véktor
`…/versions/20260401_0001_security_fase0_rls_pending_actions_cipher.py:114,121-122`,
que crea `USING` sin `WITH CHECK` y usa `current_setting(...)::uuid` sin `NULLIF`.

`NULLIF(..., '')`: después de un `SET LOCAL` la conexión conserva el parámetro
definido con valor `''` al terminar la transacción, y `''::uuid` revienta. Con
`NULLIF` el "sin contexto" es `NULL` y la política no deja pasar ninguna fila:
falla cerrado, no con un error.

Login sin excepción en la política (BUG-1/M4)
---------------------------------------------
El login busca un usuario por email antes de conocer su tenant. Una versión
anterior abría para eso una "ventana" (un parámetro de sesión) en el `USING` de
`users`: era un GUC que cualquier sesión de `carwash_app` podía activar, y combinado
con un tenant en contexto permitía mudar un usuario ajeno al tenant propio. Se
eliminó. Ahora la búsqueda es la función `auth_lookup_user(email)`:

- `SECURITY DEFINER`, dueña el rol que corre las migraciones (`carwash_owner`), con
  `search_path` fijo y `REVOKE ALL FROM PUBLIC` + `GRANT EXECUTE` a `carwash_app`;
- devuelve solo `id, tenant_id, password_hash, token_version, role` de UNA fila;
- el rol de runtime sigue sin poder leer `users` sin tenant: la política de
  `users` es exactamente la misma que la de cualquier otra tabla.

Como la tabla tiene `FORCE ROW LEVEL SECURITY`, el dueño también pasa por RLS, así
que la función necesita que el dueño pueda LEER `users`: se le da una política
`FOR SELECT TO <dueño>`. No alcanza al rol de runtime (no es miembro del dueño; el
arranque lo verifica, H4) y no habilita escribir. El dueño ya puede, por ser dueño,
desactivar RLS de sus tablas: esa política no le da nada que no tenga.
"""

TENANT_SETTING_EXPR = "NULLIF(current_setting('app.tenant_id', TRUE), '')::uuid"

#: Rol de runtime: no dueño, sin BYPASSRLS. Lo crea `deploy`.
APP_ROLE = "carwash_app"

AUTH_LOOKUP_FUNCTION = "auth_lookup_user"


def policy_name(table: str) -> str:
    return f"{table}_tenant_isolation"


def owner_lookup_policy_name(table: str) -> str:
    return f"{table}_owner_auth_lookup"


def enable_rls(table: str, *, column: str = "tenant_id") -> list[str]:
    """Aísla `table` por tenant. `column="id"` para la tabla `tenants` (L3)."""
    condition = f"{column} = {TENANT_SETTING_EXPR}"
    return [
        f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY",
        f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY",
        # DROP + CREATE: idempotente, y re-aplicar deja la política en su forma canónica.
        f"DROP POLICY IF EXISTS {policy_name(table)} ON {table}",
        f"CREATE POLICY {policy_name(table)} ON {table} "
        f"USING ({condition}) WITH CHECK ({condition})",
    ]


def disable_rls(table: str) -> list[str]:
    return [
        f"DROP POLICY IF EXISTS {owner_lookup_policy_name(table)} ON {table}",
        f"DROP POLICY IF EXISTS {policy_name(table)} ON {table}",
        f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY",
        f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY",
    ]


def create_auth_lookup() -> list[str]:
    """Función de búsqueda de identidad para el login. Ver docstring del módulo."""
    fn = AUTH_LOOKUP_FUNCTION
    return [
        f"DROP POLICY IF EXISTS {owner_lookup_policy_name('users')} ON users",
        f"CREATE POLICY {owner_lookup_policy_name('users')} ON users "
        "FOR SELECT TO CURRENT_USER USING (true)",
        # Re-aplicar 0001 sobre un esquema ya en 0004 (stamp atrasado) encuentra la versión
        # con `p_identifier`, y `CREATE OR REPLACE` no puede renombrar el parámetro.
        f"DROP FUNCTION IF EXISTS {fn}(text)",
        f"""
        CREATE OR REPLACE FUNCTION {fn}(p_email text)
        RETURNS TABLE (
            id uuid, tenant_id uuid, password_hash text, token_version integer, role public.role
        )
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $fn$
            SELECT u.id, u.tenant_id, u.password_hash, u.token_version, u.role
            FROM public.users AS u
            WHERE u.email = lower(p_email) AND u.voided_at IS NULL
            LIMIT 1
        $fn$
        """,
        f"REVOKE ALL ON FUNCTION {fn}(text) FROM PUBLIC",
        _if_app_role(f"GRANT EXECUTE ON FUNCTION {fn}(text) TO {APP_ROLE}"),
    ]


def create_auth_lookup_by_identifier() -> list[str]:
    """F4 (FASE-4-CONTRATO §3.1): la misma función, ahora por email **o** usuario.

    Un solo campo `identifier` en el login: el dueño entra con email y el empleado con
    usuario (D4-3). No chocan: `username` nunca contiene `@`. Mismas columnas devueltas,
    mismos permisos. Es una función nueva y no un cambio a `create_auth_lookup`, que la
    migración 0001 sigue usando tal cual (la tabla de 0001 no tiene `username`).

    `DROP` antes de `CREATE`: Postgres no deja renombrar el parámetro con
    `CREATE OR REPLACE`.
    """
    fn = AUTH_LOOKUP_FUNCTION
    return [
        f"DROP POLICY IF EXISTS {owner_lookup_policy_name('users')} ON users",
        f"CREATE POLICY {owner_lookup_policy_name('users')} ON users "
        "FOR SELECT TO CURRENT_USER USING (true)",
        f"DROP FUNCTION IF EXISTS {fn}(text)",
        f"""
        CREATE FUNCTION {fn}(p_identifier text)
        RETURNS TABLE (
            id uuid, tenant_id uuid, password_hash text, token_version integer, role public.role
        )
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $fn$
            SELECT u.id, u.tenant_id, u.password_hash, u.token_version, u.role
            FROM public.users AS u
            WHERE (u.email = lower(p_identifier) OR u.username = lower(p_identifier))
              AND u.voided_at IS NULL
            LIMIT 1
        $fn$
        """,
        f"REVOKE ALL ON FUNCTION {fn}(text) FROM PUBLIC",
        _if_app_role(f"GRANT EXECUTE ON FUNCTION {fn}(text) TO {APP_ROLE}"),
    ]


PUBLIC_TENANT_LOOKUP_FUNCTION = "public_tenant_by_slug"
#: Lo que lee la función del turnero: el negocio y su configuración (alta terminada).
PUBLIC_LOOKUP_TABLES = ("tenants", "tenant_settings")


def public_lookup_policy_name(table: str) -> str:
    return f"{table}_owner_public_lookup"


def create_public_tenant_lookup() -> list[str]:
    """F5 (FASE-5-CONTRATO §3.7, Z7): el tenant de una URL pública `/<slug>`, sin sesión.

    Mismo patrón que `auth_lookup_user`: `SECURITY DEFINER`, dueña el rol de las migraciones,
    `search_path` fijo, `EXECUTE` solo para el runtime. Devuelve **solo el `id`** del negocio vivo
    con ese slug y el alta terminada; si no, `NULL` (Z8: inexistente y a medio configurar son lo
    mismo). Como `tenants` y `tenant_settings` tienen `FORCE ROW LEVEL SECURITY`, el dueño necesita
    una política `FOR SELECT` propia para leerlas desde la función; no alcanza al runtime.
    """
    fn = PUBLIC_TENANT_LOOKUP_FUNCTION
    policies = [
        statement
        for table in PUBLIC_LOOKUP_TABLES
        for statement in (
            f"DROP POLICY IF EXISTS {public_lookup_policy_name(table)} ON {table}",
            f"CREATE POLICY {public_lookup_policy_name(table)} ON {table} "
            "FOR SELECT TO CURRENT_USER USING (true)",
        )
    ]
    return [
        *policies,
        f"""
        CREATE OR REPLACE FUNCTION {fn}(p_slug text)
        RETURNS uuid
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $fn$
            SELECT t.id
            FROM public.tenants AS t
            JOIN public.tenant_settings AS s ON s.tenant_id = t.id
            WHERE t.slug = lower(p_slug)
              AND t.voided_at IS NULL
              AND s.onboarding_completed_at IS NOT NULL
            LIMIT 1
        $fn$
        """,
        f"REVOKE ALL ON FUNCTION {fn}(text) FROM PUBLIC",
        _if_app_role(f"GRANT EXECUTE ON FUNCTION {fn}(text) TO {APP_ROLE}"),
    ]


def drop_public_tenant_lookup() -> list[str]:
    return [
        f"DROP FUNCTION IF EXISTS {PUBLIC_TENANT_LOOKUP_FUNCTION}(text)",
        *(
            f"DROP POLICY IF EXISTS {public_lookup_policy_name(table)} ON {table}"
            for table in PUBLIC_LOOKUP_TABLES
        ),
    ]


WHATSAPP_TENANT_FUNCTION = "whatsapp_tenant_by_waba"
NOTIFICATION_TENANTS_FUNCTION = "notification_pending_tenants"
#: `(tabla, política)`: la lectura del dueño que usa cada función de la F7C.
WHATSAPP_LOOKUP_POLICIES = (
    ("whatsapp_accounts", "whatsapp_accounts_owner_webhook_lookup"),
    ("notifications", "notifications_owner_worker_lookup"),
)


def create_whatsapp_lookups() -> list[str]:
    """F7C (FASE-7C-CONTRATO §5): el webhook y el worker no tienen sesión. Mismo patrón que
    `public_tenant_by_slug`: `SECURITY DEFINER` que devuelve **solo ids de negocio**.

    `notification_pending_tenants` incluye a los que solo tienen filas `ENVIANDO` hace más de 10
    minutos: hay que ir a marcarlas `INCIERTO`.
    """
    policies = [
        statement
        for table, policy in WHATSAPP_LOOKUP_POLICIES
        for statement in (
            f"DROP POLICY IF EXISTS {policy} ON {table}",
            f"CREATE POLICY {policy} ON {table} FOR SELECT TO CURRENT_USER USING (true)",
        )
    ]
    by_waba = WHATSAPP_TENANT_FUNCTION
    pending = NOTIFICATION_TENANTS_FUNCTION
    return [
        *policies,
        f"""
        CREATE OR REPLACE FUNCTION {by_waba}(p_waba_id text)
        RETURNS uuid
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $fn$
            SELECT a.tenant_id FROM public.whatsapp_accounts AS a
            WHERE a.waba_id = p_waba_id AND a.voided_at IS NULL
            LIMIT 1
        $fn$
        """,
        f"""
        CREATE OR REPLACE FUNCTION {pending}(p_now timestamptz)
        RETURNS SETOF uuid
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $fn$
            SELECT DISTINCT n.tenant_id FROM public.notifications AS n
            WHERE n.voided_at IS NULL
              AND ((n.status = 'PENDIENTE' AND n.next_attempt_at <= p_now)
                OR (n.status = 'ENVIANDO' AND n.locked_at < p_now - interval '10 minutes'))
        $fn$
        """,
        f"REVOKE ALL ON FUNCTION {by_waba}(text) FROM PUBLIC",
        f"REVOKE ALL ON FUNCTION {pending}(timestamptz) FROM PUBLIC",
        _if_app_role(f"GRANT EXECUTE ON FUNCTION {by_waba}(text) TO {APP_ROLE}"),
        _if_app_role(f"GRANT EXECUTE ON FUNCTION {pending}(timestamptz) TO {APP_ROLE}"),
    ]


def drop_whatsapp_lookups() -> list[str]:
    return [
        f"DROP FUNCTION IF EXISTS {WHATSAPP_TENANT_FUNCTION}(text)",
        f"DROP FUNCTION IF EXISTS {NOTIFICATION_TENANTS_FUNCTION}(timestamptz)",
        *(
            f"DROP POLICY IF EXISTS {policy} ON {table}"
            for table, policy in WHATSAPP_LOOKUP_POLICIES
        ),
    ]


def drop_auth_lookup() -> list[str]:
    return [
        f"DROP FUNCTION IF EXISTS {AUTH_LOOKUP_FUNCTION}(text)",
        f"DROP POLICY IF EXISTS {owner_lookup_policy_name('users')} ON users",
    ]


def _if_app_role(statement: str) -> str:
    """Ejecuta `statement` solo si el rol de runtime existe (en CI/local puede no existir)."""
    return (
        "DO $$ BEGIN "
        f"IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN "
        f"{statement}; "
        "END IF; END $$"
    )


def grant_app_role(tables: list[str]) -> list[str]:
    """Permisos del rol de runtime. Sin DELETE: anular (ADR-0003) es la única baja."""
    joined = ", ".join(tables)
    return [
        _if_app_role(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}"),
        _if_app_role(f"GRANT SELECT, INSERT, UPDATE ON {joined} TO {APP_ROLE}"),
    ]


def grant_app_role_append_only(tables: list[str]) -> list[str]:
    """Tablas append-only (FASE-3-CONTRATO X8): el runtime solo lee e inserta.

    Primero se REVOCA todo lo demás: re-aplicar la migración deja el permiso en su forma
    canónica aunque alguien lo haya ampliado a mano. El trigger `<tabla>_append_only`
    cubre además al dueño, que por serlo no pasa por los GRANT.
    """
    joined = ", ".join(tables)
    return [
        _if_app_role(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}"),
        _if_app_role(f"REVOKE UPDATE, DELETE, TRUNCATE ON {joined} FROM {APP_ROLE}"),
        _if_app_role(f"GRANT SELECT, INSERT ON {joined} TO {APP_ROLE}"),
    ]


def append_only_trigger(table: str) -> list[str]:
    """Trigger `BEFORE UPDATE OR DELETE` que rechaza toda modificación, aun del dueño (X8).

    `TRUNCATE` no dispara triggers de fila: queda para limpiar bases de test y solo lo puede
    hacer el dueño (el runtime no tiene el permiso).
    """
    fn = f"{table}_append_only"
    return [
        f"""
        CREATE OR REPLACE FUNCTION {fn}() RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = pg_catalog
        AS $fn$
        BEGIN
            RAISE EXCEPTION '{table} es append-only: % no está permitido', TG_OP
                USING HINT = 'una corrección es un evento nuevo, nunca un UPDATE';
        END
        $fn$
        """,
        f"DROP TRIGGER IF EXISTS {fn} ON {table}",
        f"CREATE TRIGGER {fn} BEFORE UPDATE OR DELETE ON {table} "
        f"FOR EACH ROW EXECUTE FUNCTION {fn}()",
    ]


def drop_append_only_trigger(table: str) -> list[str]:
    fn = f"{table}_append_only"
    return [f"DROP TRIGGER IF EXISTS {fn} ON {table}", f"DROP FUNCTION IF EXISTS {fn}()"]


def grant_alembic_version_read() -> list[str]:
    """SOLO lectura de `alembic_version` para el rol de runtime.

    `/ready` compara la revisión aplicada contra el head del código, y lo hace con el
    engine de runtime (`carwash_app`). `create_roles.sh` no da privilegios por default
    justamente para que ese rol no llegue a `alembic_version` ni a ninguna tabla
    futura sin revisión, así que sin este GRANT el `SELECT` tira
    `InsufficientPrivilege`, `/ready` queda en 503 para siempre y el smoke deja TODOS
    los deploys en rojo — con el mensaje equivocado, además, culpando al Pre-Deploy
    Command. Verificado contra PostgreSQL 18.6 el 2026-09-21.

    Es un SELECT sobre una tabla de una fila y una columna, sin datos de ningún
    lavadero: no toca el aislamiento. Sigue sin haber INSERT/UPDATE/DELETE — el rol de
    runtime no puede mentir sobre la revisión aplicada, solo leerla.
    """
    return [_if_app_role(f"GRANT SELECT ON TABLE alembic_version TO {APP_ROLE}")]


def revoke_alembic_version_read() -> list[str]:
    return [_if_app_role(f"REVOKE SELECT ON TABLE alembic_version FROM {APP_ROLE}")]
