"""Cliente de la Cloud API de Meta (7C.4): forma de cada pedido y clasificación de errores."""

import json
import logging
from collections.abc import Callable

import httpx
import pytest

from app.config.settings import get_settings
from app.infrastructure import meta_whatsapp as meta

TOKEN = "token-de-prueba"
APP_SECRET = "app-secret-de-prueba"


@pytest.fixture(autouse=True)
def app_de_meta(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "META_APP_ID", "111")
    monkeypatch.setattr(s, "META_APP_SECRET", APP_SECRET)
    monkeypatch.setattr(s, "META_GRAPH_VERSION", "v26.0")


def cliente(handler: Callable[[httpx.Request], httpx.Response]) -> meta.MetaClient:
    return meta.MetaClient(transport=httpx.MockTransport(handler))


def grabador(*respuestas: dict) -> tuple[meta.MetaClient, list[httpx.Request]]:
    pedidos: list[httpx.Request] = []
    pendientes = list(respuestas)

    def handler(request: httpx.Request) -> httpx.Response:
        pedidos.append(request)
        return httpx.Response(200, json=pendientes.pop(0))

    return cliente(handler), pedidos


def con_error(status: int, code: int, **extra: int) -> meta.MetaClient:
    cuerpo = {"error": {"code": code, "message": "detalle de Meta", **extra}}
    return cliente(lambda _: httpx.Response(status, json=cuerpo))


async def enviar(c: meta.MetaClient, **extra: str) -> str:
    return await c.send_template(
        "PNID", TOKEN, to="+5491100000000", name="carwash_premio", params=["a", "b"], **extra
    )


async def test_canjea_el_codigo_por_un_token_con_vencimiento():
    c, pedidos = grabador({"access_token": TOKEN, "expires_in": 3600})
    token = await c.exchange_code("codigo-corto")
    assert token.value == TOKEN and token.expires_at is not None
    url = pedidos[0].url
    assert url.path == "/v26.0/oauth/access_token"
    assert dict(url.params) == {
        "client_id": "111",
        "client_secret": APP_SECRET,
        "code": "codigo-corto",
    }


async def test_un_token_sin_vencimiento():
    c, _ = grabador({"access_token": TOKEN})
    assert (await c.exchange_code("x")).expires_at is None


async def test_el_secreto_no_queda_en_los_logs(caplog):
    caplog.set_level(logging.INFO)
    c, _ = grabador({"access_token": TOKEN})
    await c.exchange_code("codigo-corto")
    assert APP_SECRET not in caplog.text and "codigo-corto" not in caplog.text


async def test_numeros_de_la_cuenta():
    c, pedidos = grabador(
        {"data": [{"id": "1", "display_phone_number": "+54 9 11 0000-0000", "verified_name": "L"}]}
    )
    numeros = await c.phone_numbers("WABA", TOKEN)
    assert numeros == [meta.PhoneNumber("1", "+54 9 11 0000-0000", "L")]
    assert pedidos[0].url.path == "/v26.0/WABA/phone_numbers"
    assert pedidos[0].headers["authorization"] == f"Bearer {TOKEN}"


async def test_suscribir_registrar_y_sincronizar():
    c, pedidos = grabador(*[{"success": True}] * 5)
    await c.subscribe("WABA", TOKEN)
    await c.unsubscribe("WABA", TOKEN)
    await c.register("PNID", TOKEN, "123456")
    await c.sync_coexistence("PNID", TOKEN)
    assert [(p.method, p.url.path) for p in pedidos] == [
        ("POST", "/v26.0/WABA/subscribed_apps"),
        ("DELETE", "/v26.0/WABA/subscribed_apps"),
        ("POST", "/v26.0/PNID/register"),
        ("POST", "/v26.0/PNID/smb_app_data"),
        ("POST", "/v26.0/PNID/smb_app_data"),
    ]
    assert json.loads(pedidos[2].content) == {"messaging_product": "whatsapp", "pin": "123456"}
    assert [json.loads(p.content)["sync_type"] for p in pedidos[3:]] == [
        "smb_app_state_sync",
        "history",
    ]


async def test_la_muestra_de_la_plantilla_usa_la_carga_reanudable():
    c, pedidos = grabador({"id": "upload:ABC?sig=1"}, {"h": "asa"})
    assert await c.upload_sample(b"png", TOKEN) == "asa"
    assert pedidos[0].url.path == "/v26.0/111/uploads"
    assert dict(pedidos[0].url.params) == {"file_length": "3", "file_type": "image/png"}
    assert pedidos[1].url.path == "/v26.0/upload:ABC"
    assert dict(pedidos[1].url.params) == {"sig": "1"}  # el id va tal como lo manda Meta
    assert pedidos[1].headers["authorization"] == f"OAuth {TOKEN}"
    assert pedidos[1].headers["file_offset"] == "0"
    assert pedidos[1].content == b"png"


async def test_crear_y_listar_plantillas():
    c, pedidos = grabador(
        {"id": "9"},
        {"data": [{"name": "n", "status": "APPROVED", "category": "UTILITY", "language": "es_AR"}]},
    )
    await c.create_template("WABA", TOKEN, {"name": "n"})
    assert await c.templates("WABA", TOKEN) == [meta.Template("n", "es_AR", "APPROVED", "UTILITY")]
    assert [p.url.path for p in pedidos] == ["/v26.0/WABA/message_templates"] * 2


async def test_una_plantilla_que_ya_existe_no_es_un_error():
    await con_error(400, 100, error_subcode=2388024).create_template("WABA", TOKEN, {})
    with pytest.raises(meta.MetaRejected):
        await con_error(400, 100).create_template("WABA", TOKEN, {})


async def test_sube_la_imagen_y_manda_la_plantilla():
    c, pedidos = grabador({"id": "media-1"}, {"messages": [{"id": "wamid.1"}]})
    assert await c.upload_media("PNID", TOKEN, b"png") == "media-1"
    assert await enviar(c, image_id="media-1") == "wamid.1"
    assert pedidos[0].url.path == "/v26.0/PNID/media"
    assert b'name="messaging_product"' in pedidos[0].content
    assert b"image/png" in pedidos[0].content
    assert json.loads(pedidos[1].content) == {
        "messaging_product": "whatsapp",
        "to": "+5491100000000",
        "type": "template",
        "template": {
            "name": "carwash_premio",
            "language": {"code": "es_AR"},
            "components": [
                {"type": "header", "parameters": [{"type": "image", "image": {"id": "media-1"}}]},
                {
                    "type": "body",
                    "parameters": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}],
                },
            ],
        },
    }


@pytest.mark.parametrize(
    ("status", "code", "clase"),
    [
        (401, 190, meta.MetaAuthError),
        (400, 132001, meta.MetaTemplateUnavailable),
        (400, 132015, meta.MetaTemplateUnavailable),
        (400, 131042, meta.MetaPaymentError),
        (400, 4, meta.MetaRetryable),
        (400, 80007, meta.MetaRetryable),
        (400, 130429, meta.MetaRetryable),
        (400, 131048, meta.MetaRetryable),
        (400, 131056, meta.MetaRetryable),
        (400, 131064, meta.MetaRetryable),
        (429, 1, meta.MetaRetryable),
        (503, 1, meta.MetaRetryable),
        (400, 131026, meta.MetaRejected),
    ],
)
async def test_cada_error_por_su_codigo(status, code, clase):
    with pytest.raises(clase) as error:
        await enviar(con_error(status, code))
    assert type(error.value) is clase and error.value.code == code
    assert "detalle de Meta" not in str(error.value) and TOKEN not in str(error.value)


def falla_de_red(excepcion: type[httpx.TransportError]) -> meta.MetaClient:
    def handler(request: httpx.Request) -> httpx.Response:
        raise excepcion("x", request=request)

    return cliente(handler)


@pytest.mark.parametrize("excepcion", [httpx.ConnectError, httpx.ConnectTimeout])
async def test_si_no_llego_a_salir_se_reintenta(excepcion):
    with pytest.raises(meta.MetaRetryable):
        await enviar(falla_de_red(excepcion))


@pytest.mark.parametrize("excepcion", [httpx.ReadTimeout, httpx.ReadError, httpx.WriteTimeout])
async def test_una_respuesta_perdida_al_enviar_es_incierta(excepcion):
    with pytest.raises(meta.MetaUncertain):
        await enviar(falla_de_red(excepcion))


async def test_una_respuesta_perdida_fuera_del_envio_se_reintenta():
    with pytest.raises(meta.MetaRetryable):
        await falla_de_red(httpx.ReadTimeout).templates("WABA", TOKEN)


async def test_un_exito_sin_id_de_mensaje_es_incierto():
    with pytest.raises(meta.MetaUncertain):
        await enviar(cliente(lambda _: httpx.Response(200, content=b"<html>")))


async def test_el_error_no_arrastra_el_pedido():
    """La excepción de `httpx` lleva la URL, y la del canje lleva el app secret."""
    with pytest.raises(meta.MetaError) as error:
        await falla_de_red(httpx.ConnectError).exchange_code("codigo-corto")
    assert error.value.__cause__ is None and error.value.__suppress_context__


@pytest.mark.parametrize("code", [0, 10, 200, 299, 131005])
async def test_un_permiso_retirado_pide_reconectar(code):
    """Meta no usa solo 190 cuando el negocio saca el permiso."""
    with pytest.raises(meta.MetaAuthError):
        await enviar(con_error(403, code))


async def test_si_una_sincronizacion_ya_estaba_hecha_igual_se_hace_la_otra():
    pedidos: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        pedidos.append(request)
        if len(pedidos) == 1:
            return httpx.Response(400, json={"error": {"code": 100}})
        return httpx.Response(200, json={"success": True})

    with pytest.raises(meta.MetaRejected):
        await cliente(handler).sync_coexistence("PNID", TOKEN)
    assert len(pedidos) == 2


async def test_la_lista_de_plantillas_sigue_las_paginas():
    def fila(nombre: str) -> dict:
        return {"name": nombre, "status": "APPROVED", "category": "UTILITY", "language": "es_AR"}

    c, pedidos = grabador(
        {"data": [fila("a")], "paging": {"cursors": {"after": "C1"}, "next": "https://otra"}},
        {"data": [fila("b")], "paging": {"cursors": {"after": "C2"}}},
    )
    assert [t.name for t in await c.templates("WABA", TOKEN)] == ["a", "b"]
    assert pedidos[1].url.params["after"] == "C1"
    assert pedidos[1].url.host == pedidos[0].url.host  # el token no se manda a `next`
