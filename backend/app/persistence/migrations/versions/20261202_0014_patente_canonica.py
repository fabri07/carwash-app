"""`vehicles.plate` guarda la patente canónica, sin espacios ni guiones (hallazgo del T4 de F7).

Revision ID: 0014_patente_canonica
Revises: 0013_patente_en_mayusculas
Create Date: 2026-12-02

Por qué: el servicio guardaba en `plate` lo que se tipeó pasado a mayúsculas (`ZZ 007-ZZ`), aunque
la ayuda del formulario dice «Sin espacios ni guiones». La identidad no estaba en riesgo (el índice
único y la búsqueda usan `plate_normalized`, así que `ZZ 007-ZZ` y `ZZ007ZZ` nunca podían convivir),
pero el mismo auto se mostraba con formatos distintos. Desde esta versión el servicio guarda en
`plate` el mismo valor que `plate_normalized`, y esta migración iguala las ya cargadas.

No toca `plate_normalized`, así que no puede crear una colisión del índice único. Las filas sin
patente (`plate_normalized IS NULL`) quedan como están.

Idempotente (A6): `WHERE plate IS DISTINCT FROM plate_normalized` no toca lo que ya coincide.
`NO FORCE` mientras corre el relleno, porque con `FORCE ROW LEVEL SECURITY` y sin tenant en
contexto el dueño de la migración no ve ninguna fila (como 0007 a 0010 y 0013).

**Downgrade:** no-op. Los separadores que tipeó la persona no se reconstruyen ni hacen falta.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0014_patente_canonica"
down_revision: str | None = "0013_patente_en_mayusculas"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    """Iguala `plate` a `plate_normalized` en las filas que tienen patente."""
    op.execute(LOCK_TIMEOUT)
    op.execute("ALTER TABLE vehicles NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "UPDATE vehicles SET plate = plate_normalized "
        "WHERE plate_normalized IS NOT NULL AND plate IS DISTINCT FROM plate_normalized"
    )
    op.execute("ALTER TABLE vehicles FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    """No-op: los separadores originales no se reconstruyen ni hacen falta."""
