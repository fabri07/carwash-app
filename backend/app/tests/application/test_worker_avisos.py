"""El worker que manda los avisos (FASE-7C-CONTRATO §5, enmienda 7C.4)."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.application.services import notification_sender
from app.application.services.consent_service import ConsentService
from app.application.services.notification_sender import RETRY_DELAYS, run_once
from app.application.services.operation_service import NO_NAME
from app.cli.notification_worker import serve_health
from app.config.settings import get_settings
from app.domain.enums import (
    ConsentSource,
    EarnType,
    NotificationKind,
    NotificationStatus,
    RewardKind,
)
from app.infrastructure import meta_whatsapp as meta
from app.infrastructure.secret_box import seal
from app.persistence.models import Customer, LoyaltyCard, Reward
from app.persistence.models.whatsapp import Notification, WhatsappAccount
from app.tests.application._armado import Lavadero, armar
from app.tests.application._meta_falso import TOKEN, MetaFalso
from app.tests.application.test_fidelidad_service import _cobrado, _fid, _promo
from app.tests.conftest import SameSession

APROBADAS = {
    kind: {"name": name, "status": "APPROVED", "category": "UTILITY"}
    for kind, name in (("TARJETA", "carwash_tarjeta"), ("PREMIO", "carwash_premio"))
}


@pytest.fixture(autouse=True)
def clave(monkeypatch):
    monkeypatch.setattr(
        get_settings(), "CREDENTIALS_ENCRYPTION_KEY", Fernet.generate_key().decode()
    )


@pytest_asyncio.fixture
async def lav(db_session) -> Lavadero:
    return await armar(db_session)


async def _conectar(lav: Lavadero, **cambios) -> WhatsappAccount:
    cuenta = WhatsappAccount(
        tenant_id=lav.tenant_id,
        waba_id=f"W-{uuid.uuid4()}",
        phone_number_id="PNID-1",
        display_phone="+54 9 11 0000-0000",
        verified_name="Prueba",
        token_encrypted=seal(TOKEN),
        templates={k: dict(v) for k, v in APROBADAS.items()},
        **cambios,
    )
    lav.session.add(cuenta)
    await lav.session.flush()
    return cuenta


async def _permiso(lav: Lavadero, granted: bool = True) -> None:
    cliente = await lav.session.get(Customer, lav.cliente)
    servicio = ConsentService(lav.session, lav.tenant_id, lav.owner_id)
    assert cliente is not None
    await servicio.record(cliente, granted, ConsentSource.FICHA)


async def _premio(lav: Lavadero, **extra) -> Reward:
    return await _fid(lav).grant_reward(
        customer_id=lav.cliente, kind=RewardKind.TEXTO, text="Un\naromatizante", reason="y", **extra
    )


async def _listo(lav: Lavadero, **cuenta) -> Notification:
    """Cuenta conectada, permiso dado y un premio regalado en la cola."""
    await _conectar(lav, **cuenta)
    await _permiso(lav)
    await _premio(lav)
    return await _aviso(lav)


async def _aviso(lav: Lavadero) -> Notification:
    (aviso,) = (await lav.session.scalars(select(Notification))).all()
    return aviso


def _ahora(**delta) -> datetime:
    return datetime.now(UTC) + timedelta(seconds=1) + timedelta(**delta)


async def _correr(lav: Lavadero, falso: MetaFalso, now: datetime | None = None) -> int:
    client = cast(meta.MetaClient, falso)
    return await run_once(lambda: SameSession(lav.session), client, now=now or _ahora())


async def test_manda_el_premio(lav):
    aviso = await _listo(lav)
    falso = MetaFalso()
    assert await _correr(lav, falso) == 1
    await lav.session.refresh(aviso)
    assert aviso.status == NotificationStatus.ENVIADO and aviso.meta_message_id == "wamid.1"
    (envio,) = falso.enviados
    cliente = await lav.session.get(Customer, lav.cliente)
    premio = await lav.session.get(Reward, aviso.reward_id)
    assert envio["to"] == cliente.phone_e164 and envio["name"] == "carwash_premio"
    assert envio["params"] == [
        "Cliente",
        "Lavadero sintético",
        "Un aromatizante",  # Meta no admite saltos de línea en una variable
        premio.code,
        "sin fecha límite",
    ]
    assert await _correr(lav, falso) == 0 and len(falso.enviados) == 1


async def test_manda_la_tarjeta_con_su_imagen(lav):
    await _conectar(lav)
    await _permiso(lav)
    await _promo(lav)
    await _cobrado(lav)
    falso = MetaFalso()
    await _correr(lav, falso)
    assert falso.nombres() == ["upload_media", "send_template"]
    (envio,) = falso.enviados
    assert envio["image_id"] == "media-1"
    assert envio["params"] == ["Cliente", "Lavadero sintético", "1", "4 visitas"]


async def test_en_una_promo_por_plata_van_importes(lav):
    await _conectar(lav)
    await _permiso(lav)
    await _promo(
        lav,
        earn=EarnType.GASTO,
        threshold=5_000_000,
        reward_kind=RewardKind.PORCENTAJE,
        reward_value=1_000,
        reward_service_id=None,
    )
    await _cobrado(lav)
    falso = MetaFalso()
    await _correr(lav, falso)
    assert falso.enviados[0]["params"][2:] == ["$ 20.000", "$ 50.000"]


async def test_reintenta_cinco_veces_con_sus_plazos_y_despues_falla(lav):
    aviso = await _listo(lav)
    falso = MetaFalso()
    falso.fallas["send_template"] = meta.MetaRetryable(130429)
    assert RETRY_DELAYS == (60, 300, 1800, 7200, 43200)
    momento = _ahora()
    for intento, espera in enumerate(RETRY_DELAYS, start=1):
        await _correr(lav, falso, momento)
        await lav.session.refresh(aviso)
        assert (aviso.status, aviso.attempts) == (NotificationStatus.PENDIENTE, intento)
        # Antes del plazo no se toca.
        antes = momento + timedelta(seconds=espera - 1)
        assert await _correr(lav, falso, antes) == 0
        momento += timedelta(seconds=espera + 1)  # la hora de la vuelta avanza sola
    await _correr(lav, falso, momento)
    await lav.session.refresh(aviso)
    assert aviso.status == NotificationStatus.FALLIDO and aviso.last_error == "130429"
    assert falso.nombres().count("send_template") == 6


@pytest.mark.parametrize(
    ("falla", "estado", "problema", "motivo"),
    [
        (meta.MetaRejected(131026), NotificationStatus.FALLIDO, None, "131026"),
        (meta.MetaPaymentError(131042), NotificationStatus.FALLIDO, "PAYMENT", "131042"),
        (meta.MetaUncertain(), NotificationStatus.INCIERTO, None, "SIN_RESPUESTA"),
        (meta.MetaAuthError(190), NotificationStatus.PENDIENTE, "RECONNECT", "SIN_CONEXION"),
        (
            meta.MetaTemplateUnavailable(132015),
            NotificationStatus.PENDIENTE,
            None,
            "PLANTILLA_SIN_APROBAR",
        ),
    ],
)
async def test_cada_falla_de_meta(lav, falla, estado, problema, motivo):
    aviso = await _listo(lav)
    falso = MetaFalso()
    falso.fallas["send_template"] = falla
    await _correr(lav, falso)
    await lav.session.refresh(aviso)
    assert (aviso.status, aviso.attempts, aviso.last_error) == (estado, 0, motivo)
    cuenta = await lav.session.scalar(select(WhatsappAccount))
    assert cuenta.problem == problema
    await _correr(lav, falso)  # nada sale de nuevo enseguida
    assert falso.nombres().count("send_template") == 1


async def test_un_envio_que_quedo_colgado_no_se_repite(lav):
    aviso = await _listo(lav)
    aviso.status, aviso.locked_at = NotificationStatus.ENVIANDO, _ahora(minutes=-11)
    await lav.session.flush()
    falso = MetaFalso()
    await _correr(lav, falso)
    await lav.session.refresh(aviso)
    assert aviso.status == NotificationStatus.INCIERTO and falso.llamadas == []


async def _anular_premio(lav, aviso):
    await _fid(lav).void_reward(aviso.reward_id, reason="x")


async def _vencer_premio(lav, aviso):
    premio = await lav.session.get(Reward, aviso.reward_id)
    premio.expires_on = (datetime.now(UTC) - timedelta(days=3)).date()


async def _retirar_permiso(lav, aviso):
    await _permiso(lav, False)


async def _cambiar_telefono(lav, aviso):
    (await lav.session.get(Customer, lav.cliente)).phone_e164 = "+5493510000999"


async def _sacar_telefono(lav, aviso):
    (await lav.session.get(Customer, lav.cliente)).phone_e164 = None


@pytest.mark.parametrize(
    ("cambio", "motivo"),
    [
        (_anular_premio, "PREMIO_NO_DISPONIBLE"),
        (_vencer_premio, "PREMIO_VENCIDO"),
        (_retirar_permiso, "SIN_PERMISO"),
        (_cambiar_telefono, "SIN_PERMISO"),
        (_sacar_telefono, "SIN_TELEFONO"),
    ],
)
async def test_lo_que_ya_no_corresponde_se_cancela(lav, cambio, motivo):
    aviso = await _listo(lav)
    await cambio(lav, aviso)
    await lav.session.flush()
    falso = MetaFalso()
    await _correr(lav, falso)
    await lav.session.refresh(aviso)
    assert (aviso.status, aviso.last_error) == (NotificationStatus.CANCELADO, motivo)
    assert falso.llamadas == []


async def test_la_tarjeta_ya_completa_no_se_avisa(lav):
    await _conectar(lav)
    await _permiso(lav)
    await _promo(lav, threshold=2)
    await _cobrado(lav)
    await _cobrado(lav)
    falso = MetaFalso()
    await _correr(lav, falso)
    tarjeta = await lav.session.scalar(
        select(Notification).where(Notification.kind == NotificationKind.TARJETA)
    )
    assert (tarjeta.status, tarjeta.last_error) == (NotificationStatus.CANCELADO, "TARJETA_CERRADA")
    assert [e["name"] for e in falso.enviados] == ["carwash_premio"]
    assert (await lav.session.get(LoyaltyCard, tarjeta.card_id)).completed_at is not None


async def test_con_el_token_vencido_los_avisos_esperan_y_a_los_7_dias_se_cancelan(lav):
    aviso = await _listo(lav, token_expires_at=_ahora(days=-1))
    falso = MetaFalso()
    await _correr(lav, falso)
    await lav.session.refresh(aviso)
    assert (aviso.status, aviso.attempts) == (NotificationStatus.PENDIENTE, 0)
    assert (await lav.session.scalar(select(WhatsappAccount))).problem == "RECONNECT"
    await _correr(lav, falso, _ahora(days=8))
    await lav.session.refresh(aviso)
    assert (aviso.status, aviso.last_error) == (NotificationStatus.CANCELADO, "SIN_CONEXION")
    assert falso.llamadas == []


async def test_una_plantilla_sin_aprobar_se_consulta_y_se_espera(lav):
    aviso = await _listo(lav)
    cuenta = await lav.session.scalar(select(WhatsappAccount))
    cuenta.templates = {k: {**v, "status": "PENDING"} for k, v in APROBADAS.items()}
    await lav.session.flush()
    falso = MetaFalso()
    falso.plantillas = {
        "carwash_premio": meta.Template("carwash_premio", "es_AR", "PENDING", "UTILITY")
    }
    await _correr(lav, falso)
    await lav.session.refresh(aviso)
    assert (aviso.status, aviso.attempts) == (NotificationStatus.PENDIENTE, 0)
    assert falso.nombres() == ["templates"]
    # Una hora después Meta ya la aprobó: sale sin que nadie toque nada.
    falso.plantillas = {
        "carwash_premio": meta.Template("carwash_premio", "es_AR", "APPROVED", "MARKETING")
    }
    await _correr(lav, falso, _ahora(hours=1, minutes=1))
    await lav.session.refresh(aviso)
    assert aviso.status == NotificationStatus.ENVIADO


async def test_sin_cuenta_se_cancela(lav):
    aviso = await _listo(lav)
    cuenta = await lav.session.scalar(select(WhatsappAccount))
    cuenta.voided_at, cuenta.void_reason = datetime.now(UTC), "DESACTIVADO"
    await lav.session.flush()
    await _correr(lav, MetaFalso())
    await lav.session.refresh(aviso)
    assert (aviso.status, aviso.last_error) == (NotificationStatus.CANCELADO, "DESCONECTADO")


async def test_un_error_nuestro_antes_de_enviar_cuenta_como_intento(lav):
    aviso = await _listo(lav)

    class Roto(MetaFalso):
        async def send_template(self, *a, **kw):
            raise RuntimeError("boom")

    await _correr(lav, Roto())
    await lav.session.refresh(aviso)
    # Se había llamado a Meta: no se sabe si salió.
    assert aviso.status == NotificationStatus.INCIERTO


async def test_el_worker_responde_health():
    servidor = await serve_health(0)
    puerto = servidor.sockets[0].getsockname()[1]
    try:
        lector, escritor = await asyncio.open_connection("127.0.0.1", puerto)
        escritor.write(b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n")
        await escritor.drain()
        respuesta = await lector.read()
        escritor.close()
    finally:
        servidor.close()
        await servidor.wait_closed()
    assert respuesta.startswith(b"HTTP/1.1 200") and b'"status":"ok"' in respuesta


async def test_un_token_revocado_con_la_plantilla_pendiente_pide_reconectar(lav):
    aviso = await _listo(lav)
    cuenta = await lav.session.scalar(select(WhatsappAccount))
    cuenta.templates = {k: {**v, "status": "PENDING"} for k, v in APROBADAS.items()}
    await lav.session.flush()
    falso = MetaFalso()
    falso.fallas["templates"] = meta.MetaAuthError(190)
    await _correr(lav, falso)
    await lav.session.refresh(aviso)
    assert (aviso.status, aviso.last_error) == (NotificationStatus.PENDIENTE, "SIN_CONEXION")
    assert cuenta.problem == "RECONNECT"


async def test_en_una_vuelta_larga_la_hora_avanza(lav, monkeypatch):
    """Si no, lo tomado al final nace «colgado» y otro worker lo daría por perdido."""
    await _listo(lav)
    await _premio(lav)
    reloj = [0.0]
    monkeypatch.setattr(notification_sender, "monotonic", lambda: reloj[0])
    tomados: list[datetime] = []

    class Lento(MetaFalso):
        async def send_template(self, *a, **kw):
            filas = await lav.session.scalars(
                select(Notification).where(Notification.status == NotificationStatus.ENVIANDO)
            )
            tomados.extend(f.locked_at for f in filas.all())
            reloj[0] += 700
            return await super().send_template(*a, **kw)

    await _correr(lav, Lento())
    primero, segundo = (t.replace(tzinfo=UTC) for t in tomados)
    assert segundo - primero == timedelta(seconds=700)


async def test_al_apagarse_no_toma_otro_aviso(lav):
    await _listo(lav)
    await _premio(lav)
    falso = MetaFalso()
    client = cast(meta.MetaClient, falso)
    tomados = await run_once(
        lambda: SameSession(lav.session), client, now=_ahora(), stop=lambda: bool(falso.enviados)
    )
    assert tomados == 1 and len(falso.enviados) == 1


async def test_sin_nombre_no_se_saluda_con_sin(lav):
    cliente = await lav.session.get(Customer, lav.cliente)
    cliente.name = NO_NAME
    await _listo(lav)
    falso = MetaFalso()
    await _correr(lav, falso)
    assert falso.enviados[0]["params"][0] == "qué tal"


async def test_esperando_aprobacion_se_pregunta_una_vez_por_vuelta(lav):
    await _conectar(lav)
    cuenta = await lav.session.scalar(select(WhatsappAccount))
    cuenta.templates = {}
    await _permiso(lav)
    for _ in range(3):
        await _premio(lav)
    falso = MetaFalso()
    assert await _correr(lav, falso) == 3
    assert falso.nombres() == ["templates"]
    await _correr(lav, falso, _ahora(hours=2))
    assert falso.nombres() == ["templates"] * 2  # la vuelta siguiente vuelve a preguntar


async def test_al_aprobarse_las_plantillas_se_borra_el_aviso_de_la_cuenta(lav):
    await _listo(lav, problem="TEMPLATES")
    cuenta = await lav.session.scalar(select(WhatsappAccount))
    cuenta.templates = {}
    falso = MetaFalso()
    for nombre in ("carwash_tarjeta", "carwash_premio"):
        falso.plantillas[nombre] = meta.Template(nombre, "es_AR", "APPROVED", "UTILITY")
    await _correr(lav, falso)
    await lav.session.refresh(cuenta)
    assert cuenta.problem is None
