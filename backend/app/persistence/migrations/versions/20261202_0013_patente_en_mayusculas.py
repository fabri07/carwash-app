"""La patente se guarda en mayúsculas (hallazgo del checkpoint de F7).

Revision ID: 0013_patente_en_mayusculas
Revises: 0012_caja_f7
Create Date: 2026-12-02

Por qué: `vehicles.plate` se guardaba como la escribió quien la cargó (`qa001tt`) y solo la pantalla
de Clientes la pasaba a mayúsculas al mostrarla; la agenda, la operación y la caja mostraban el
valor crudo. La identidad no estaba en riesgo (la deduplicación usa `plate_normalized`, que ya
era mayúscula), pero el mismo auto se veía de dos maneras. Desde esta versión el servicio guarda
`plate` en mayúsculas y esta migración pasa a mayúsculas las que ya estaban cargadas.

Solo cambia la capitalización: no toca `plate_normalized`, así que no puede crear una colisión del
índice único. Los separadores que escribió la persona se conservan.

Idempotente (A6): `WHERE plate <> upper(plate)` no toca lo que ya está en mayúsculas.
`NO FORCE` mientras corre el relleno, porque con `FORCE ROW LEVEL SECURITY` y sin tenant en
contexto el dueño de la migración no ve ninguna fila (como 0007 a 0010).

**Downgrade:** no-op. La capitalización original no se puede reconstruir y no importa: ambas
versiones del código leen mayúsculas sin problema.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0013_patente_en_mayusculas"
down_revision: str | None = "0012_caja_f7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    """Pasa a mayúsculas las patentes ya cargadas."""
    op.execute(LOCK_TIMEOUT)
    op.execute("ALTER TABLE vehicles NO FORCE ROW LEVEL SECURITY")
    op.execute("UPDATE vehicles SET plate = upper(plate) WHERE plate <> upper(plate)")
    op.execute("ALTER TABLE vehicles FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    """No-op: la capitalización original no se reconstruye ni hace falta."""
