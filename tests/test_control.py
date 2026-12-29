import pytest

from mini_primo.agente.control import montos_sin_respaldo

FUENTES = ['{"total": "$ 300.000,00", "cuota": "$ 59.000,00"}']


@pytest.mark.parametrize("respuesta", [
    "Debés $ 300.000,00", "Debés $300.000.", "Son 300 mil pesos", "Serían 6 cuotas de $59.000",
    "Vence el 27/12/2026", "Hoy es 20/12/2026, tenés 7 días", "Tu CUIT es 30-00001000-2",
    "Transferí al CBU 9990001800000000012345", "Sin montos",
])
def test_respuestas_con_respaldo(respuesta):
    assert montos_sin_respaldo(respuesta, FUENTES) == []


@pytest.mark.parametrize("respuesta", [
    "Debés $ 250.000", "Te lo dejo en 250 mil", "Quedaría en 250.000", "Son 250000",
    "Son 2 palos", "pagá $1", "Son 58 lucas por mes", "ARS 299.999,99", "te quedan 500 pesos",
])
def test_montos_inventados(respuesta):
    assert len(montos_sin_respaldo(respuesta, FUENTES)) == 1
