"""`loyalty.py` — FASE-7C-CONTRATO §1. Los valores esperados están calculados a mano."""

import uuid
from datetime import date

import pytest

from app.domain.exceptions import InvalidAmountError
from app.domain.loyalty import (
    CardState,
    Item,
    Transfer,
    is_expired,
    is_one_away,
    new_reward_code,
    plan_rebalance,
    qualifying_paid,
    reward_discount,
    split_progress,
)
from app.domain.enums import RewardKind

LAVADO, ENCERADO, TAPIZADO = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
ITEMS = [Item(LAVADO, 1_000_000), Item(ENCERADO, 500_000)]

# --- cuánto aporta un trabajo (§1.1 punto 4) ---------------------------------


def test_sin_alcance_cuenta_todo_el_total():
    assert qualifying_paid(1_500_000, ITEMS, scope=frozenset()) == 1_500_000


def test_con_alcance_reparte_en_proporcion_recargo_y_descuento():
    # total 1.200.000 sobre base 1.500.000; el lavado es 2/3.
    assert qualifying_paid(1_200_000, ITEMS, scope=frozenset({LAVADO})) == 800_000


def test_redondea_hacia_abajo():
    assert qualifying_paid(100, ITEMS, scope=frozenset({ENCERADO})) == 33


def test_alcance_que_no_esta_en_el_trabajo_no_aporta():
    assert qualifying_paid(1_500_000, ITEMS, scope=frozenset({TAPIZADO})) == 0


def test_el_servicio_regalado_no_suma():
    # Se regaló el lavado: se paga solo el encerado, que no cuenta para la promo de lavados.
    assert qualifying_paid(500_000, ITEMS, scope=frozenset({LAVADO}), freed=LAVADO) == 0
    # Sin alcance, suma lo pagado por lo no regalado.
    assert qualifying_paid(500_000, ITEMS, scope=frozenset(), freed=LAVADO) == 500_000


def test_trabajo_de_total_cero_no_aporta():
    assert qualifying_paid(0, [Item(LAVADO, 1_000_000)], scope=frozenset()) == 0
    assert qualifying_paid(0, [Item(LAVADO, 1_000_000)], scope=frozenset(), freed=LAVADO) == 0


# --- cuánto descuenta un premio (§1.4) ---------------------------------------


def _descuento(kind, value=None, service_id=None, scope=frozenset(), ceiling=1_500_000):
    return reward_discount(
        kind, ITEMS, value=value, service_id=service_id, scope=scope, ceiling_cents=ceiling
    )


def test_servicio_gratis_descuenta_solo_ese_item():
    assert _descuento(RewardKind.SERVICIO_GRATIS, service_id=ENCERADO) == 500_000


def test_servicio_gratis_que_no_esta_en_el_trabajo_se_rechaza():
    with pytest.raises(InvalidAmountError):
        _descuento(RewardKind.SERVICIO_GRATIS, service_id=TAPIZADO)


def test_porcentaje_sobre_los_items_del_alcance():
    assert _descuento(RewardKind.PORCENTAJE, value=2_000) == 300_000
    assert _descuento(RewardKind.PORCENTAJE, value=2_000, scope=frozenset({LAVADO})) == 200_000


def test_monto_tiene_tope_en_los_items_del_alcance():
    assert _descuento(RewardKind.MONTO, value=200_000) == 200_000
    assert _descuento(RewardKind.MONTO, value=9_000_000, scope=frozenset({ENCERADO})) == 500_000


def test_nunca_deja_el_total_bajo_cero():
    # Ya había un descuento manual: quedan 400.000 por pagar.
    assert _descuento(RewardKind.SERVICIO_GRATIS, service_id=LAVADO, ceiling=400_000) == 400_000


def test_premio_de_texto_no_toca_el_precio():
    assert _descuento(RewardKind.TEXTO) == 0


def test_descuento_sin_ningun_item_del_alcance_se_rechaza():
    with pytest.raises(InvalidAmountError):
        _descuento(RewardKind.PORCENTAJE, value=1_000, scope=frozenset({TAPIZADO}))


# --- tarjetas (§1.3) ----------------------------------------------------------


def test_split_llena_la_tarjeta_abierta_y_abre_las_que_hagan_falta():
    assert split_progress(amount=1, room=3, threshold=4) == [1]
    assert split_progress(amount=25, room=4, threshold=10) == [4, 10, 10, 1]
    # Sin tarjeta abierta (room=0) todo va a tarjetas nuevas.
    assert split_progress(amount=4, room=0, threshold=4) == [4]


def test_rebalance_toma_de_la_tarjeta_siguiente():
    cards = [CardState(3, 4, completed=True), CardState(2, 4, completed=False)]
    plan = plan_rebalance(cards)
    assert plan.transfers == [Transfer(source=1, target=0, amount=1)]
    assert plan.reopened == []


def test_rebalance_reabre_si_no_alcanza():
    cards = [CardState(2, 4, completed=True), CardState(1, 4, completed=False)]
    plan = plan_rebalance(cards)
    assert plan.transfers == [Transfer(source=1, target=0, amount=1)]
    assert plan.reopened == [0]


def test_rebalance_no_toca_tarjetas_que_siguen_completas():
    plan = plan_rebalance([CardState(4, 4, completed=True), CardState(1, 4, completed=False)])
    assert plan.transfers == [] and plan.reopened == []


def test_una_tarjeta_con_premio_usado_no_se_reabre_ni_pide_prestado():
    plan = plan_rebalance([CardState(3, 4, completed=True, locked=True)])
    assert plan.transfers == [] and plan.reopened == []


# --- derivados -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("earn_by_spend", "progress", "threshold", "esperado"),
    [
        (False, 3, 4, True),
        (False, 2, 4, False),
        (False, 4, 4, False),
        (True, 80, 100, True),
        (True, 79, 100, False),
        (True, 100, 100, False),
    ],
)
def test_a_uno_de_premiar(earn_by_spend, progress, threshold, esperado):
    assert is_one_away(progress, threshold, by_spend=earn_by_spend) is esperado


def test_vence_al_dia_siguiente_y_sin_fecha_no_vence():
    assert is_expired(date(2026, 12, 13), today=date(2026, 12, 13)) is False
    assert is_expired(date(2026, 12, 13), today=date(2026, 12, 14)) is True
    assert is_expired(None, today=date(2030, 1, 1)) is False


def test_codigo_de_premio():
    code = new_reward_code(choice=lambda alphabet: alphabet[0])
    assert code == "P-222222"
