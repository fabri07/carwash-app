"""T3 ronda 2 de la 7C.1: candados de f125d02 contra Postgres real. Datos sintéticos."""

# ruff: noqa: F811  (los fixtures importados se piden por nombre)
import asyncio

import pytest

from app.application.services import LoyaltyService
from app.domain.enums import RewardKind
from app.tests.application.test_operacion_pg import fabrica, lav  # noqa: F401  (fixtures)
from app.tests.application.test_t3_fidelidad_pg import (
    _cobrar,
    _ficha,
    _fid,
    _finalizado,
    _jobs,
    _k,
    _now,
    _promo,
    _sentry,
)

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]


async def test_dos_reasignaciones_cruzadas_no_se_traban(fabrica, lav, monkeypatch):
    lv, _ = lav
    tragado = _sentry(monkeypatch)
    async with fabrica() as s, s.begin():
        clientes = type(lv.clientes)(s, lv.tenant_id, lv.owner_id)
        otro = (await clientes.resolve_by_phone("11 5555-6666", name="Otro")).customer.id
    await _promo(fabrica, lv, 9)
    uno = await _finalizado(fabrica, lv)
    await _cobrar(fabrica, lv, uno)
    dos = await _finalizado(fabrica, lv)
    await _cobrar(fabrica, lv, dos)

    async def _asignar(job_id, cliente):
        async with fabrica() as s, s.begin():
            await _jobs(s, lv).assign_customer(
                job_id,
                cliente,
                idempotency_key=_k(),
                occurred_at=_now(),
                is_owner=True,
                reason="mal cargado",
            )

    await _asignar(dos, otro)  # uno -> cliente, dos -> otro

    original = LoyaltyService._lock_customers
    llegaron = asyncio.Event()
    primeros: list[object] = []

    async def _candados(self, *ids):
        await original(self, *ids)
        # Las dos transacciones se esperan después de su primer candado (con tope).
        if len(primeros) < 2 and self._session not in primeros:
            primeros.append(self._session)
            if len(primeros) == 2:
                llegaron.set()
            else:
                await asyncio.wait([asyncio.ensure_future(llegaron.wait())], timeout=2)

    monkeypatch.setattr(
        "app.application.services.loyalty_sync.LoyaltyLedger._lock_customers", _candados
    )
    salidas = await asyncio.gather(
        _asignar(uno, otro), _asignar(dos, lv.cliente), return_exceptions=True
    )
    assert salidas == [None, None] and tragado == [], (salidas, tragado)


async def test_recalcular_un_sello_faltante_mientras_se_entrega_el_auto(fabrica, lav, monkeypatch):
    lv, _ = lav
    await _promo(fabrica, lv, 5)
    job_id = await _finalizado(fabrica, lv)

    async def _explota(*args, **kwargs):
        raise RuntimeError("boom")

    with monkeypatch.context() as m:  # el sello quedó sin anotar: para esto está «Recalcular»
        m.setattr("app.application.services.job_service.sync_job", _explota)
        await _cobrar(fabrica, lv, job_id)

    async def _entregar():
        async with fabrica() as s, s.begin():
            await _jobs(s, lv).pick_up(job_id, idempotency_key=_k(), occurred_at=_now())

    tragado = _sentry(monkeypatch)
    original = LoyaltyService._lock_customer
    entrega: list[asyncio.Task] = []
    recalculando: list[object] = []

    async def _candado(self, customer_id):
        await original(self, customer_id)
        if recalculando and self is recalculando[0] and not entrega:
            entrega.append(asyncio.create_task(_entregar()))
            await asyncio.wait(entrega, timeout=0.5)

    monkeypatch.setattr(
        "app.application.services.loyalty_sync.LoyaltyLedger._lock_customer", _candado
    )
    error = None
    try:
        async with fabrica() as s, s.begin():
            service = _fid(s, lv)
            recalculando.append(service)
            await service.recalculate(lv.cliente)
    except Exception as exc:
        error = str(exc).split("\n")[0][:160]
    await asyncio.wait(entrega, timeout=20)
    # Antes: deadlock (job FOR UPDATE contra la FK del sello) y se perdía la entrega.
    assert error is None and entrega[0].exception() is None, (error, tragado)
    assert tragado == [], tragado
    assert (await _ficha(fabrica, lv))[0] == [(1, 5)]


async def test_anular_el_cobro_mientras_se_canjea_un_descuento_parcial(fabrica, lav, monkeypatch):
    """El canje parcial no sincroniza: antes del arreglo violaba `canje_coherente`."""
    lv, _ = lav
    tragado = _sentry(monkeypatch)
    async with fabrica() as s, s.begin():
        from app.application.services import PromoRule  # noqa: PLC0415
        from app.domain.enums import EarnType  # noqa: PLC0415

        rule = PromoRule(threshold=1, reward_kind=RewardKind.MONTO, reward_value=100)
        await _fid(s, lv).create_promo(name="Desc", earn_type=EarnType.VISITAS, rule=rule)
    primero = await _finalizado(fabrica, lv)
    pago = await _cobrar(fabrica, lv, primero)
    ((premio, _),) = (await _ficha(fabrica, lv))[1]
    parcial = await _finalizado(fabrica, lv)

    async def _canjear():
        async with fabrica() as s, s.begin():
            await _jobs(s, lv).apply_reward(
                parcial, reward_id=premio, idempotency_key=_k(), occurred_at=_now()
            )

    original = LoyaltyService._card_reward
    canje: list[asyncio.Task] = []

    async def _leer_y_dejar_canjear(self, card_id):
        row = await original(self, card_id)
        if not canje:
            canje.append(asyncio.create_task(_canjear()))
            await asyncio.wait(canje, timeout=1)
        return row

    monkeypatch.setattr(
        "app.application.services.loyalty_sync.LoyaltyLedger._card_reward", _leer_y_dejar_canjear
    )
    async with fabrica() as s, s.begin():
        await _jobs(s, lv).void_payment(
            pago, idempotency_key=_k(), occurred_at=_now(), reason="mal cargado"
        )
    await asyncio.wait(canje, timeout=20)
    tarjetas, premios = await _ficha(fabrica, lv)
    assert tragado == [] and tarjetas == [] and premios[0][1] == "ANULADO", (tragado, premios)
    assert canje[0].exception() is not None  # el canje llega tarde y se rechaza
