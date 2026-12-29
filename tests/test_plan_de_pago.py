from datetime import date
from decimal import Decimal

import pytest

from mini_primo.config import cargar_config
from mini_primo.reglas.plan_de_pago import Plan, PlanRechazado, calcular_plan, cuotas_posibles

REGLAS = cargar_config("demo_art").plan
HOY = date(2026, 12, 20)


def plan(deuda: str, cantidad: int, hoy: date = HOY) -> Plan | PlanRechazado:
    return calcular_plan(Decimal(deuda), cantidad, hoy, REGLAS)


# parametrize corre el mismo test una vez por cada fila de la lista
@pytest.mark.parametrize(
    "cantidad, total, primera_cuota",
    [
        (2, "300000", "150000"),
        (3, "300000", "100000"),   # última sin interés
        (4, "336000", "84000"),    # 300.000 × (1 + 0,03 × 4)
        (6, "354000", "59000"),
    ],
)
def test_interes(cantidad, total, primera_cuota):
    p = plan("300000", cantidad)
    assert isinstance(p, Plan)
    assert p.total == Decimal(total)
    assert p.cuotas[0].importe == Decimal(primera_cuota)
    assert len(p.cuotas) == cantidad


def test_la_ultima_cuota_absorbe_el_redondeo():
    p = plan("100000", 3)
    assert [c.importe for c in p.cuotas] == [
        Decimal("33333.33"), Decimal("33333.33"), Decimal("33333.34")
    ]
    assert sum(c.importe for c in p.cuotas) == p.total


@pytest.mark.parametrize("cantidad", [1, 7, 0, -2])
def test_cantidad_fuera_de_rango(cantidad):
    assert plan("300000", cantidad) == PlanRechazado("cantidad_fuera_de_rango", (2, 3, 4, 5, 6))


def test_cuota_minima():
    assert isinstance(plan("60000", 3), Plan)  # justo $20.000
    assert plan("59999.97", 3) == PlanRechazado("cuota_menor_al_minimo", (2,))


def test_deuda_muy_chica_no_tiene_plan_posible():
    assert cuotas_posibles(Decimal("39999"), REGLAS) == ()


def test_tope_de_deuda():
    assert isinstance(plan("2000000", 6), Plan)  # igual al tope: todavía se ofrece
    assert plan("2000000.01", 2) == PlanRechazado("deuda_supera_tope", ())


def test_vencimientos():
    p = plan("300000", 3)
    assert [c.vencimiento for c in p.cuotas] == [
        date(2026, 12, 27), date(2027, 1, 27), date(2027, 2, 27)
    ]


def test_vencimientos_a_fin_de_mes():
    p = plan("300000", 3, hoy=date(2027, 1, 24))
    assert [c.vencimiento for c in p.cuotas] == [
        date(2027, 1, 31), date(2027, 2, 28), date(2027, 3, 31)
    ]


def test_deuda_cero_es_un_error_de_programacion():
    with pytest.raises(ValueError):
        plan("0", 2)
