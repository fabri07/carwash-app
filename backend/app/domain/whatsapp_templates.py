"""Las dos plantillas que la app crea en la cuenta de cada negocio (FASE-7C-CONTRATO §5).

Meta no admite una variable al principio ni al final del texto, y pide un ejemplo por variable.
"""

from dataclasses import dataclass
from typing import Any

from app.domain.enums import NotificationKind

LANGUAGE = "es_AR"
CATEGORY = "UTILITY"
_OPT_OUT = "Respondé BAJA para no recibir más avisos."


@dataclass(frozen=True)
class MessageTemplate:
    name: str
    body: str
    example: tuple[str, ...]
    #: Lleva la imagen de la tarjeta en la cabecera.
    image: bool


TEMPLATES: dict[NotificationKind, MessageTemplate] = {
    NotificationKind.TARJETA: MessageTemplate(
        name="carwash_tarjeta",
        body=("Hola {{1}}, ya tenés tu tarjeta en {{2}}: llevás {{3}} de {{4}}. " f"{_OPT_OUT}"),
        example=("Ana", "Lavadero Ejemplo", "1", "5 visitas"),
        image=True,
    ),
    NotificationKind.PREMIO: MessageTemplate(
        name="carwash_premio",
        body=(
            "Hola {{1}}, tenés un premio en {{2}}: {{3}}. Tu código es {{4}} y vale hasta "
            f"{{{{5}}}}. {_OPT_OUT}"
        ),
        example=("Ana", "Lavadero Ejemplo", "Lavado gratis", "PX-EJEMPLO", "01/03/2027"),
        image=False,
    ),
}


def template_spec(kind: NotificationKind, header_handle: str | None) -> dict[str, Any]:
    """El cuerpo que pide `POST /{waba}/message_templates`."""
    template = TEMPLATES[kind]
    components: list[dict[str, Any]] = []
    if template.image:
        components.append(
            {"type": "HEADER", "format": "IMAGE", "example": {"header_handle": [header_handle]}}
        )
    components.append(
        {"type": "BODY", "text": template.body, "example": {"body_text": [list(template.example)]}}
    )
    return {
        "name": template.name,
        "language": LANGUAGE,
        "category": CATEGORY,
        "components": components,
    }
