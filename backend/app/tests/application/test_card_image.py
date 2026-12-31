"""La imagen de la tarjeta que viaja por WhatsApp (7C.4)."""

import io
from datetime import date
from typing import Any

from PIL import Image

from app.application.services import card_image
from app.application.services.card_image import render_card
from app.domain.enums import RewardKind
from app.domain.loyalty import reward_label


def _png(**cambios: Any) -> bytes:
    datos: dict[str, Any] = {
        "business": "Lavadero Prueba",
        "customer_first_name": "Ñandú",
        "progress": 1,
        "threshold": 5,
        "reward_label": "Lavado gratis",
        "expires_on": date(2027, 3, 1),
    } | cambios
    return render_card(**datos)


def _abrir(png: bytes) -> Image.Image:
    return Image.open(io.BytesIO(png)).convert("RGB")


def test_es_un_png_de_1125_por_600():
    imagen = Image.open(io.BytesIO(_png()))
    assert imagen.format == "PNG" and imagen.size == (1125, 600)


def test_el_avance_se_ve():
    assert _png(progress=1) != _png(progress=2)
    por_plata = {"by_spend": True, "threshold": 5_000_000}
    assert _png(progress=100_000, **por_plata) != _png(progress=4_000_000, **por_plata)


def test_muchas_visitas_o_mucha_plata_entran():
    assert _abrir(_png(threshold=500, progress=499)).size == (1125, 600)
    assert _abrir(_png(by_spend=True, threshold=10**12, progress=10**13)).size == (1125, 600)


def test_la_enie_se_dibuja():
    assert _png(customer_first_name="Ñandú") != _png(customer_first_name="Nandu")


def test_un_texto_larguisimo_no_se_sale():
    imagen = _abrir(
        _png(
            business="Lavadero " * 40,
            customer_first_name="Maximiliano" * 20,
            reward_label="Encerado completo " * 30,
        )
    )
    margen = imagen.crop((1100, 0, 1125, 600))
    liso = _abrir(_png()).crop((1100, 0, 1125, 600))
    assert margen.tobytes() == liso.tobytes()


def test_usa_la_paleta_del_negocio():
    assert _png(palette="default") != _png(palette="terracota")
    assert _png(palette="no-existe") == _png(palette="default")


def test_como_se_nombra_cada_premio():
    assert reward_label(RewardKind.SERVICIO_GRATIS, service_name="Lavado") == "Lavado gratis"
    assert reward_label(RewardKind.PORCENTAJE, value=1500) == "15 % de descuento"
    assert reward_label(RewardKind.PORCENTAJE, value=1250) == "12,5 % de descuento"
    assert reward_label(RewardKind.MONTO, value=500_000) == "$ 5.000 de descuento"
    assert reward_label(RewardKind.TEXTO, text="Un aromatizante") == "Un aromatizante"


def test_los_saltos_de_linea_no_rompen_la_imagen():
    """La API admite un premio de texto de varias líneas."""
    assert _abrir(_png(reward_label="Perfumito\ny café", business="Lava\ndero")).size == (1125, 600)


def test_sin_nombre_la_tarjeta_es_tuya(monkeypatch):
    escrito: list[str] = []
    monkeypatch.setattr(card_image, "_line", lambda draw, y, texto, *_: escrito.append(texto))
    _png(customer_first_name="")
    assert "Tu tarjeta" in escrito and not any("Tarjeta de" in t for t in escrito)
