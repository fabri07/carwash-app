"""FASE-7C-CONTRATO §1 y §10 (A1–A4) — sellos, premios y canje, en la suite rápida (SQLite).

Datos sintéticos. `T` es el lunes 21/9/2026 10:00 UTC; las promos se crean el día anterior.
"""

import uuid
from datetime import timedelta

import pytest
import pytest_asyncio
from sqlalchemy import func, select

from app.application.services import LoyaltyService, PromoRule
from app.application.services.errors import NotFoundError
from app.domain.enums import EarnType, JobStatus, RewardKind, RewardStatus
from app.domain.exceptions import GuardFailedError
from app.persistence.models import LoyaltyEntry, Reward
from app.tests.application._armado import AHORA, PRECIO_CON_SENA, PRECIO_FIJO, Lavadero, T, armar


@pytest_asyncio.fixture
async def lav(db_session) -> Lavadero:
    return await armar(db_session)


def _k() -> str:
    return f"k-{uuid.uuid4()}"


def _fid(lav: Lavadero) -> LoyaltyService:
    return LoyaltyService(lav.session, lav.tenant_id, lav.owner_id)


def _regla(lav: Lavadero, **pisar) -> PromoRule:
    datos = {
        "threshold": 4,
        "service_ids": frozenset({lav.lavado}),
        "reward_kind": RewardKind.SERVICIO_GRATIS,
        "reward_service_id": lav.lavado,
        **pisar,
    }
    return PromoRule(**datos)


async def _promo(lav: Lavadero, *, earn=EarnType.VISITAS, activa=True, **regla):
    return await _fid(lav).create_promo(
        name="Lavados", earn_type=earn, rule=_regla(lav, **regla), active=activa, now=AHORA
    )


async def _trabajo(lav: Lavadero, *, cuando=T, cliente=..., servicios=None):
    """Un trabajo finalizado, sin cobrar."""
    job = await lav.walk_in(
        llegada=cuando,
        cliente=lav.cliente if cliente is ... else cliente,
        servicios=servicios,
    )
    return await lav.finalizado(job)


async def _cobrar(lav: Lavadero, job) -> None:
    saldo = await lav.jobs.balance(job.id)
    await lav.jobs.record_payment(job.id, lav.pago(saldo))


async def _cobrado(lav: Lavadero, **kw):
    job = await _trabajo(lav, **kw)
    await _cobrar(lav, job)
    return job


async def _avance(lav: Lavadero) -> list[tuple[int, int, bool]]:
    vista = await _fid(lav).customer_loyalty(lav.cliente)
    return [(c.progress, c.threshold, c.completed) for c in vista.cards]


async def _premios(lav: Lavadero) -> list[Reward]:
    return list(
        (await lav.session.scalars(select(Reward).where(Reward.tenant_id == lav.tenant_id))).all()
    )


async def _canjear(lav: Lavadero, job, premio: Reward):
    return await lav.jobs.apply_reward(
        job.id, code=premio.code, idempotency_key=_k(), occurred_at=T
    )


async def _ganar(lav: Lavadero) -> Reward:
    for _ in range(4):
        await _cobrado(lav)
    (premio,) = await _premios(lav)
    return premio


# --- A1 ------------------------------------------------------------------------


async def test_cuatro_lavados_cobrados_dan_el_premio(lav):
    await _promo(lav)
    for _ in range(3):
        await _cobrado(lav)
    assert await _avance(lav) == [(3, 4, False)]
    assert await _premios(lav) == []
    await _cobrado(lav)
    (premio,) = await _premios(lav)
    assert premio.status == RewardStatus.DISPONIBLE
    assert premio.customer_id == lav.cliente and premio.code.startswith("P-")
    assert await _avance(lav) == [(4, 4, True)]


async def test_el_quinto_se_canjea_en_cero_queda_cobrado_y_no_suma(lav):
    await _promo(lav)
    premio = await _ganar(lav)
    job = await _trabajo(lav)
    job = await _canjear(lav, job, premio)
    assert job.reward_discount_cents == PRECIO_FIJO
    assert await lav.jobs.balance(job.id) == 0
    assert job.status == JobStatus.COBRADO
    assert premio.status == RewardStatus.CANJEADO and premio.job_id == job.id
    assert await _avance(lav) == [(4, 4, True)]  # el gratis no abre tarjeta nueva


async def test_no_suma_sin_cobrar_sin_cliente_ni_antes_de_activar(lav):
    await _promo(lav)
    await _trabajo(lav)  # sin cobrar
    await _cobrado(lav, cliente=None)
    await _cobrado(lav, cuando=AHORA - timedelta(days=3))  # anterior a la activación
    assert await _avance(lav) == []


async def test_un_trabajo_con_varios_servicios_suma_un_sello(lav):
    await _promo(lav, service_ids=frozenset())
    await _cobrado(lav, servicios=[lav.lavado, lav.lavado_con_sena])
    assert await _avance(lav) == [(1, 4, False)]


async def test_asignar_el_cliente_despues_de_cobrar_suma_el_sello(lav):
    await _promo(lav)
    job = await _cobrado(lav, cliente=None)
    await lav.jobs.assign_customer(
        job.id, lav.cliente, idempotency_key=_k(), occurred_at=T, is_owner=False
    )
    assert await _avance(lav) == [(1, 4, False)]


async def test_cambiar_un_cliente_ya_puesto_es_del_dueno_y_mueve_el_sello(lav):
    await _promo(lav)
    otro = await lav.clientes.resolve_by_phone("11 5555-6666", name="Otro")
    job = await _cobrado(lav)
    with pytest.raises(GuardFailedError):
        await lav.jobs.assign_customer(
            job.id, otro.customer.id, idempotency_key=_k(), occurred_at=T, is_owner=False
        )
    await lav.jobs.assign_customer(
        job.id,
        otro.customer.id,
        idempotency_key=_k(),
        occurred_at=T,
        is_owner=True,
        reason="estaba mal cargado",
    )
    assert await _avance(lav) == []
    vista = await _fid(lav).customer_loyalty(otro.customer.id)
    assert [c.progress for c in vista.cards] == [1]


async def test_sincronizar_dos_veces_no_agrega_movimientos(lav):
    await _promo(lav)
    await _cobrado(lav)
    contar = select(func.count()).select_from(LoyaltyEntry)
    antes = await lav.session.scalar(contar)
    await _fid(lav).recalculate(lav.cliente)
    await _fid(lav).recalculate(lav.cliente)
    assert await lav.session.scalar(contar) == antes == 1


async def test_si_fallan_los_sellos_el_cobro_se_guarda_igual(lav, monkeypatch):
    async def _explota(*args, **kwargs):
        raise RuntimeError("boom")

    await _promo(lav)
    job = await _trabajo(lav)
    monkeypatch.setattr("app.application.services.job_service.sync_job", _explota)
    await _cobrar(lav, job)
    assert job.status == JobStatus.COBRADO


# --- A2: anular ----------------------------------------------------------------


async def _anular_cobro(lav: Lavadero, job) -> None:
    eventos = await lav.jobs.history(job.id)
    pago = next(e for e in eventos if e.event_type == "PAYMENT_RECORDED")
    await lav.jobs.void_payment(
        uuid.UUID(pago.event_metadata["payment_id"]),
        idempotency_key=_k(),
        occurred_at=T,
        reason="mal cargado",
    )


async def test_anular_un_cobro_descuenta_el_sello_y_anula_el_premio_sin_usar(lav):
    await _promo(lav)
    jobs = [await _cobrado(lav) for _ in range(4)]
    await _anular_cobro(lav, jobs[1])
    assert await _avance(lav) == [(3, 4, False)]
    assert [p.status for p in await _premios(lav)] == [RewardStatus.ANULADO]


async def test_la_tarjeta_completa_toma_un_sello_de_la_siguiente(lav):
    await _promo(lav)
    jobs = [await _cobrado(lav) for _ in range(5)]
    await _anular_cobro(lav, jobs[0])
    assert await _avance(lav) == [(4, 4, True)]
    assert [p.status for p in await _premios(lav)] == [RewardStatus.DISPONIBLE]


async def test_con_el_premio_usado_la_tarjeta_sigue_completa_y_marcada(lav):
    await _promo(lav)
    jobs = [await _cobrado(lav) for _ in range(4)]
    (premio,) = await _premios(lav)
    await _canjear(lav, await _trabajo(lav), premio)
    await _anular_cobro(lav, jobs[0])
    vista = await _fid(lav).customer_loyalty(lav.cliente)
    (tarjeta,) = vista.cards
    assert (tarjeta.progress, tarjeta.completed, tarjeta.needs_review) == (3, True, True)
    assert premio.status == RewardStatus.CANJEADO


# --- canje ----------------------------------------------------------------------


async def test_un_premio_no_se_canjea_dos_veces_ni_dos_en_un_trabajo(lav):
    await _promo(lav)
    premio = await _ganar(lav)
    primero, segundo = await _trabajo(lav), await _trabajo(lav)
    await _canjear(lav, primero, premio)
    with pytest.raises(GuardFailedError):
        await _canjear(lav, segundo, premio)
    vale = await _fid(lav).grant_reward(
        customer_id=lav.cliente,
        kind=RewardKind.TEXTO,
        text="Aromatizante",
        reason="cumpleaños",
    )
    otro = await _trabajo(lav)
    await _canjear(lav, otro, vale)
    with pytest.raises(GuardFailedError):
        await _canjear(
            lav,
            otro,
            await _fid(lav).grant_reward(
                customer_id=lav.cliente, kind=RewardKind.TEXTO, text="Otro", reason="x"
            ),
        )


async def test_un_premio_de_otro_cliente_solo_vale_si_es_un_vale(lav):
    otro = await lav.clientes.resolve_by_phone("11 5555-6666", name="Otro")
    fid = _fid(lav)
    propio = await fid.grant_reward(
        customer_id=otro.customer.id, kind=RewardKind.MONTO, value=500_000, reason="x"
    )
    vale = await fid.grant_reward(
        customer_id=otro.customer.id,
        kind=RewardKind.MONTO,
        value=500_000,
        transferable=True,
        reason="x",
    )
    job = await _trabajo(lav)
    with pytest.raises(GuardFailedError):
        await _canjear(lav, job, propio)
    job = await _canjear(lav, job, vale)
    assert await lav.jobs.balance(job.id) == PRECIO_FIJO - 500_000
    assert job.status == JobStatus.FINALIZADO


async def test_un_vale_vencido_no_se_canjea(lav):
    vale = await _fid(lav).grant_reward(
        customer_id=None,
        kind=RewardKind.PORCENTAJE,
        value=1_000,
        transferable=True,
        reason="x",
    )
    vale.expires_on = T.date() - timedelta(days=400)  # venció después de regalarlo
    with pytest.raises(GuardFailedError):
        await _canjear(lav, await _trabajo(lav), vale)


async def test_no_se_regala_un_premio_que_nace_vencido(lav):
    fid = _fid(lav)
    hoy = await fid.local_day()
    datos = {
        "customer_id": lav.cliente,
        "kind": RewardKind.TEXTO,
        "text": "Aromatizante",
        "reason": "x",
    }
    with pytest.raises(GuardFailedError, match="in the past"):
        await fid.grant_reward(**datos, expires_on=hoy - timedelta(days=1))
    assert (await fid.grant_reward(**datos, expires_on=hoy)).expires_on == hoy


async def test_quitar_sellos_sin_tener_ninguno_es_un_error(lav):
    promo = await _promo(lav)
    with pytest.raises(GuardFailedError, match="no stamps"):
        await _fid(lav).adjust(lav.cliente, promo.id, delta=-1, reason="x")


async def test_quitar_el_premio_lo_devuelve_y_despues_de_cobrar_es_del_dueno(lav):
    vale = await _fid(lav).grant_reward(
        customer_id=lav.cliente, kind=RewardKind.PORCENTAJE, value=10_000, reason="x"
    )
    job = await _canjear(lav, await _trabajo(lav), vale)
    assert job.status == JobStatus.COBRADO and job.reward_discount_cents == PRECIO_FIJO
    with pytest.raises(GuardFailedError):
        await lav.jobs.remove_reward(job.id, idempotency_key=_k(), occurred_at=T, is_owner=False)
    job = await lav.jobs.remove_reward(
        job.id, idempotency_key=_k(), occurred_at=T, is_owner=True, reason="no correspondía"
    )
    assert job.reward_discount_cents == 0 and job.status == JobStatus.COBRADO
    assert await lav.jobs.balance(job.id) == PRECIO_FIJO  # queda la deuda (C3)
    assert vale.status == RewardStatus.DISPONIBLE and vale.job_id is None


async def test_pagado_por_completo_cuenta_como_cobrado_para_quitar_el_premio(lav):
    vale = await _fid(lav).grant_reward(
        customer_id=lav.cliente, kind=RewardKind.PORCENTAJE, value=1_000, reason="x"
    )
    job = await lav.walk_in(llegada=T, cliente=lav.cliente)
    job = await _canjear(lav, job, vale)
    await _cobrar(lav, job)
    assert job.status == JobStatus.PRESENTE and await lav.jobs.balance(job.id) == 0
    descuento = job.reward_discount_cents
    with pytest.raises(GuardFailedError):
        await lav.jobs.remove_reward(job.id, idempotency_key=_k(), occurred_at=T, is_owner=False)
    with pytest.raises(GuardFailedError):  # el dueño, pero sin motivo
        await lav.jobs.remove_reward(job.id, idempotency_key=_k(), occurred_at=T, is_owner=True)
    assert job.reward_discount_cents == descuento and vale.status == RewardStatus.CANJEADO
    job = await lav.jobs.remove_reward(
        job.id, idempotency_key=_k(), occurred_at=T, is_owner=True, reason="no correspondía"
    )
    assert await lav.jobs.balance(job.id) == descuento  # queda la deuda (C3)
    assert vale.status == RewardStatus.DISPONIBLE


async def test_con_un_pago_parcial_quien_cobra_todavia_puede_quitar_el_premio(lav):
    vale = await _fid(lav).grant_reward(
        customer_id=lav.cliente, kind=RewardKind.PORCENTAJE, value=1_000, reason="x"
    )
    job = await _canjear(lav, await lav.walk_in(llegada=T, cliente=lav.cliente), vale)
    await lav.jobs.record_payment(job.id, lav.pago(100_000))
    job = await lav.jobs.remove_reward(job.id, idempotency_key=_k(), occurred_at=T, is_owner=False)
    assert job.reward_discount_cents == 0


async def test_un_premio_que_cubre_todo_sin_pagos_se_puede_quitar(lav):
    vale = await _fid(lav).grant_reward(
        customer_id=lav.cliente, kind=RewardKind.PORCENTAJE, value=10_000, reason="x"
    )
    job = await _canjear(lav, await lav.walk_in(llegada=T, cliente=lav.cliente), vale)
    assert await lav.jobs.balance(job.id) == 0
    job = await lav.jobs.remove_reward(job.id, idempotency_key=_k(), occurred_at=T, is_owner=False)
    assert job.reward_discount_cents == 0


async def test_el_dueno_repone_un_premio_quitado_de_un_trabajo_cobrado(lav):
    vale = await _fid(lav).grant_reward(
        customer_id=lav.cliente, kind=RewardKind.PORCENTAJE, value=10_000, reason="x"
    )
    job = await _canjear(lav, await _trabajo(lav), vale)
    job = await lav.jobs.remove_reward(
        job.id, idempotency_key=_k(), occurred_at=T, is_owner=True, reason="por error"
    )
    with pytest.raises(GuardFailedError, match="only the owner"):
        await lav.jobs.apply_reward(job.id, reward_id=vale.id, idempotency_key=_k(), occurred_at=T)
    job = await lav.jobs.apply_reward(
        job.id, reward_id=vale.id, idempotency_key=_k(), occurred_at=T, is_owner=True
    )
    assert job.status == JobStatus.COBRADO and await lav.jobs.balance(job.id) == 0
    assert vale.status == RewardStatus.CANJEADO and vale.job_id == job.id


async def test_un_cobrado_sin_deuda_no_admite_premio(lav):
    vale = await _fid(lav).grant_reward(
        customer_id=lav.cliente, kind=RewardKind.PORCENTAJE, value=1_000, reason="x"
    )
    job = await _cobrado(lav)
    with pytest.raises(GuardFailedError, match="no debt"):
        await lav.jobs.apply_reward(
            job.id, reward_id=vale.id, idempotency_key=_k(), occurred_at=T, is_owner=True
        )
    assert vale.status == RewardStatus.DISPONIBLE


async def test_no_se_canjea_si_la_sena_supera_el_total_con_premio(lav):
    turno = await lav.turno_con_sena()
    await lav.turnos.confirm_deposit(turno.id, lav.pago(900_000), now=AHORA)
    job = await lav.recibido(turno)
    vale = await _fid(lav).grant_reward(
        customer_id=lav.cliente,
        kind=RewardKind.SERVICIO_GRATIS,
        service_id=lav.lavado_con_sena,
        reason="x",
    )
    with pytest.raises(GuardFailedError):
        await _canjear(lav, job, vale)
    assert job.reward_discount_cents == 0 and PRECIO_CON_SENA > 900_000


async def test_un_codigo_que_no_existe_es_404(lav):
    with pytest.raises(NotFoundError):
        await lav.jobs.apply_reward(
            (await _trabajo(lav)).id, code="P-ZZZZZZ", idempotency_key=_k(), occurred_at=T
        )


# --- A3: por plata --------------------------------------------------------------


async def test_por_plata_el_excedente_pasa_y_puede_completar_mas_de_una(lav):
    await _promo(
        lav,
        earn=EarnType.GASTO,
        threshold=800_000,
        reward_kind=RewardKind.PORCENTAJE,
        reward_value=2_000,
        reward_service_id=None,
    )
    await _cobrado(lav)  # 2.000.000: dos tarjetas completas y 400.000
    assert await _avance(lav) == [(800_000, 800_000, True)] * 2 + [(400_000, 800_000, False)]
    assert len(await _premios(lav)) == 2


# --- A4: editar, apagar, eliminar ------------------------------------------------


async def test_cambiar_cuatro_por_seis_no_toca_la_tarjeta_empezada(lav):
    promo = await _promo(lav)
    await _cobrado(lav)
    await _fid(lav).update_promo(promo.id, name="Lavados 6+1", rule=_regla(lav, threshold=6))
    for _ in range(3):
        await _cobrado(lav)
    assert await _avance(lav) == [(4, 4, True)]
    await _cobrado(lav)
    assert await _avance(lav) == [(4, 4, True), (1, 6, False)]


async def test_apagar_no_suma_y_los_premios_siguen(lav):
    promo = await _promo(lav)
    await _ganar(lav)
    await _fid(lav).deactivate(promo.id, now=T - timedelta(hours=1))
    await _cobrado(lav)
    assert await _avance(lav) == [(4, 4, True)]
    assert [p.status for p in await _premios(lav)] == [RewardStatus.DISPONIBLE]


async def test_eliminar_descarta_las_tarjetas_abiertas_y_dice_cuantas(lav):
    promo = await _promo(lav)
    await _cobrado(lav)
    assert await _fid(lav).delete_promo(promo.id) == 1
    assert await _avance(lav) == []
    assert await _fid(lav).list_promos() == []


async def test_ajustar_sellos_a_mano_pide_motivo_y_puede_completar(lav):
    promo = await _promo(lav)
    with pytest.raises(GuardFailedError):
        await _fid(lav).adjust(lav.cliente, promo.id, delta=4, reason="  ")
    await _fid(lav).adjust(lav.cliente, promo.id, delta=4, reason="tarjeta en papel")
    assert await _avance(lav) == [(4, 4, True)]
    assert len(await _premios(lav)) == 1


async def test_la_tarjeta_vencida_no_recibe_mas(lav):
    await _promo(lav, card_days=10)
    await _cobrado(lav)
    await _cobrado(lav, cuando=T + timedelta(days=30))
    vista = await _fid(lav).customer_loyalty(lav.cliente)
    assert [c.progress for c in vista.cards] == [1, 1]


async def test_la_regla_exige_los_datos_de_su_premio(lav):
    with pytest.raises(GuardFailedError):
        await _promo(lav, reward_kind=RewardKind.PORCENTAJE, reward_value=None)
    with pytest.raises(GuardFailedError):
        await _promo(lav, threshold=0)
    with pytest.raises(NotFoundError):
        await _promo(lav, service_ids=frozenset({uuid.uuid4()}))


# --- §3: el premio en los totales ------------------------------------------------


async def _con_descuento_de_premio(lav: Lavadero, value: int = 500_000):
    vale = await _fid(lav).grant_reward(
        customer_id=lav.cliente, kind=RewardKind.MONTO, value=value, reason="x"
    )
    return await _canjear(lav, await _trabajo(lav), vale)


async def test_el_detalle_la_caja_y_la_ficha_usan_el_total_con_premio(lav):
    job = await _con_descuento_de_premio(lav)
    esperado = PRECIO_FIJO - 500_000
    detalle = await lav.operacion.job_detail(job.id)
    assert (detalle.total_cents, detalle.balance_due_cents) == (esperado, esperado)
    dia = await lav.caja.day(T.date())
    assert (dia.invoiced_cents, dia.pending_cents) == (esperado, esperado)
    deudas = await lav.caja.debts(limit=50, offset=0)
    assert [d.row.balance_cents for d in deudas.lines] == [esperado]
    ficha = await lav.crm.get(lav.cliente)
    assert ficha.stats.debt_cents == esperado


async def test_cobrar_y_entregar_con_saldo_cero_no_pide_medio_de_pago(lav):
    vale = await _fid(lav).grant_reward(
        customer_id=lav.cliente, kind=RewardKind.PORCENTAJE, value=10_000, reason="x"
    )
    job = await _canjear(lav, await _trabajo(lav), vale)
    job = await lav.jobs.charge_and_deliver(job.id, idempotency_key=_k(), occurred_at=T)
    assert job.status == JobStatus.RETIRADO


async def test_cobrar_y_entregar_con_saldo_exige_el_medio(lav):
    job = await _trabajo(lav)
    with pytest.raises(GuardFailedError):
        await lav.jobs.charge_and_deliver(job.id, idempotency_key=_k(), occurred_at=T)


async def test_un_trabajo_gratis_no_habilita_retirar_con_deuda(lav):
    vale = await _fid(lav).grant_reward(
        customer_id=lav.cliente, kind=RewardKind.PORCENTAJE, value=10_000, reason="x"
    )
    await _canjear(lav, await _trabajo(lav), vale)
    deudor = await _trabajo(lav)
    with pytest.raises(GuardFailedError):
        await lav.jobs.pick_up(deudor.id, idempotency_key=_k(), occurred_at=T)
