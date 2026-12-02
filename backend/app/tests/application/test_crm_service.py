"""Clientes y vehículos de la F7 — FASE-7-CONTRATO §3.3, §5.3 a §5.5 (A9 a A11). Datos sintéticos.

Las cuentas están hechas a mano: el lavado vale `PRECIO_FIJO` ($ 20.000).
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio

from app.application.services.crm_service import (
    CrmService,
    InvalidPhoneInputError,
    PhoneTakenError,
    PlateTakenError,
)
from app.application.services.customer_service import CustomerService, VehicleService
from app.application.services.errors import NotFoundError
from app.application.services.vehicle_catalog_service import VehicleCatalogService
from app.domain.enums import Channel, JobStatus
from app.domain.exceptions import GuardFailedError
from app.domain.vehicle_catalog import VehicleBodyType
from app.tests.application._armado import PRECIO_FIJO, Lavadero, T, armar

LIMITE = {"limit": 50, "offset": 0}


@pytest_asyncio.fixture
async def lav(db_session) -> Lavadero:
    return await armar(db_session)


def crm(lav: Lavadero) -> CrmService:
    return CrmService(lav.session, lav.tenant_id, lav.owner_id)


async def _cliente(lav: Lavadero, nombre: str, telefono: str | None = None):
    r = await CustomerService(lav.session, lav.tenant_id, lav.owner_id).resolve_by_phone(
        telefono, name=nombre, channel=Channel.CALLE
    )
    return r.customer


async def _auto(lav: Lavadero, patente: str | None, dueno=None):
    r = await VehicleService(lav.session, lav.tenant_id, lav.owner_id).resolve_by_plate(
        patente, vehicle_size_id=lav.auto
    )
    if dueno is not None:
        await VehicleService(lav.session, lav.tenant_id, lav.owner_id).link_customer(
            dueno.id, r.vehicle.id
        )
    return r.vehicle


async def _trabajo(lav: Lavadero, cliente, *, cobrar: int | None = None, terminar: bool = True):
    """Un job del cliente: terminado (y cobrado `cobrar` centavos) o recién llegado."""
    job = await lav.walk_in(cliente=cliente.id)
    if terminar:
        await lav.jobs.start(job.id, idempotency_key=f"i-{uuid.uuid4()}", occurred_at=T)
        await lav.jobs.finish(job.id, idempotency_key=f"f-{uuid.uuid4()}", occurred_at=T)
    if cobrar:
        await lav.jobs.record_payment(job.id, lav.pago(cobrar))
    return job


def _nombres(pagina) -> list[str]:
    return [c.customer.name for c in pagina.cards]


# ── Búsqueda (A9) ────────────────────────────────────────────────────────────


async def test_buscar_por_nombre_ignora_tildes_y_mayusculas(lav):
    jose = await _cliente(lav, "José Núñez", "11 5555-0001")
    await _cliente(lav, "Ana Pérez", "11 5555-0002")
    for texto in ("jose", "JOSÉ", "nunez", "núñez", "se nu"):
        assert _nombres(await crm(lav).search(texto, **LIMITE)) == [jose.name], texto
    assert _nombres(await crm(lav).search("perez", **LIMITE)) == ["Ana Pérez"]


async def test_buscar_por_telefono_con_o_sin_prefijo(lav):
    cliente = await _cliente(lav, "Carla Gómez", "11 5555-0003")
    otro = await _cliente(lav, "Luis Díaz", "11 5555-0004")
    for texto in ("+54 9 11 5555-0003", "1155550003", "011 5555-0003", "5555-0003", "55550003"):
        pagina = await crm(lav).search(texto, **LIMITE)
        assert _nombres(pagina) == [cliente.name], texto
    assert otro.name not in _nombres(await crm(lav).search("5555-0003", **LIMITE))
    # Menos de 6 dígitos no cuenta como teléfono: un "0003" suelto no trae a nadie por teléfono.
    assert await crm(lav).search("0003", **LIMITE) == await crm(lav).search("0003", **LIMITE)
    assert (await crm(lav).search("0003", **LIMITE)).total == 0


async def test_buscar_por_patente_en_cualquier_formato_y_por_prefijo(lav):
    cliente = await _cliente(lav, "Marta Ríos", "11 5555-0005")
    await _auto(lav, "AB 123 CD", dueno=cliente)
    for texto in ("AB123CD", "ab 123 cd", "ab-123-cd", "AB1", "ab123"):
        assert _nombres(await crm(lav).search(texto, **LIMITE)) == ["Marta Ríos"], texto
    assert (await crm(lav).search("ZZ999", **LIMITE)).total == 0
    # Un auto sin vínculo vigente no trae a nadie (no hay a quién mostrar).
    await _auto(lav, "XY 777 ZW")
    assert (await crm(lav).search("XY777ZW", **LIMITE)).total == 0


async def test_un_comodin_del_usuario_no_devuelve_a_todos(lav):
    await _cliente(lav, "Pedro Sosa", "11 5555-0006")
    await _cliente(lav, "Sofía Vega", "11 5555-0007")
    # Ni `%` ni `_` llegan a la base como comodín: o no dejan ninguna palabra que buscar, o se
    # buscan como lo que quedan (la letra `z`, que ningún nombre tiene).
    for comodin in ("%", "_", "%%", "_____", "z%", "%z_"):
        assert (await crm(lav).search(comodin, **LIMITE)).total == 0, comodin


async def test_sin_texto_lista_a_todos_por_nombre_y_pagina(lav):
    for nombre in ("Zoe", "Ana", "Mario"):
        await _cliente(lav, nombre)
    pagina = await crm(lav).search(None, **LIMITE)
    assert _nombres(pagina)[:3] == ["Ana", "Cliente Uno", "Mario"] and pagina.total == 4
    segunda = await crm(lav).search("  ", limit=2, offset=2)
    assert _nombres(segunda) == ["Mario", "Zoe"] and segunda.total == 4


async def test_una_patente_de_mas_de_diez_caracteres_en_la_busqueda_no_es_un_error(lav):
    assert (await crm(lav).search("A" * 40, **LIMITE)).total == 0


# ── Ficha y estadísticas derivadas (A10, D7-6) ───────────────────────────────


async def test_la_ficha_deriva_lavados_facturado_ultima_visita_y_deuda(lav):
    cliente = await _cliente(lav, "Elena Paz", "11 5555-0008")
    await _auto(lav, "CD 456 EF", dueno=cliente)
    await _trabajo(lav, cliente, cobrar=PRECIO_FIJO)  # lavado cobrado
    await _trabajo(lav, cliente, cobrar=PRECIO_FIJO)  # lavado cobrado
    await _trabajo(lav, cliente, cobrar=500_000)  # terminado, debe 1_500_000
    await _trabajo(lav, cliente, terminar=False)  # en curso: no cuenta
    card = await crm(lav).get(cliente.id)
    assert card.stats.washes == 2
    assert card.stats.invoiced_cents == 2 * PRECIO_FIJO
    assert card.stats.debt_cents == PRECIO_FIJO - 500_000
    assert card.stats.last_visit_at is not None
    assert [(v.plate, primario) for v, primario in card.vehicles] == [("CD 456 EF", False)]


async def test_un_cliente_sin_trabajos_devuelve_ceros_y_nulo_no_un_error(lav):
    cliente = await _cliente(lav, "Sin Historia", "11 5555-0009")
    card = await crm(lav).get(cliente.id)
    assert (card.stats.washes, card.stats.invoiced_cents, card.stats.debt_cents) == (0, 0, 0)
    assert card.stats.last_visit_at is None and card.vehicles == []
    assert (await crm(lav).history(cliente.id, **LIMITE)) == ([], 0)


async def test_anular_un_cobro_saca_al_trabajo_de_los_lavados_cobrados_sin_reabrirlo(lav):
    cliente = await _cliente(lav, "Raúl Mora", "11 5555-0010")
    job = await _trabajo(lav, cliente)
    pago = await lav.jobs.record_payment(job.id, lav.pago(PRECIO_FIJO))
    assert (await crm(lav).get(cliente.id)).stats.washes == 1
    await lav.jobs.void_payment(
        pago.id, idempotency_key=f"v-{uuid.uuid4()}", occurred_at=T, reason="Error de carga"
    )
    assert (await lav.jobs.get(job.id)).status == JobStatus.COBRADO  # no se reabre
    card = await crm(lav).get(cliente.id)
    assert (card.stats.washes, card.stats.invoiced_cents) == (
        0,
        0,
    )  # §5.4: ya no es un lavado cobrado
    assert card.stats.debt_cents == PRECIO_FIJO  # y la deuda aparece


async def test_la_deuda_cobrada_despues_de_retirar_cuenta_como_lavado_cobrado(lav):
    """R4 de la F3: `settled_at` queda NULL en un RETIRADO cuya deuda se cobró después.
    No se usa: el saldo derivado manda."""
    cliente = await _cliente(lav, "Iván Lugo", "11 5555-0011")
    # Un servicio ya pagado le da derecho a retirar con deuda (adenda C2 de la F3).
    previo = await _trabajo(lav, cliente, cobrar=PRECIO_FIJO)
    job = await _trabajo(lav, cliente)
    await lav.jobs.pick_up(job.id, idempotency_key=f"p-{uuid.uuid4()}", occurred_at=T)
    assert (await lav.jobs.get(job.id)).status == JobStatus.RETIRADO
    antes = await crm(lav).get(cliente.id)
    assert (antes.stats.washes, antes.stats.debt_cents) == (1, PRECIO_FIJO)
    await lav.jobs.record_payment(job.id, lav.pago(PRECIO_FIJO))
    despues = await crm(lav).get(cliente.id)
    assert (despues.stats.washes, despues.stats.debt_cents) == (2, 0)
    assert previo.id != job.id


async def test_el_historial_va_del_mas_reciente_al_mas_viejo_con_servicios_y_patente(lav):
    cliente = await _cliente(lav, "Nora Vidal", "11 5555-0013")
    await _auto(lav, "GH 789 IJ", dueno=cliente)
    viejo = await lav.walk_in(llegada=T, cliente=cliente.id)
    nuevo = await lav.walk_in(llegada=T + timedelta(days=1), cliente=cliente.id)
    lineas, total = await crm(lav).history(cliente.id, **LIMITE)
    assert total == 2 and [x.row.job.id for x in lineas] == [nuevo.id, viejo.id]
    assert lineas[0].services == ["Lavado completo"]
    assert lineas[0].row.balance_cents == PRECIO_FIJO and lineas[0].row.paid_cents == 0
    pagina = await crm(lav).history(cliente.id, limit=1, offset=1)
    assert pagina[1] == 2 and [x.row.job.id for x in pagina[0]] == [viejo.id]


async def test_un_cliente_ajeno_o_inexistente_es_el_mismo_error(lav, db_session):
    otro = await armar(db_session, "Otro lavadero")
    ajeno = await _cliente(otro, "De Otro Negocio", "11 5555-0099")
    for id_ in (ajeno.id, uuid.uuid4()):
        with pytest.raises(NotFoundError):
            await crm(lav).get(id_)
        with pytest.raises(NotFoundError):
            await crm(lav).history(id_, **LIMITE)
        with pytest.raises(NotFoundError):
            await crm(lav).update(id_, {"name": "X"})


# ── Alta y edición de clientes (A11) ─────────────────────────────────────────


async def test_alta_manual_normaliza_el_telefono_y_lo_guarda_como_e164(lav):
    card = await crm(lav).create(
        name="  Beto Rey  ",
        phone="+54 9 351 123-4567",
        email=" beto@example.com ",
        notes="  prefiere la mañana ",
        channel=Channel.WHATSAPP,
    )
    c = card.customer
    assert (c.name, c.phone_e164, c.email, c.notes) == (
        "Beto Rey",
        "+5493511234567",
        "beto@example.com",
        "prefiere la mañana",
    )
    assert c.phone_raw == "+54 9 351 123-4567" and c.acquisition_channel == Channel.WHATSAPP
    otro_formato = await crm(lav).create(name="Mismo Formato Local", phone="0351 123-8888")
    assert otro_formato.customer.phone_e164 == "+5493511238888"


async def test_alta_sin_telefono_es_valida_y_con_telefono_invalido_se_rechaza(lav):
    sin = await crm(lav).create(name="Sin Teléfono")
    assert sin.customer.phone_e164 is None and sin.customer.phone_raw is None
    for malo in ("12345", "no es un teléfono", "+1 202 555 0100"):
        with pytest.raises(InvalidPhoneInputError):
            await crm(lav).create(name="Mal Teléfono", phone=malo)
    with pytest.raises(GuardFailedError):
        await crm(lav).create(name="   ")
    with pytest.raises(GuardFailedError):
        await crm(lav).create(name="x" * 81)


async def test_un_telefono_repetido_es_phone_taken_y_no_fusiona(lav):
    primero = await crm(lav).create(name="Primero", phone="+54 9 351 000-0001")
    with pytest.raises(PhoneTakenError):
        await crm(lav).create(name="Segundo", phone="0351 000-0001")  # mismo móvil, otro formato
    segundo = await crm(lav).create(name="Segundo", phone="+54 9 351 000-0002")
    with pytest.raises(PhoneTakenError):
        await crm(lav).update(segundo.customer.id, {"phone": "+54 9 351 000-0001"})
    # El segundo conserva su teléfono: el conflicto no cambió nada.
    assert (await crm(lav).get(segundo.customer.id)).customer.phone_e164 == "+5493510000002"
    assert (await crm(lav).get(primero.customer.id)).customer.name == "Primero"


async def test_el_patch_cambia_solo_lo_que_viene_y_null_limpia(lav):
    card = await crm(lav).create(
        name="Original", phone="+54 9 351 000-0003", email="a@example.com", notes="nota"
    )
    cid = card.customer.id
    solo_nombre = await crm(lav).update(cid, {"name": "Nuevo Nombre"})
    c = solo_nombre.customer
    assert (c.name, c.phone_e164, c.email, c.notes) == (
        "Nuevo Nombre",
        "+5493510000003",
        "a@example.com",
        "nota",
    )
    limpio = await crm(lav).update(cid, {"phone": None, "email": "", "notes": None})
    c = limpio.customer
    assert (c.phone_e164, c.phone_raw, c.email, c.notes) == (None, None, None, None)
    with pytest.raises(GuardFailedError):
        await crm(lav).update(cid, {"name": ""})  # el nombre no se puede dejar vacío
    with pytest.raises(GuardFailedError):
        await crm(lav).update(cid, {"notes": "x" * 501})
    mismo = await crm(lav).update(cid, {"phone": "+54 9 351 000-0003"})
    again = await crm(lav).update(cid, {"phone": "+54 9 351 000-0003"})  # el propio: no choca
    assert mismo.customer.phone_e164 == again.customer.phone_e164


async def test_un_cliente_sin_telefono_se_encuentra_por_nombre_y_nunca_por_telefono_vacio(lav):
    sin = await crm(lav).create(name="Zulema Sin Teléfono")
    assert _nombres(await crm(lav).search("zulema", **LIMITE)) == [sin.customer.name]
    assert (await crm(lav).search("+54 9 351 000-0000", **LIMITE)).total == 0


# ── Vehículos (A11) ──────────────────────────────────────────────────────────


async def test_buscar_por_patente_devuelve_el_auto_su_cliente_y_su_ultimo_trabajo(lav):
    cliente = await _cliente(lav, "Dora Ferro", "11 5555-0014")
    auto = await _auto(lav, "KL 123 MN", dueno=cliente)
    job = await lav.walk_in(llegada=T, cliente=cliente.id)
    # `walk_in` usa el auto de `lav`; el último trabajo de este auto es el que lo usa.
    await lav.jobs.start(job.id, idempotency_key=f"i-{uuid.uuid4()}", occurred_at=T)
    encontrado = await crm(lav).lookup_vehicle("kl-123-mn")
    assert encontrado.vehicle.id == auto.id
    assert [c.id for c in encontrado.customers] == [cliente.id]
    assert encontrado.last_job is None  # ese auto todavía no tuvo trabajos
    propio = await crm(lav).lookup_vehicle("AB 123 CD")  # el auto de `lav`
    assert propio.last_job is not None and propio.last_job.row.job.id == job.id


async def test_una_patente_inexistente_o_sin_patente_es_404(lav):
    for texto in ("ZZ 000 ZZ", "SIN000", "---", "000000"):
        with pytest.raises(NotFoundError):
            await crm(lav).lookup_vehicle(texto)
    with pytest.raises(NotFoundError):  # más de 10 caracteres: no es una patente
        await crm(lav).lookup_vehicle("A" * 11)


async def test_corregir_la_patente_no_cambia_el_id_y_una_repetida_es_plate_taken(lav):
    uno = await _auto(lav, "PQ 111 RS")
    dos = await _auto(lav, "TU 222 VW")
    corregido = await crm(lav).update_vehicle(uno.id, {"plate": "pq 111 rt"})
    assert corregido.id == uno.id and corregido.plate == "PQ 111 RT"
    assert corregido.plate_normalized == "PQ111RT"
    with pytest.raises(PlateTakenError):
        await crm(lav).update_vehicle(dos.id, {"plate": "PQ-111-RT"})
    assert (await crm(lav).lookup_vehicle("TU222VW")).vehicle.id == dos.id  # no cambió
    anonimo = await crm(lav).update_vehicle(dos.id, {"plate": None})
    assert (anonimo.plate, anonimo.plate_normalized, anonimo.plate_format) == (None, None, None)
    with pytest.raises(NotFoundError):
        await crm(lav).lookup_vehicle("TU222VW")  # sin patente ya no se encuentra


async def test_el_modelo_tiene_que_ser_de_la_marca_y_el_tamano_del_negocio(lav):
    cat = VehicleCatalogService(lav.session, lav.tenant_id, lav.owner_id)
    marca_a = await cat.create_make("Marca Sintética A")
    marca_b = await cat.create_make("Marca Sintética B")
    modelo_a = await cat.create_model(marca_a.id, "Modelo A1", VehicleBodyType.SEDAN)
    auto = await _auto(lav, "XA 111 AX")
    ok = await crm(lav).update_vehicle(
        auto.id, {"make_id": marca_a.id, "model_id": modelo_a.model.id, "vehicle_size_id": lav.suv}
    )
    assert (ok.make_id, ok.model_id, ok.vehicle_size_id) == (marca_a.id, modelo_a.model.id, lav.suv)
    with pytest.raises(GuardFailedError):  # el modelo es de la marca A, no de la B
        await crm(lav).update_vehicle(auto.id, {"make_id": marca_b.id})
    with pytest.raises(NotFoundError):
        await crm(lav).update_vehicle(auto.id, {"color_id": uuid.uuid4()})
    with pytest.raises(NotFoundError):
        await crm(lav).update_vehicle(auto.id, {"vehicle_size_id": uuid.uuid4()})
    with pytest.raises(GuardFailedError):
        await crm(lav).update_vehicle(auto.id, {"brand_model": "x" * 41})
    texto = await crm(lav).update_vehicle(
        auto.id, {"brand_model": " Sedán gris ", "color": "", "notes": " rayón "}
    )
    assert (texto.brand_model, texto.color, texto.notes) == ("Sedán gris", None, "rayón")


async def test_vincular_es_idempotente_y_el_principal_es_uno_solo(lav):
    cliente = await _cliente(lav, "Hugo Arce", "11 5555-0015")
    uno, dos = await _auto(lav, "AA 111 AA"), await _auto(lav, "BB 222 BB")
    await crm(lav).link_vehicle(cliente.id, uno.id, is_primary=True)
    await crm(lav).link_vehicle(cliente.id, uno.id)  # idempotente
    card = await crm(lav).link_vehicle(cliente.id, dos.id, is_primary=True)
    assert [(v.id, p) for v, p in card.vehicles] == [(dos.id, True), (uno.id, False)]


async def test_alta_de_un_auto_nuevo_lo_crea_y_lo_vincula(lav):
    cliente = await _cliente(lav, "Julia Soria", "11 5555-0030")
    card = await crm(lav).add_vehicle(
        cliente.id,
        plate=" ab 987 yz ",
        vehicle_size_id=lav.auto,
        brand_model=" Fiat Cronos ",
        color="Gris",
        is_primary=True,
    )
    ((auto, principal),) = card.vehicles
    assert principal is True
    assert (auto.plate_normalized, auto.brand_model, auto.color) == (
        "AB987YZ",
        "Fiat Cronos",
        "Gris",
    )
    assert auto.vehicle_size_id == lav.auto
    otro = await crm(lav).add_vehicle(cliente.id, plate="CC 333 CC")
    assert {v.plate_normalized for v, _ in otro.vehicles} == {"AB987YZ", "CC333CC"}


async def test_alta_de_un_auto_exige_patente_y_no_pisa_la_de_otro(lav):
    cliente = await _cliente(lav, "Kevin Paz", "11 5555-0031")
    ajeno = await _auto(lav, "DD 444 DD")
    for vacia in ("", "   "):
        with pytest.raises(GuardFailedError):
            await crm(lav).add_vehicle(cliente.id, plate=vacia)
    with pytest.raises(PlateTakenError):  # existe: se busca y se vincula, no se reutiliza
        await crm(lav).add_vehicle(cliente.id, plate="dd-444-dd")
    assert (await crm(lav).get(cliente.id)).vehicles == []
    with pytest.raises(NotFoundError):
        await crm(lav).add_vehicle(cliente.id, plate="EE 555 EE", vehicle_size_id=uuid.uuid4())
    with pytest.raises(NotFoundError):
        await crm(lav).add_vehicle(uuid.uuid4(), plate="FF 666 FF")
    assert ajeno.plate_normalized == "DD444DD"


async def test_desvincular_cierra_la_vigencia_y_el_auto_sigue_existiendo(lav):
    cliente = await _cliente(lav, "Inés Lara", "11 5555-0016")
    auto = await _auto(lav, "CC 333 CC", dueno=cliente)
    await crm(lav).unlink_vehicle(cliente.id, auto.id)
    assert (await crm(lav).get(cliente.id)).vehicles == []
    assert (await crm(lav).search("CC333CC", **LIMITE)).total == 0
    encontrado = await crm(lav).lookup_vehicle("CC333CC")  # el auto sigue, sin cliente vigente
    assert encontrado.vehicle.id == auto.id and encontrado.customers == []
    with pytest.raises(NotFoundError):
        await crm(lav).unlink_vehicle(cliente.id, auto.id)  # ya no hay vínculo vigente
    await crm(lav).link_vehicle(cliente.id, auto.id)  # y se puede volver a vincular
    assert [v.id for v, _ in (await crm(lav).get(cliente.id)).vehicles] == [auto.id]


async def test_la_exportacion_trae_a_todos_con_sus_estadisticas(lav):
    cliente = await _cliente(lav, "Fede Cano", "11 5555-0017")
    await _trabajo(lav, cliente, cobrar=PRECIO_FIJO)
    tarjetas, truncado = await crm(lav).export()
    por_nombre = {t.customer.name: t for t in tarjetas}
    assert truncado is False and por_nombre["Fede Cano"].stats.washes == 1
    assert por_nombre["Cliente Uno"].stats.washes == 0
    assert datetime.now(UTC) > T


# ── Revisión de código del PR 7.2 (hallazgos de /code-review) ────────────────


async def test_buscar_por_nombre_con_puntuacion_y_espacios_repetidos(lav):
    """El nombre se guarda como se tipeó; la búsqueda tiene que encontrarlo igual."""
    lopez = await _cliente(lav, "López-García", "11 5555-0101")
    sa = await _cliente(lav, "Transporte S.A.", "11 5555-0102")
    ana = await _cliente(lav, "Ana  María", "11 5555-0103")
    obrien = await _cliente(lav, "O'Brien", "11 5555-0104")
    casos = {
        "lopez-garcia": lopez,
        "lopez garcia": lopez,
        "garcia lopez": lopez,  # en cualquier orden
        "LÓPEZ GARCÍA": lopez,
        "s.a.": sa,
        "transporte": sa,
        "ana maria": ana,
        "maria ana": ana,
        "o'brien": obrien,
        "obrien": obrien,  # sin el apóstrofo también
        "lopezgarcia": lopez,  # y sin el guión
    }
    for texto, esperado in casos.items():
        assert esperado.name in _nombres(await crm(lav).search(texto, **LIMITE)), texto
    # Una palabra de más que no está en el nombre descarta al cliente.
    assert "López-García" not in _nombres(await crm(lav).search("lopez garcia perez", **LIMITE))


async def test_el_tamano_habitual_se_puede_limpiar_con_null(lav):
    auto = await _auto(lav, "AA 321 BB")
    assert auto.vehicle_size_id == lav.auto
    limpio = await crm(lav).update_vehicle(auto.id, {"vehicle_size_id": None})
    assert limpio.vehicle_size_id is None
    vuelto = await crm(lav).update_vehicle(auto.id, {"vehicle_size_id": lav.suv})
    assert vuelto.vehicle_size_id == lav.suv
    sin_tocar = await crm(lav).update_vehicle(auto.id, {"color": "Azul"})
    assert sin_tocar.vehicle_size_id == lav.suv  # si la clave no viene, no cambia
