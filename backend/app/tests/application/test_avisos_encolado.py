"""Qué avisos se encolan desde fidelidad (FASE-7C-CONTRATO §5, enmienda 7C.4)."""

import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.application.services import notifications
from app.domain.enums import EarnType, NotificationKind, NotificationStatus, RewardKind
from app.persistence.models import LoyaltyCard, Reward
from app.persistence.models.whatsapp import Notification, WhatsappAccount
from app.tests.application._armado import Lavadero, armar
from app.tests.application.test_fidelidad_service import _anular_cobro, _cobrado, _fid, _promo
from app.tests.application.test_sorteos_service import DESPUES, _sorteo, _srv

TARJETA, PREMIO = NotificationKind.TARJETA, NotificationKind.PREMIO


@pytest_asyncio.fixture
async def lav(db_session) -> Lavadero:
    return await armar(db_session)


async def _conectar(lav: Lavadero) -> None:
    lav.session.add(
        WhatsappAccount(
            tenant_id=lav.tenant_id,
            waba_id=f"W-{uuid.uuid4()}",
            phone_number_id=f"P-{uuid.uuid4()}",
            display_phone="+54 9 11 0000-0000",
            verified_name="Prueba",
            token_encrypted="cifrado",
            templates={},
        )
    )
    await lav.session.flush()


async def _avisos(lav: Lavadero) -> list[Notification]:
    filas = await lav.session.scalars(
        select(Notification).order_by(Notification.created_at, Notification.id)
    )
    return list(filas.all())


async def _tipos(lav: Lavadero) -> list[NotificationKind]:
    return sorted(a.kind for a in await _avisos(lav))


async def test_el_primer_sello_avisa_una_sola_vez(lav):
    await _conectar(lav)
    await _promo(lav)
    await _cobrado(lav)
    assert await _tipos(lav) == [TARJETA]
    (aviso,) = await _avisos(lav)
    assert aviso.customer_id == lav.cliente and aviso.card_id is not None
    assert aviso.status == NotificationStatus.PENDIENTE and aviso.attempts == 0
    await _cobrado(lav)
    assert await _tipos(lav) == [TARJETA]


async def test_sin_cuenta_conectada_no_se_encola(lav):
    await _promo(lav)
    await _cobrado(lav)
    assert await _avisos(lav) == []


async def test_volver_a_sincronizar_no_duplica(lav):
    await _conectar(lav)
    await _promo(lav)
    await _cobrado(lav)
    await _fid(lav).recalculate(lav.cliente)
    assert await _tipos(lav) == [TARJETA]


async def test_completar_la_tarjeta_avisa_el_premio(lav):
    await _conectar(lav)
    await _promo(lav, threshold=2)
    await _cobrado(lav)
    await _cobrado(lav)
    assert await _tipos(lav) == [PREMIO, TARJETA]


async def test_un_importe_que_llena_varias_tarjetas_manda_un_solo_aviso_de_tarjeta(lav):
    await _conectar(lav)
    await _promo(
        lav,
        earn=EarnType.GASTO,
        threshold=600_000,
        reward_kind=RewardKind.PORCENTAJE,
        reward_value=2_000,
        reward_service_id=None,
    )
    await _cobrado(lav)  # 2.000.000: tres completas y una abierta
    assert await _tipos(lav) == [PREMIO] * 3 + [TARJETA]
    abierta = next(a for a in await _avisos(lav) if a.kind == TARJETA)
    card = await lav.session.get(LoyaltyCard, abierta.card_id)
    assert card.completed_at is None


async def test_la_tarjeta_que_nace_completa_avisa_solo_el_premio(lav):
    await _conectar(lav)
    await _promo(lav, threshold=1)
    await _cobrado(lav)
    assert await _tipos(lav) == [PREMIO]


async def test_un_regalo(lav):
    await _conectar(lav)
    datos = {"kind": RewardKind.TEXTO, "text": "Un aromatizante", "reason": "atención"}
    await _fid(lav).grant_reward(customer_id=None, transferable=True, **datos)
    assert await _avisos(lav) == []
    regalo = await _fid(lav).grant_reward(customer_id=lav.cliente, **datos)
    (aviso,) = await _avisos(lav)
    assert (aviso.kind, aviso.reward_id) == (PREMIO, regalo.id)


async def test_un_sorteo(lav):
    await _conectar(lav)
    await _cobrado(lav)
    sorteo = await _sorteo(lav)
    sorteado = await _srv(lav).draw(sorteo.id, now=DESPUES)
    (aviso,) = await _avisos(lav)
    assert (aviso.kind, aviso.reward_id) == (PREMIO, sorteado.reward_id)


@pytest.mark.parametrize(
    ("antes", "despues"),
    [
        (NotificationStatus.CANCELADO, NotificationStatus.PENDIENTE),
        (NotificationStatus.ENVIADO, NotificationStatus.ENVIADO),
        (NotificationStatus.FALLIDO, NotificationStatus.FALLIDO),
    ],
)
async def test_un_premio_revivido(lav, antes, despues):
    await _conectar(lav)
    datos = {"kind": RewardKind.TEXTO, "text": "x", "reason": "y"}
    premio = await _fid(lav).grant_reward(customer_id=lav.cliente, **datos)
    (aviso,) = await _avisos(lav)
    aviso.status, aviso.attempts, aviso.last_error = antes, 3, "PREMIO_ANULADO"
    await lav.session.flush()
    await notifications.enqueue(
        lav.session, lav.tenant_id, PREMIO, customer_id=lav.cliente, reward_id=premio.id
    )
    (aviso,) = await _avisos(lav)
    assert aviso.status == despues
    assert aviso.attempts == (0 if despues != antes else 3)


async def test_si_encolar_falla_el_sello_queda(lav, monkeypatch):
    await _conectar(lav)
    await _promo(lav, threshold=1)

    async def romper(*args, **kwargs):
        # Un error de base de verdad: sin el SAVEPOINT se llevaría la transacción entera.
        lav.session.add(Notification(tenant_id=lav.tenant_id))
        await lav.session.flush()

    monkeypatch.setattr(notifications, "_upsert", romper)
    await _cobrado(lav)
    assert await _avisos(lav) == []
    assert len((await lav.session.scalars(select(Reward))).all()) == 1


async def test_corregir_un_cobro_no_vuelve_a_avisar_la_tarjeta(lav):
    await _conectar(lav)
    await _promo(lav)
    job = await _cobrado(lav)
    (aviso,) = await _avisos(lav)
    aviso.status = NotificationStatus.ENVIADO
    await _anular_cobro(lav, job)
    await _cobrado(lav)
    assert await _tipos(lav) == [TARJETA]


async def test_si_el_aviso_no_habia_salido_la_tarjeta_corregida_si_avisa(lav):
    await _conectar(lav)
    await _promo(lav)
    job = await _cobrado(lav)
    await _anular_cobro(lav, job)
    await _cobrado(lav)
    assert await _tipos(lav) == [TARJETA, TARJETA]  # el worker cancela el de la anulada


async def test_despues_de_completarla_la_tarjeta_siguiente_vuelve_a_avisar(lav):
    await _conectar(lav)
    await _promo(lav, threshold=2)
    job = await _cobrado(lav)
    (aviso,) = await _avisos(lav)
    aviso.status = NotificationStatus.ENVIADO
    await _anular_cobro(lav, job)
    for _ in range(3):  # completa la corregida y abre otra
        await _cobrado(lav)
    assert (await _tipos(lav)).count(TARJETA) == 2
