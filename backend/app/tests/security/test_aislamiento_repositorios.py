"""B8 (y B9 a nivel repositorio) · FASE-3-CONTRATO — los repositorios no cruzan lavaderos.

Escrito por el Tester-aislamiento de T3, que no escribió los repositorios. Corre sobre
**SQLite** (suite rápida): sin RLS, lo único que separa a A de B es el `WHERE tenant_id = …`
de cada consulta, la **tercera red**. Si un repositorio se olvida el filtro, acá se ve.

El test es genérico, por introspección de `app.persistence.repositories`:

- todo `BaseRepository` descubierto pasa por `get_by_id`, `get_for_update`, `list_by_tenant`
  (y su `total`) y `void` con ids de A pedidos por B;
- todo método **propio** de un repositorio que recibe `tenant_id` tiene que tener un caso en
  `CASOS_PROPIOS`; uno que no lo recibe tiene que estar en `EXENTOS` con el motivo. Un
  repositorio o un método nuevo sin cubrir hace fallar `test_todo_*` con su nombre.

Cada caso propio corre dos veces con los mismos argumentos de A: con el tenant A tiene que
encontrar algo (control: el caso no es trivialmente vacío) y con el tenant B, nada.

Datos: una fila por tabla de tenant con las recetas de `_poblar_dominio` (sintéticas).
"""

import importlib
import inspect
import pkgutil
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

import app.persistence.repositories as paquete_repos
from app.domain.enums import (
    BookingStatus,
    CancellationClassification,
    DepositStatus,
    JobStatus,
    PaymentKind,
)
from app.domain.void import VoidReason
from app.persistence.db.base import Base
from app.persistence.models.agenda import Booking
from app.persistence.models.job import Job
from app.persistence.models.money import CashClosing, Payment
from app.persistence.repositories.base import BaseRepository, Page
from app.tests.conftest import make_tenant
from app.tests.security._poblar_dominio import INICIO_TURNO, RECETAS, _Contexto, tablas_tenant

#: Un "ahora" posterior a todo hold sembrado: con el tenant correcto, vence el de A.
MUY_TARDE = datetime(2030, 1, 1, tzinfo=UTC)
#: Uno anterior a todo lo sembrado: los holds siguen vigentes y los "desde" lo abarcan todo.
MUY_TEMPRANO = datetime(2020, 1, 1, tzinfo=UTC)


# ── Descubrimiento ────────────────────────────────────────────────────────────


def _clases_de_repositorios() -> list[type[Any]]:
    """Toda clase `*Repository` definida en `app.persistence.repositories.*`."""
    clases: list[type[Any]] = []
    for info in pkgutil.iter_modules(paquete_repos.__path__):
        modulo = importlib.import_module(f"{paquete_repos.__name__}.{info.name}")
        for _, obj in inspect.getmembers(modulo, inspect.isclass):
            if obj.__module__ == modulo.__name__ and obj.__name__.endswith("Repository"):
                clases.append(obj)
    return sorted(clases, key=lambda c: c.__name__)


CLASES = _clases_de_repositorios()
REPOS_BASE: list[type[BaseRepository[Any]]] = [
    c for c in CLASES if issubclass(c, BaseRepository) and c is not BaseRepository
]
#: Repositorios que NO heredan de `BaseRepository` y que este archivo cubre a mano.
#: `JobEventRepository`: `job_events` es append-only, sin anulación (X8).
#: `DayRepository`: solo lecturas de la agenda del día (F6), sin modelo propio.
#: `CrmRepository`: consultas de clientes y vehículos (F7), agregados sin modelo propio.
#: `CashRepository`: consultas de la caja (F7), agregados sin modelo propio.
#: `EgressMovementRepository`: el movimiento de libro de cada egreso (F7B), por su origen.
REPOS_SIN_BASE_CUBIERTOS = {
    "JobEventRepository",
    "DayRepository",
    "CrmRepository",
    "CashRepository",
    "EgressMovementRepository",
}
#: Métodos del repositorio sin base que pasan por los tests genéricos de lectura.
GENERICOS_SIN_BASE = {("JobEventRepository", "get_by_id"), ("JobEventRepository", "list_by_tenant")}


async def _solo_de(filas: Any, id_de_a: uuid.UUID) -> list[Any]:
    return [x for x in await filas if x.id == id_de_a]


_DESDE = datetime(2000, 1, 1, tzinfo=UTC)
_HASTA = datetime(2100, 1, 1, tzinfo=UTC)

METODOS_BASE = {n for n, _ in inspect.getmembers(BaseRepository, inspect.isfunction)}


def _metodos_propios(cls: type[Any]) -> list[tuple[str, bool]]:
    """(nombre, recibe `tenant_id`) de los métodos públicos async que la clase define."""
    propios = []
    for nombre, fn in vars(cls).items():
        if nombre.startswith("_") or not inspect.iscoroutinefunction(fn):
            continue
        if issubclass(cls, BaseRepository) and nombre in METODOS_BASE:
            continue
        propios.append((nombre, "tenant_id" in inspect.signature(fn).parameters))
    return propios


# ── Siembra (SQLite, sin RLS) ─────────────────────────────────────────────────


@dataclass
class Lavadero:
    tenant_id: uuid.UUID
    ids: dict[str, uuid.UUID]
    #: Claves naturales de A: teléfono, patente, código de medio, claves de idempotencia.
    claves: dict[str, str]
    #: Pago de A sin job (seña antes de recibir): control de `lock_unlinked_for_booking`.
    pago_sin_job: uuid.UUID


async def _poblar_en_sesion(session: AsyncSession, tenant_id: uuid.UUID) -> Lavadero:
    """Lo mismo que `_poblar_dominio.poblar`, sobre la sesión del test (SQLite, rollback)."""
    ctx = _Contexto(tenant_id)
    for tabla in tablas_tenant():
        if tabla.name == "tenant_settings":
            # 1:1 con el tenant: `make_tenant` ya la creó (como `provision_tenant`).
            existente = await session.scalar(
                select(tabla.c.id).where(tabla.c.tenant_id == tenant_id)
            )
            if existente is not None:
                ctx.ids[tabla.name] = existente
                continue
        fila_id = uuid.uuid4()
        valores = {"id": fila_id, "tenant_id": tenant_id, **RECETAS[tabla.name](ctx)}
        await session.execute(insert(tabla).values(**valores))
        ctx.ids[tabla.name] = fila_id
    bookings = Base.metadata.tables["bookings"]
    await session.execute(
        update(bookings).where(bookings.c.id == ctx["bookings"]).values(quote_id=ctx["quotes"])
    )
    pagos = Base.metadata.tables["payments"]
    pago_sin_job = uuid.uuid4()
    await session.execute(
        insert(pagos).values(
            id=pago_sin_job,
            **{
                **RECETAS["payments"](ctx),
                "tenant_id": tenant_id,
                "job_id": None,
                "idempotency_key": f"sena-sin-job-{ctx.tag}",
                "legacy_id": None,
            },
        )
    )
    receta = {t: RECETAS[t](ctx) for t in RECETAS}
    claves = {
        "phone": receta["customers"]["phone_e164"],
        "plate": receta["vehicles"]["plate_normalized"],
        "code": receta["payment_methods"]["code"],
        "payment_key": receta["payments"]["idempotency_key"],
        "event_key": receta["job_events"]["idempotency_key"],
        "closing_key": receta["cash_closings"]["idempotency_key"],
        "expense_key": receta["expenses"]["idempotency_key"],
        "withdrawal_key": receta["withdrawals"]["idempotency_key"],
        "staff_payment_key": receta["staff_payments"]["idempotency_key"],
        "egress_key": f"salida-{ctx.tag}",
    }
    # F7B: el movimiento de libro del gasto sembrado (una `SALIDA` con su propio origen).
    movimientos = Base.metadata.tables["cash_movements"]
    egreso = uuid.uuid4()
    await session.execute(
        insert(movimientos).values(
            id=egreso,
            tenant_id=tenant_id,
            direction="SALIDA",
            kind="GASTO",
            amount_cents=receta["expenses"]["amount_cents"],
            payment_method_id=ctx["payment_methods"],
            expense_id=ctx["expenses"],
            occurred_at=INICIO_TURNO - timedelta(days=1),
            actor_user_id=ctx["users"],
            idempotency_key=claves["egress_key"],
        )
    )
    ctx.ids["egress_movement"] = egreso
    return Lavadero(tenant_id, dict(ctx.ids), claves, pago_sin_job)


@pytest_asyncio.fixture
async def dos(db_session: AsyncSession) -> tuple[Lavadero, Lavadero]:
    a = await make_tenant(db_session, "Lavadero A")
    b = await make_tenant(db_session, "Lavadero B")
    return await _poblar_en_sesion(db_session, a.id), await _poblar_en_sesion(db_session, b.id)


async def _filas_de(session: AsyncSession, tabla: str, tenant_id: uuid.UUID) -> set[uuid.UUID]:
    t = Base.metadata.tables[tabla]
    return set((await session.scalars(select(t.c.id).where(t.c.tenant_id == tenant_id))).all())


def _ids(resultado: Any) -> set[uuid.UUID]:
    if resultado is None:
        return set()
    if isinstance(resultado, Page):
        return {x.id for x in resultado.items}
    if isinstance(resultado, list):
        return {x.id for x in resultado}
    if isinstance(resultado, set):
        return set(resultado)
    if isinstance(resultado, dict):
        return {x.id for filas in resultado.values() for x in filas}
    return {resultado.id}


# ── Cobertura: nada queda afuera sin que se note ─────────────────────────────


def test_todo_repositorio_es_base_o_esta_cubierto_a_mano() -> None:
    sueltos = {c.__name__ for c in CLASES if not issubclass(c, BaseRepository)}
    assert sueltos == REPOS_SIN_BASE_CUBIERTOS, (
        f"repositorios que no heredan de BaseRepository y no tienen casos acá: "
        f"{sorted(sueltos - REPOS_SIN_BASE_CUBIERTOS)}"
    )
    assert len(REPOS_BASE) >= 18  # piso: si la introspección se rompe, no pasa en silencio


def test_todo_repositorio_tiene_una_fila_de_prueba() -> None:
    sin_receta = sorted(c.__name__ for c in REPOS_BASE if c.model.__tablename__ not in RECETAS)
    assert not sin_receta, f"repos cuyo modelo no tiene receta en _poblar_dominio: {sin_receta}"


# ── Métodos genéricos (BaseRepository) ───────────────────────────────────────


@pytest.mark.parametrize("repo_cls", REPOS_BASE, ids=lambda c: c.__name__)
async def test_get_by_id_de_un_id_ajeno_es_none(
    db_session: AsyncSession, dos: tuple[Lavadero, Lavadero], repo_cls: type[BaseRepository[Any]]
) -> None:
    a, b = dos
    repo = repo_cls(db_session)
    id_a = a.ids[repo_cls.model.__tablename__]
    assert (await repo.get_by_id(id_a, a.tenant_id)) is not None  # control
    assert await repo.get_by_id(id_a, b.tenant_id) is None
    assert await repo.get_by_id(id_a, b.tenant_id, include_voided=True) is None
    assert await repo.get_for_update(id_a, b.tenant_id) is None


@pytest.mark.parametrize("repo_cls", REPOS_BASE, ids=lambda c: c.__name__)
async def test_list_by_tenant_no_trae_ni_cuenta_filas_ajenas(
    db_session: AsyncSession, dos: tuple[Lavadero, Lavadero], repo_cls: type[BaseRepository[Any]]
) -> None:
    a, b = dos
    tabla = repo_cls.model.__tablename__
    de_a = await _filas_de(db_session, tabla, a.tenant_id)
    de_b = await _filas_de(db_session, tabla, b.tenant_id)
    assert de_a and de_b
    for include_voided in (False, True):
        page = await repo_cls(db_session).list_by_tenant(
            b.tenant_id, limit=1000, include_voided=include_voided
        )
        assert _ids(page) == de_b
        assert page.total == len(de_b)
        assert not _ids(page) & de_a


@pytest.mark.parametrize("repo_cls", REPOS_BASE, ids=lambda c: c.__name__)
async def test_void_de_un_id_ajeno_es_none_y_no_anula(
    db_session: AsyncSession, dos: tuple[Lavadero, Lavadero], repo_cls: type[BaseRepository[Any]]
) -> None:
    a, b = dos
    tabla = Base.metadata.tables[repo_cls.model.__tablename__]
    id_a = a.ids[tabla.name]
    assert await repo_cls(db_session).void(id_a, b.tenant_id, VoidReason.ERROR_DE_CARGA) is None
    voided = await db_session.scalar(select(tabla.c.voided_at).where(tabla.c.id == id_a))
    assert voided is None
    # Control positivo: con el tenant A, la misma llamada sí anula.
    assert await repo_cls(db_session).void(id_a, a.tenant_id, VoidReason.ERROR_DE_CARGA)
    voided = await db_session.scalar(select(tabla.c.voided_at).where(tabla.c.id == id_a))
    assert voided is not None


async def test_job_events_get_by_id_y_list_by_tenant_no_cruzan(
    db_session: AsyncSession, dos: tuple[Lavadero, Lavadero]
) -> None:
    from app.persistence.repositories.jobs import JobEventRepository  # noqa: PLC0415

    a, b = dos
    repo = JobEventRepository(db_session)
    assert await repo.get_by_id(a.ids["job_events"], a.tenant_id) is not None
    assert await repo.get_by_id(a.ids["job_events"], b.tenant_id) is None
    page = await repo.list_by_tenant(b.tenant_id, limit=1000)
    de_b = await _filas_de(db_session, "job_events", b.tenant_id)
    assert _ids(page) == de_b and page.total == len(de_b)


# ── Métodos propios ──────────────────────────────────────────────────────────

Caso = Callable[[Any, Lavadero, uuid.UUID], Awaitable[Any]]


async def _ocupa_el_horario(repo: Any, a: Lavadero, tenant_id: uuid.UUID) -> Any:
    """`slot_taken` con un turno sonda en el puesto y el horario del turno de A: devuelve el
    turno de A si lo ve ocupando (bool → fila, para compararlo como los demás casos)."""

    turno = await repo._session.get(Booking, a.ids["bookings"])
    sonda = Booking(
        id=uuid.uuid4(),
        resource_id=turno.resource_id,
        start_at=turno.start_at,
        end_at=turno.end_at,
    )
    return turno if await repo.slot_taken(sonda, tenant_id) else None


async def _cliente_con_historia(repo: Any, a: Lavadero, tenant_id: uuid.UUID) -> Any:
    """`list_other_for_customer` con el cliente de A y cualquier estado (adenda C2)."""
    from app.domain.enums import JobStatus  # noqa: PLC0415

    return await repo.list_other_for_customer(
        a.ids["customers"], frozenset(JobStatus), tenant_id, excluding=uuid.uuid4()
    )


async def _staff_de_a(repo: Any, a: Lavadero) -> uuid.UUID:
    """Un `STAFF` de A con el perfil sembrado (F4). La receta de `users` es el OWNER, sin
    perfil: los métodos de equipo necesitan un empleado. Se crea una sola vez por test."""
    if "staff" not in a.ids:
        users = Base.metadata.tables["users"]
        a.ids["staff"] = uuid.uuid4()
        await repo._session.execute(
            insert(users).values(
                id=a.ids["staff"],
                tenant_id=a.tenant_id,
                username=f"staff-{a.tenant_id.hex[:12]}",
                password_hash="no-es-un-hash",
                role="STAFF",
                permission_profile_id=a.ids["permission_profiles"],
            )
        )
    return a.ids["staff"]


async def _equipo_de_a(repo: Any, a: Lavadero, tenant_id: uuid.UUID) -> Any:
    """`list_staff`: con el tenant A lista al empleado de A; con B, nada (ni lo cuenta)."""
    await _staff_de_a(repo, a)
    page = await repo.list_staff(tenant_id, limit=50, offset=0)
    assert page.total == len(page.items)
    return page


async def _perfil_en_uso(repo: Any, a: Lavadero, tenant_id: uuid.UUID) -> Any:
    """`count_alive_staff` devuelve un número: se traduce a "encontró el perfil de A" si
    cuenta al empleado de A, para compararlo como los demás casos."""
    await _staff_de_a(repo, a)
    perfil = a.ids["permission_profiles"]
    n = await repo.count_alive_staff(perfil, tenant_id)
    return [SimpleNamespace(id=perfil)] if n else None


def _de_a(tabla: str, caso: "Caso") -> "Caso":
    """Un caso por ventana de tiempo, recortado a la fila de A de `tabla`: con el tenant B la
    consulta trae lo propio de B (mismo horario sembrado), y lo que importa es que no traiga la
    de A."""

    async def _caso(repo: Any, a: Lavadero, tenant_id: uuid.UUID) -> Any:
        return [x for x in await caso(repo, a, tenant_id) if x.id == a.ids[tabla]]

    return _caso


def _contado_tabla(tabla: str, caso: "Caso") -> "Caso":
    """Un caso que devuelve un número (los `count_*` de las incidencias y del tope D5-4): se
    traduce a "encontró la fila de A de `tabla`" si cuenta algo, como `_perfil_en_uso`."""

    async def _caso(repo: Any, a: Lavadero, tenant_id: uuid.UUID) -> Any:
        n = await caso(repo, a, tenant_id)
        return [SimpleNamespace(id=a.ids[tabla])] if n else None

    return _caso


async def _items(pagina: Awaitable[Page[Any]]) -> list[Any]:
    """Una `Page` como lista (y su `total` coherente con lo que trae)."""
    page = await pagina
    assert page.total == len(page.items)
    return page.items


async def _valores(dic: Awaitable[dict[Any, Any]]) -> list[Any]:
    return list((await dic).values())


async def _listas(dic: Awaitable[dict[Any, list[Any]]]) -> list[Any]:
    return [x for filas in (await dic).values() for x in filas]


async def _suma(dic: Awaitable[dict[Any, int]]) -> int:
    return sum((await dic).values())


def _conteo_sin_fuga(tabla: str, metodo: Callable[[Any, uuid.UUID], Awaitable[int]]) -> Caso:
    """Un conteo (PR 5.3): con el tenant A tiene que contar algo; con B no puede pasarse de las
    filas propias de B (las dos tienen la misma siembra). Si cuenta de más, "encontró" la de A."""

    async def _caso(repo: Any, a: Lavadero, tenant_id: uuid.UUID) -> Any:
        n = await metodo(repo, tenant_id)
        fila = [SimpleNamespace(id=a.ids[tabla])]
        if tenant_id == a.tenant_id:
            return fila if n else None
        propias = len(await _filas_de(repo._session, tabla, tenant_id))
        return fila if n > propias else None

    return _caso


async def _turno_por_codigo(repo: Any, a: Lavadero, tenant_id: uuid.UUID) -> Any:
    """`find_by_code` con el código del turno sembrado de A (el turnero público, 5.2)."""
    codigo = await repo._session.scalar(select(Booking.code).where(Booking.id == a.ids["bookings"]))
    return await repo.find_by_code(codigo, tenant_id)


async def _contado(n: Awaitable[int], id_: uuid.UUID) -> Any:
    """Un número que solo puede salir de las filas de A (los ids que se pasan son de A)."""
    return [SimpleNamespace(id=id_)] if await n else None


#: Cada caso recibe (repo, datos de A, tenant con el que se pregunta).
async def _propinas_del_job(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    await _vuelta_propina(repo, a)
    return await repo.list_tips_for_job(a.ids["jobs"], t)


# ── F7 · caja: las consultas agregadas ───────────────────────────────────────


async def _terminar_job_de_a(repo: Any, a: "Lavadero") -> None:
    """El job sembrado de A pasa a `FINALIZADO` (facturado y con saldo): control positivo."""
    await repo._session.execute(
        update(Job)
        .where(Job.id == a.ids["jobs"])
        .values(status=JobStatus.FINALIZADO, finished_at=INICIO_TURNO)
    )


# ── F7 · clientes y vehículos: las consultas agregadas ──────────────────────


async def _crm_buscar(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    # B tiene su propio cliente con el mismo patrón de nombre: se mira que no aparezca el de A.
    clientes, _ = await repo.search(
        t, name_words=["cliente"], e164=None, phone_digits=None, plate=None, limit=500, offset=0
    )
    return [c for c in clientes if c.id == a.ids["customers"]]


async def _crm_buscar_por_patente(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    clientes, _ = await repo.search(
        t,
        name_words=[],
        e164=None,
        phone_digits=None,
        plate=a.claves["plate"],
        limit=500,
        offset=0,
    )
    return [c for c in clientes if c.id == a.ids["customers"]]


async def _crm_buscar_las_dos(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    por_nombre = await _crm_buscar(repo, a, t)
    return por_nombre + await _crm_buscar_por_patente(repo, a, t)


async def _crm_listar(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    clientes, _ = await repo.list_all(t, limit=500, offset=0)
    return [c for c in clientes if c.id == a.ids["customers"]]


async def _crm_autos_del_cliente(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    por_cliente = await repo.vehicles_of(t, [a.ids["customers"]])
    return [v for lista in por_cliente.values() for v, _primario in lista]


async def _crm_estadisticas(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    await _terminar_job_de_a(repo, a)
    stats = await repo.stats(t, [a.ids["customers"]])
    cliente = a.ids["customers"]
    return [SimpleNamespace(id=cliente)] if cliente in stats and stats[cliente].debt_cents else []


async def _crm_historial(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    filas, _ = await repo.history(t, a.ids["customers"], limit=50, offset=0)
    return [f.job for f in filas]


async def _crm_ultimo_trabajo(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    fila = await repo.last_job_of_vehicle(t, a.ids["vehicles"])
    return [fila.job] if fila is not None else []


async def _crm_servicios(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    nombres = await repo.service_names(t, [a.ids["jobs"]])
    return [SimpleNamespace(id=a.ids["jobs"])] if nombres else []


async def _vuelta_propina(repo: Any, a: "Lavadero") -> None:
    """El pago sembrado de A pasa a propina (tiene job: pasa el CHECK)."""
    await repo._session.execute(
        update(Payment).where(Payment.id == a.ids["payments"]).values(kind=PaymentKind.PROPINA)
    )


def _solo_id(valor: Any, id_de_a: uuid.UUID) -> list[Any]:
    return [SimpleNamespace(id=id_de_a)] if valor else []


async def _caja_breakdown(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    filas = await repo.breakdown(t, _DESDE, _HASTA)
    return [
        SimpleNamespace(id=f.payment_method_id)
        for f in filas
        if f.payment_method_id == a.ids["payment_methods"]
    ]


async def _caja_movimientos(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    filas, _ = await repo.movements(
        t, _DESDE, _HASTA, payment_method_id=None, kind=None, limit=500, offset=0
    )
    return [m for m, _p, _l in filas if m.id == a.ids["cash_movements"]]


async def _caja_propinas(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    await _vuelta_propina(repo, a)
    filas = await repo.tip_rows(t, _DESDE, _HASTA, limit=500)
    return [p for p, _l in filas if p.id == a.ids["payments"]]


async def _caja_facturado(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    await _terminar_job_de_a(repo, a)
    _total, cuantos = await repo.invoiced(t, _DESDE, _HASTA)
    return _solo_id(cuantos, a.ids["jobs"])


async def _caja_deudas(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    await _terminar_job_de_a(repo, a)
    filas = await repo.debts(t, limit=500, offset=0)
    return [f.job for f in filas if f.job.id == a.ids["jobs"]]


async def _caja_deuda_total(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    await _terminar_job_de_a(repo, a)
    totales = await repo.debt_totals(t, _DESDE, _HASTA)
    return _solo_id(totales.count, a.ids["jobs"])


async def _caja_deudores(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    await _terminar_job_de_a(repo, a)
    # La mora empieza cuando el auto se retira.
    await repo._session.execute(
        update(Job).where(Job.id == a.ids["jobs"]).values(status=JobStatus.RETIRADO)
    )
    cliente = a.ids["customers"]
    return [SimpleNamespace(id=cliente)] if cliente in await repo.debtor_ids(t) else []


async def _caja_cierres_del_dia(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    filas = await repo.closings_of(t, INICIO_TURNO.date())
    return [c for c in filas if c.id == a.ids["cash_closings"]]


async def _caja_algun_cierre(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    """B también tiene su cierre sembrado: se anulan los de B para que cualquier `True` sea fuga."""
    if t != a.tenant_id:
        await repo._session.execute(
            update(CashClosing)
            .where(CashClosing.tenant_id == t)
            .values(voided_at=datetime.now(UTC), void_reason=VoidReason.ERROR_DE_CARGA)
        )
    return _solo_id(await repo.any_closing(t), a.ids["cash_closings"])


_DIA_DESDE = _DESDE.date()
_DIA_HASTA = _HASTA.date()


async def _anular_lo_de_b(repo: Any, a: "Lavadero", t: uuid.UUID, *tablas: str) -> None:
    """Los dos lavaderos siembran lo mismo: para que un total de B distinto de 0 sea una fuga y no
    su propio dato, se anulan las filas de B de esas tablas (como `_caja_algun_cierre`)."""
    if t == a.tenant_id:
        return
    for nombre in tablas:
        tabla = Base.metadata.tables[nombre]
        await repo._session.execute(
            update(tabla)
            .where(tabla.c.tenant_id == t)
            .values(voided_at=datetime.now(UTC), void_reason=VoidReason.ERROR_DE_CARGA.value)
        )


async def _costos_pagina(
    repo: Any, a: "Lavadero", t: uuid.UUID, tabla: str, **kw: Any
) -> list[Any]:
    filas, _total = await repo.page(t, limit=500, offset=0, **kw)
    return [x[0] for x in filas if x[0].id == a.ids[tabla]]


async def _gastos_pagina(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    return await _costos_pagina(
        repo, a, t, "expenses", day_from=_DIA_DESDE, day_to=_DIA_HASTA, category=None
    )


async def _gastos_total(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    await _anular_lo_de_b(repo, a, t, "expenses")
    total, _por_categoria = await repo.total(t, _DIA_DESDE, _DIA_HASTA)
    return _solo_id(total, a.ids["expenses"])


async def _gastos_categorias(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    await _anular_lo_de_b(repo, a, t, "expenses")
    filas, _total = await repo.categories(t, limit=500, offset=0)
    return _solo_id(filas, a.ids["expenses"])


async def _retiros_pagina(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    return await _costos_pagina(repo, a, t, "withdrawals", day_from=_DIA_DESDE, day_to=_DIA_HASTA)


async def _retiros_total(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    await _anular_lo_de_b(repo, a, t, "withdrawals")
    return _solo_id(await repo.total(t, _DIA_DESDE, _DIA_HASTA), a.ids["withdrawals"])


async def _personal_pagina(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    filas, _total = await repo.page(t, include_inactive=True, limit=500, offset=0)
    return [e for e in filas if e.id == a.ids["employees"]]


async def _pagos_pagina(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    return await _costos_pagina(
        repo, a, t, "staff_payments", employee_id=a.ids["employees"], status=None
    )


async def _pagos_pagado(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    await _anular_lo_de_b(repo, a, t, "staff_payments")
    return _solo_id(await repo.paid_total(t, _DESDE, _HASTA), a.ids["staff_payments"])


async def _pagos_repartido(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    await _anular_lo_de_b(repo, a, t, "staff_payments")
    return _solo_id(await repo.tips_distributed(t, _DESDE, _HASTA), a.ids["staff_payments"])


async def _pagos_pendientes(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    """El pago sembrado está `PAGADO`: el de A pasa a `PENDIENTE` para tener algo que encontrar."""
    if t == a.tenant_id:
        pagos = Base.metadata.tables["staff_payments"]
        await repo._session.execute(
            update(pagos)
            .where(pagos.c.id == a.ids["staff_payments"])
            .values(status="PENDIENTE", paid_at=None, payment_method_id=None)
        )
    return _solo_id(await repo.pending_total(t), a.ids["staff_payments"])


async def _pagos_reparto_comprometido(repo: Any, a: "Lavadero", t: uuid.UUID) -> list[Any]:
    await _anular_lo_de_b(repo, a, t, "staff_payments")
    comprometido = await repo.tip_shares_overlapping(t, _DIA_DESDE, _DIA_HASTA)
    return _solo_id(comprometido, a.ids["staff_payments"])


async def _fila(r: Any, t: uuid.UUID, id_: uuid.UUID) -> list[Any]:
    """`row_of` devuelve `(entidad, etiqueta)`: el caso mira la entidad."""
    found = await r.row_of(t, id_)
    return [] if found is None else [found[0]]


CASOS_PROPIOS: dict[tuple[str, str], Caso] = {
    ("BookingRepository", "lock_expired_holds"): lambda r, a, t: r.lock_expired_holds(
        a.ids["resources"], MUY_TARDE, t
    ),
    ("BookingRepository", "slot_taken"): _ocupa_el_horario,
    ("CancellationRepository", "find_by_booking"): lambda r, a, t: r.find_by_booking(
        a.ids["bookings"], t
    ),
    ("ServicePriceRepository", "find_for"): lambda r, a, t: r.find_for(
        a.ids["services"], a.ids["vehicle_sizes"], t
    ),
    ("ServicePriceRepository", "list_for_service"): lambda r, a, t: r.list_for_service(
        a.ids["services"], t
    ),
    ("ServicePriceRepository", "list_for_services"): lambda r, a, t: r.list_for_services(
        [a.ids["services"]], t
    ),
    ("PaymentMethodRepository", "find_by_code"): lambda r, a, t: r.find_by_code(
        a.claves["code"], t
    ),
    ("CustomerRepository", "find_by_phone"): lambda r, a, t: r.find_by_phone(a.claves["phone"], t),
    ("VehicleRepository", "find_by_plate"): lambda r, a, t: r.find_by_plate(a.claves["plate"], t),
    ("CustomerVehicleRepository", "find_active_link"): lambda r, a, t: r.find_active_link(
        a.ids["customers"], a.ids["vehicles"], t
    ),
    ("JobRepository", "find_by_booking"): lambda r, a, t: r.find_by_booking(a.ids["bookings"], t),
    ("JobRepository", "list_other_for_customer"): _cliente_con_historia,
    ("BookingItemRepository", "list_for_booking"): lambda r, a, t: r.list_for_booking(
        a.ids["bookings"], t
    ),
    ("JobItemRepository", "list_for_job"): lambda r, a, t: r.list_for_job(a.ids["jobs"], t),
    ("JobInspectionRepository", "find_by_job"): lambda r, a, t: r.find_by_job(a.ids["jobs"], t),
    # Listados del tenant: B tiene filas propias, se mira que no aparezca nada de A.
    ("DayRepository", "resources"): lambda r, a, t: _solo_de(r.resources(t), a.ids["resources"]),
    ("DayRepository", "jobs_of_day"): lambda r, a, t: _solo_de(
        r.jobs_of_day(t, _DESDE, _HASTA, limit=500), a.ids["jobs"]
    ),
    ("DayRepository", "bookings_of_day"): lambda r, a, t: _solo_de(
        r.bookings_of_day(t, _DESDE, _HASTA, list(BookingStatus), limit=500), a.ids["bookings"]
    ),
    ("DayRepository", "booking_ids_with_job"): lambda r, a, t: r.booking_ids_with_job(
        t, [a.ids["bookings"]]
    ),
    ("DayRepository", "job_items"): lambda r, a, t: r.job_items(t, [a.ids["jobs"]]),
    ("DayRepository", "job_payments"): lambda r, a, t: r.job_payments(t, [a.ids["jobs"]]),
    ("JobEventRepository", "get_by_key"): lambda r, a, t: r.get_by_key(a.claves["event_key"], t),
    ("JobEventRepository", "list_for_job"): lambda r, a, t: r.list_for_job(a.ids["jobs"], t),
    ("PaymentRepository", "get_by_key"): lambda r, a, t: r.get_by_key(a.claves["payment_key"], t),
    ("PaymentRepository", "list_for_job"): lambda r, a, t: r.list_for_job(a.ids["jobs"], t),
    ("PaymentRepository", "list_for_booking"): lambda r, a, t: r.list_for_booking(
        a.ids["bookings"], t
    ),
    ("PaymentRepository", "lock_unlinked_for_booking"): lambda r, a, t: (
        r.lock_unlinked_for_booking(a.ids["bookings"], t)
    ),
    ("CashMovementRepository", "find_by_payment"): lambda r, a, t: r.find_by_payment(
        a.ids["payments"], t
    ),
    ("CrmRepository", "search"): _crm_buscar_las_dos,
    ("CrmRepository", "list_all"): _crm_listar,
    ("CrmRepository", "vehicles_of"): _crm_autos_del_cliente,
    ("CrmRepository", "active_links"): lambda r, a, t: r.active_links(t, a.ids["customers"]),
    ("CrmRepository", "customers_of_vehicle"): lambda r, a, t: r.customers_of_vehicle(
        t, a.ids["vehicles"]
    ),
    ("CrmRepository", "stats"): _crm_estadisticas,
    ("CrmRepository", "history"): _crm_historial,
    ("CrmRepository", "last_job_of_vehicle"): _crm_ultimo_trabajo,
    ("CrmRepository", "service_names"): _crm_servicios,
    ("PaymentRepository", "list_tips_for_job"): _propinas_del_job,
    ("CashRepository", "breakdown"): _caja_breakdown,
    ("CashRepository", "movements"): _caja_movimientos,
    ("CashRepository", "method_labels"): lambda r, a, t: _valores(
        r.method_labels(t, [a.ids["payment_methods"]])
    ),
    ("CashRepository", "tip_rows"): _caja_propinas,
    ("CashRepository", "invoiced"): _caja_facturado,
    ("CashRepository", "debts"): _caja_deudas,
    ("CashRepository", "debt_totals"): _caja_deuda_total,
    ("CashRepository", "debtor_ids"): _caja_deudores,
    ("CashRepository", "closings_of"): _caja_cierres_del_dia,
    ("CashRepository", "any_closing"): _caja_algun_cierre,
    ("CashRepository", "closing_by_key"): lambda r, a, t: r.closing_by_key(
        t, a.claves["closing_key"]
    ),
    # ── F7B · costos mínimos ──
    ("ExpenseRepository", "by_key"): lambda r, a, t: r.by_key(t, a.claves["expense_key"]),
    ("ExpenseRepository", "any_for_update"): lambda r, a, t: r.any_for_update(t, a.ids["expenses"]),
    ("ExpenseRepository", "row_of"): lambda r, a, t: _fila(r, t, a.ids["expenses"]),
    ("WithdrawalRepository", "row_of"): lambda r, a, t: _fila(r, t, a.ids["withdrawals"]),
    ("StaffPaymentRepository", "row_of"): lambda r, a, t: _fila(r, t, a.ids["staff_payments"]),
    ("ExpenseRepository", "page"): _gastos_pagina,
    ("ExpenseRepository", "total"): _gastos_total,
    ("ExpenseRepository", "categories"): _gastos_categorias,
    ("WithdrawalRepository", "by_key"): lambda r, a, t: r.by_key(t, a.claves["withdrawal_key"]),
    ("WithdrawalRepository", "any_for_update"): lambda r, a, t: r.any_for_update(
        t, a.ids["withdrawals"]
    ),
    ("WithdrawalRepository", "page"): _retiros_pagina,
    ("WithdrawalRepository", "total"): _retiros_total,
    ("EmployeeRepository", "page"): _personal_pagina,
    ("StaffPaymentRepository", "by_key"): lambda r, a, t: r.by_key(
        t, a.claves["staff_payment_key"]
    ),
    ("StaffPaymentRepository", "any_for_update"): lambda r, a, t: r.any_for_update(
        t, a.ids["staff_payments"]
    ),
    ("StaffPaymentRepository", "page"): _pagos_pagina,
    ("StaffPaymentRepository", "paid_total"): _pagos_pagado,
    ("StaffPaymentRepository", "tips_distributed"): _pagos_repartido,
    ("StaffPaymentRepository", "pending_total"): _pagos_pendientes,
    ("StaffPaymentRepository", "tip_shares_overlapping"): _pagos_reparto_comprometido,
    ("EgressMovementRepository", "live_of"): lambda r, a, t: r.live_of(
        t, "expense_id", a.ids["expenses"]
    ),
    ("EgressMovementRepository", "by_key"): lambda r, a, t: r.by_key(t, a.claves["egress_key"]),
    ("UserRepository", "get_active"): lambda r, a, t: r.get_active(a.ids["users"], t),
    ("UserRepository", "list_staff"): _equipo_de_a,
    ("PermissionProfileRepository", "count_alive_staff"): _perfil_en_uso,
    # ── F5 · agenda ── el turno sembrado es `PENDIENTE_SEÑA` con hold hasta INICIO − 1 h: con un
    # "ahora" anterior todavía ocupa. Las consultas por ventana de tiempo devuelven también lo
    # propio de B (los dos lavaderos tienen el mismo horario sembrado): se mira solo la fila de A.
    ("BookingRepository", "list_occupying"): _de_a(
        "bookings",
        lambda r, a, t: r.list_occupying(
            INICIO_TURNO - timedelta(days=1), INICIO_TURNO + timedelta(days=1), MUY_TEMPRANO, t
        ),
    ),
    ("BookingRepository", "list_with_status_overlapping"): _de_a(
        "bookings",
        lambda r, a, t: r.list_with_status_overlapping(
            INICIO_TURNO - timedelta(days=1),
            INICIO_TURNO + timedelta(days=1),
            frozenset(BookingStatus),
            t,
        ),
    ),
    ("BookingRepository", "count_for_customer_with_status_since"): _contado_tabla(
        "customers",
        lambda r, a, t: r.count_for_customer_with_status_since(
            a.ids["customers"], frozenset(BookingStatus), MUY_TEMPRANO, t
        ),
    ),
    ("BookingRepository", "count_active_for_customer"): _contado_tabla(
        "customers",
        lambda r, a, t: r.count_active_for_customer(a.ids["customers"], MUY_TEMPRANO, t),
    ),
    ("BookingRepository", "find_by_code"): _turno_por_codigo,
    ("CancellationRepository", "count_for_customer_since"): _contado_tabla(
        "customers",
        lambda r, a, t: r.count_for_customer_since(
            a.ids["customers"], frozenset(CancellationClassification), MUY_TEMPRANO, t
        ),
    ),
    ("CustomerIncidentMarkRepository", "count_for_customer_since"): _contado_tabla(
        "customers",
        lambda r, a, t: r.count_for_customer_since(a.ids["customers"], MUY_TEMPRANO, t),
    ),
    ("ScheduleBlockRepository", "list_overlapping"): _de_a(
        "schedule_blocks", lambda r, a, t: r.list_overlapping(MUY_TEMPRANO, None, t)
    ),
    ("ScheduleOpeningRepository", "list_overlapping"): _de_a(
        "schedule_openings", lambda r, a, t: r.list_overlapping(MUY_TEMPRANO, None, t)
    ),
    ("ServiceScheduleRuleRepository", "list_for_services"): lambda r, a, t: (
        r.list_for_services([a.ids["services"]], t)
    ),
    # ── F5 · bandeja del dueño (PR 5.3) ──
    ("InboxBookingRepository", "list_filtered"): _de_a(
        "bookings",
        lambda r, a, t: _items(
            r.list_filtered(
                t,
                statuses=None,
                starts_from=MUY_TEMPRANO,
                starts_before=MUY_TARDE,
                limit=1000,
                offset=0,
            )
        ),
    ),
    ("InboxBookingRepository", "count_upcoming"): _conteo_sin_fuga(
        "bookings",
        lambda r, t: r.count_upcoming(BookingStatus.PENDIENTE_SENA, MUY_TEMPRANO, t),
    ),
    ("InboxBookingRepository", "by_ids"): lambda r, a, t: _valores(
        r.by_ids([a.ids["bookings"]], t, include_voided=True)
    ),
    ("InboxBookingRepository", "customers"): lambda r, a, t: _valores(
        r.customers([a.ids["customers"]], t)
    ),
    ("InboxBookingRepository", "vehicles"): lambda r, a, t: _valores(
        r.vehicles([a.ids["vehicles"]], t)
    ),
    ("InboxBookingRepository", "items"): lambda r, a, t: _listas(r.items([a.ids["bookings"]], t)),
    ("InboxBookingRepository", "deposits_paid"): lambda r, a, t: _contado(
        _suma(r.deposits_paid([a.ids["bookings"]], t)), a.ids["bookings"]
    ),
    ("InboxCancellationRepository", "list_open"): _de_a(
        "cancellations",
        lambda r, a, t: _items(r.list_open(frozenset(DepositStatus), t, limit=1000, offset=0)),
    ),
    ("InboxCancellationRepository", "count_open"): _conteo_sin_fuga(
        "cancellations", lambda r, t: r.count_open(frozenset(DepositStatus), t)
    ),
    ("InboxIncidentMarkRepository", "list_for_customer"): lambda r, a, t: (
        r.list_for_customer(a.ids["customers"], t)
    ),
}

#: Métodos propios sin `tenant_id`, con el motivo por el que no cruzan.
EXENTOS: dict[tuple[str, str], str] = {
    ("UserRepository", "find_login_candidate"): (
        "login: identidad antes de conocer el tenant, por la función SECURITY DEFINER "
        "(test_aislamiento_tenants*.py de F2)"
    ),
    ("JobEventRepository", "add"): (
        "inserta el evento con el tenant_id que trae; WITH CHECK y la FK compuesta lo "
        "cubren (B7)"
    ),
}


def test_todo_metodo_propio_esta_cubierto_o_exento() -> None:
    con_tenant: set[tuple[str, str]] = set()
    sin_tenant: set[tuple[str, str]] = set()
    for cls in CLASES:
        if cls is BaseRepository:
            continue
        for nombre, recibe_tenant in _metodos_propios(cls):
            (con_tenant if recibe_tenant else sin_tenant).add((cls.__name__, nombre))
    faltan = con_tenant - set(CASOS_PROPIOS) - GENERICOS_SIN_BASE
    assert not faltan, f"métodos con tenant_id sin caso de aislamiento: {sorted(faltan)}"
    sin_motivo = sin_tenant - set(EXENTOS)
    assert not sin_motivo, f"métodos sin tenant_id y sin motivo en EXENTOS: {sorted(sin_motivo)}"
    viejos = (set(CASOS_PROPIOS) | set(EXENTOS)) - con_tenant - sin_tenant
    assert not viejos, f"casos de métodos que ya no existen: {sorted(viejos)}"


def _clase(nombre: str) -> type[Any]:
    return next(c for c in CLASES if c.__name__ == nombre)


@pytest.mark.parametrize("clave", sorted(CASOS_PROPIOS), ids=lambda k: f"{k[0]}.{k[1]}")
async def test_metodo_propio_con_datos_de_a_y_tenant_b_no_encuentra_nada(
    db_session: AsyncSession, dos: tuple[Lavadero, Lavadero], clave: tuple[str, str]
) -> None:
    a, b = dos
    caso = CASOS_PROPIOS[clave]
    repo = _clase(clave[0])(db_session)
    propio = _ids(await caso(repo, a, a.tenant_id))
    assert propio, "control: con el tenant A el caso tiene que encontrar algo"
    assert _ids(await caso(repo, a, b.tenant_id)) == set()


# ── B9 en el repositorio: la misma clave en A y B, cada uno recibe la suya ────

#: (clave de `Lavadero.claves`, tabla, columna, método de búsqueda).
CLAVES_COMPARTIDAS = [
    ("phone", "customers", "phone_e164", ("CustomerRepository", "find_by_phone")),
    ("plate", "vehicles", "plate_normalized", ("VehicleRepository", "find_by_plate")),
    ("code", "payment_methods", "code", ("PaymentMethodRepository", "find_by_code")),
    ("payment_key", "payments", "idempotency_key", ("PaymentRepository", "get_by_key")),
    ("event_key", "job_events", "idempotency_key", ("JobEventRepository", "get_by_key")),
]


@pytest.mark.parametrize(
    ("clave", "tabla", "columna", "metodo"),
    CLAVES_COMPARTIDAS,
    ids=[c[0] for c in CLAVES_COMPARTIDAS],
)
async def test_la_misma_clave_en_a_y_b_devuelve_la_fila_propia(
    db_session: AsyncSession,
    dos: tuple[Lavadero, Lavadero],
    clave: str,
    tabla: str,
    columna: str,
    metodo: tuple[str, str],
) -> None:
    a, b = dos
    t = Base.metadata.tables[tabla]
    valor = a.claves[clave]
    await db_session.execute(update(t).where(t.c.id == b.ids[tabla]).values({columna: valor}))
    cuantas = await db_session.scalar(
        select(func.count()).select_from(t).where(t.c[columna] == valor)
    )
    assert cuantas == 2  # conviven: el único es por tenant
    buscar = getattr(_clase(metodo[0])(db_session), metodo[1])
    assert (await buscar(valor, a.tenant_id)).id == a.ids[tabla]
    assert (await buscar(valor, b.tenant_id)).id == b.ids[tabla]
