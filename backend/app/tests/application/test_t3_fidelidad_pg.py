"""T3 adversarial de la 7C.1: carreras contra Postgres real, como `carwash_app`.

Cada intercalado se fuerza con un gancho (no depende del azar). Datos sintéticos.
"""

# ruff: noqa: F811  (los fixtures importados se piden por nombre)
import asyncio
import uuid
from datetime import UTC, datetime

import pytest

from app.application.services import JobService, LoyaltyService, PromoRule
from app.application.services._payments import PaymentInput
from app.domain.enums import Channel, EarnType, JobStatus, RewardKind, RewardStatus
from app.tests.application.test_operacion_pg import fabrica, lav  # noqa: F401  (fixtures)

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]


def _sentry(monkeypatch) -> list[str]:
    """Lo que el SAVEPOINT se traga, para verlo en el mensaje del assert."""
    vistos: list[str] = []
    monkeypatch.setattr(
        "sentry_sdk.capture_exception", lambda exc: vistos.append(str(exc).split("\n")[0][:220])
    )
    return vistos


def _k() -> str:
    return f"k-{uuid.uuid4()}"


def _now() -> datetime:
    return datetime.now(UTC)


def _jobs(s, lv) -> JobService:
    return JobService(s, lv.tenant_id, lv.owner_id)


def _fid(s, lv) -> LoyaltyService:
    return LoyaltyService(s, lv.tenant_id, lv.owner_id)


async def _promo(fabrica, lv, umbral):
    async with fabrica() as s, s.begin():
        rule = PromoRule(
            threshold=umbral,
            reward_kind=RewardKind.SERVICIO_GRATIS,
            reward_service_id=lv.lavado,
        )
        return (
            await _fid(s, lv).create_promo(name="Lavados", earn_type=EarnType.VISITAS, rule=rule)
        ).id


async def _finalizado(fabrica, lv) -> uuid.UUID:
    async with fabrica() as s, s.begin():
        jobs = _jobs(s, lv)
        job = await jobs.receive(
            idempotency_key=_k(),
            arrived_at=_now(),
            vehicle_id=lv.vehiculo,
            vehicle_size_id=lv.auto,
            service_ids=[lv.lavado],
            customer_id=lv.cliente,
            channel=Channel.CALLE,
        )
        await jobs.start(job.id, idempotency_key=_k(), occurred_at=_now())
        await jobs.finish(job.id, idempotency_key=_k(), occurred_at=_now())
        return job.id


async def _cobrar(fabrica, lv, job_id):
    async with fabrica() as s, s.begin():
        jobs = _jobs(s, lv)
        saldo = await jobs.balance(job_id)
        pago = PaymentInput(
            amount_cents=saldo,
            payment_method_id=lv.efectivo,
            idempotency_key=_k(),
            occurred_at=_now(),
        )
        return (await jobs.record_payment(job_id, pago)).id


async def _ficha(fabrica, lv):
    async with fabrica() as s, s.begin():
        vista = await _fid(s, lv).customer_loyalty(lv.cliente)
        return (
            [(c.progress, c.threshold) for c in vista.cards],
            [(r.id, r.status) for r in vista.rewards],
        )


async def test_anular_el_cobro_mientras_se_canjea_el_premio(fabrica, lav, monkeypatch):
    lv, _ = lav
    tragado = _sentry(monkeypatch)
    await _promo(fabrica, lv, 1)
    primero = await _finalizado(fabrica, lv)
    pago = await _cobrar(fabrica, lv, primero)
    ((premio, _),) = (await _ficha(fabrica, lv))[1]
    gratis = await _finalizado(fabrica, lv)

    async def _canjear():
        async with fabrica() as s, s.begin():
            await _jobs(s, lv).apply_reward(
                gratis, reward_id=premio, idempotency_key=_k(), occurred_at=_now()
            )

    original = LoyaltyService._card_reward
    canje: list[asyncio.Task] = []

    async def _leer_y_dejar_canjear(self, card_id):
        row = await original(self, card_id)
        if not canje:
            canje.append(asyncio.create_task(_canjear()))
            await asyncio.wait(canje, timeout=2)  # con candado, el canje queda esperando
        return row

    monkeypatch.setattr(
        "app.application.services.loyalty_sync.LoyaltyLedger._card_reward", _leer_y_dejar_canjear
    )
    async with fabrica() as s, s.begin():
        await _jobs(s, lv).void_payment(
            pago, idempotency_key=_k(), occurred_at=_now(), reason="mal cargado"
        )
    await asyncio.gather(*canje, return_exceptions=True)
    tarjetas, premios = await _ficha(fabrica, lv)
    # Sin cobro no hay sello, salvo que el premio se haya usado (tarjeta 1/1 marcada no vale:
    # el único sello es del cobro anulado, así que la tarjeta queda en 0).
    assert sum(p for p, _ in tarjetas) == 0, (tarjetas, premios, tragado)


async def test_recalcular_mientras_se_cobra_no_borra_el_sello(fabrica, lav, monkeypatch):
    lv, _ = lav
    await _promo(fabrica, lv, 5)
    job_id = await _finalizado(fabrica, lv)
    original = LoyaltyService.sync
    cobro: list[asyncio.Task] = []

    async def _cobro_en_el_medio(self, job):
        if not cobro and job.status == JobStatus.FINALIZADO:
            # otra transacción: con el candado del cliente, espera a que `recalculate` confirme
            cobro.append(asyncio.create_task(_cobrar(fabrica, lv, job_id)))
            await asyncio.wait(cobro, timeout=2)
        await original(self, job)

    # Primero `recalculate` carga la lista (FINALIZADO); recién después entra el cobro.
    async with fabrica() as s, s.begin():
        service = _fid(s, lv)

        async def _sync(job):
            await _cobro_en_el_medio(service, job)

        monkeypatch.setattr(service, "sync", _sync)
        # el cobro usa otra instancia de LoyaltyLedger: no pasa por este gancho
        await service.recalculate(lv.cliente)
    assert cobro
    await asyncio.gather(*cobro)
    assert (await _ficha(fabrica, lv))[0] == [(1, 5)]


async def test_ajustar_sellos_mientras_se_cobra_no_se_traba(fabrica, lav, monkeypatch):
    lv, _ = lav
    tragado = _sentry(monkeypatch)
    promo = await _promo(fabrica, lv, 5)
    job_id = await _finalizado(fabrica, lv)
    original = LoyaltyService._lock_customer
    cobro: list[asyncio.Task] = []
    adjusting: list[object] = []

    async def _candado(self, customer_id):
        if adjusting and self is adjusting[0] and not cobro:
            # el ajuste ya tiene la promo: que el cobro tome el candado del cliente primero
            cobro.append(asyncio.create_task(_cobrar(fabrica, lv, job_id)))
            await asyncio.wait(cobro, timeout=0.5)
        await original(self, customer_id)

    monkeypatch.setattr(
        "app.application.services.loyalty_sync.LoyaltyLedger._lock_customer", _candado
    )
    error = None
    try:
        async with fabrica() as s, s.begin():
            service = _fid(s, lv)
            adjusting.append(service)
            await service.adjust(lv.cliente, promo, delta=2, reason="tarjeta en papel")
    except Exception as exc:
        error = type(exc).__name__
    await asyncio.gather(*cobro)
    tarjetas = (await _ficha(fabrica, lv))[0]
    assert error is None and sum(p for p, _ in tarjetas) == 3, (error, tarjetas, tragado)


async def test_dos_premios_a_la_vez_en_el_mismo_trabajo_entra_uno(fabrica, lav):
    lv, _ = lav
    vales = []
    async with fabrica() as s, s.begin():
        for _ in range(2):
            vale = await _fid(s, lv).grant_reward(
                kind=RewardKind.MONTO, value=100, transferable=True, reason="x"
            )
            vales.append(vale.id)
    job_id = await _finalizado(fabrica, lv)

    async def _canjear(premio):
        async with fabrica() as s, s.begin():
            await _jobs(s, lv).apply_reward(
                job_id, reward_id=premio, idempotency_key=_k(), occurred_at=_now()
            )

    salidas = await asyncio.gather(*(_canjear(v) for v in vales), return_exceptions=True)
    assert sum(x is None for x in salidas) == 1, salidas
    async with fabrica() as s, s.begin():
        estados = [(await _fid(s, lv).lookup(c)).status for c in await _codigos(s, lv)]
    assert sorted(estados) == [RewardStatus.CANJEADO, RewardStatus.DISPONIBLE]


async def _codigos(s, lv) -> list[str]:
    from sqlalchemy import select  # noqa: PLC0415

    from app.persistence.models import Reward  # noqa: PLC0415

    await _fid(s, lv)._enter()
    return list(
        (await s.scalars(select(Reward.code).where(Reward.tenant_id == lv.tenant_id))).all()
    )


async def test_listar_las_promos_no_espera_a_quien_edita_una(fabrica, lav):
    lv, _ = lav
    promo = await _promo(fabrica, lv, 5)
    async with fabrica() as editor, editor.begin():
        await _fid(editor, lv).activate(promo)  # deja la fila de la promo tomada

        async def _contar():
            async with fabrica() as s, s.begin():
                return await _fid(s, lv).open_cards(promo)

        assert await asyncio.wait_for(_contar(), timeout=5) == 0
