from datetime import date
from decimal import Decimal

import pytest

from mini_primo.config import cargar_config
from mini_primo.reglas.comprobante import (
    CuotaPendiente, DatosComprobante, ResultadoComprobante, validar_comprobante,
)

CONFIG = cargar_config("demo_art")
HOY = date(2026, 12, 20)
CUOTAS = [  # desordenadas a propósito
    CuotaPendiente(id=12, numero=2, importe=Decimal("100000")),
    CuotaPendiente(id=11, numero=1, importe=Decimal("100000")),
]


def validar(monto="300000", fecha=HOY, nro="OP-1", cuotas=(), usado=False,
            titular="DEMO ART SA", cbu=None) -> ResultadoComprobante:
    datos = DatosComprobante(Decimal(monto) if monto else None, fecha, nro, titular, cbu)
    return validar_comprobante(datos, Decimal("300000"), cuotas, usado, HOY,
                               CONFIG.comprobante, CONFIG.cobro)


def test_paga_el_total():
    assert validar() == ResultadoComprobante("validado")


@pytest.mark.parametrize(
    "monto, estado",
    [
        ("298500", "validado"), ("301500", "validado"),          # exactamente ±0,5%
        ("298499.99", "rechazado"), ("301500.01", "rechazado"),
    ],
)
def test_tolerancia(monto, estado):
    assert validar(monto=monto).estado == estado


def test_paga_una_cuota_y_se_imputa_a_la_mas_antigua():
    assert validar(monto="100000", cuotas=CUOTAS) == ResultadoComprobante("validado", cuota_id=11)


def test_monto_de_cuota_sin_plan_no_vale():
    assert validar(monto="100000").motivos == ("monto_no_coincide",)


@pytest.mark.parametrize(
    "fecha, motivos",
    [
        (date(2026, 12, 21), ("fecha_futura",)),
        (date(2026, 11, 20), ()),                 # justo 30 días
        (date(2026, 11, 19), ("fecha_vieja",)),
    ],
)
def test_fecha(fecha, motivos):
    assert validar(fecha=fecha).motivos == motivos


def test_operacion_repetida():
    assert validar(usado=True) == ResultadoComprobante("rechazado", ("operacion_repetida",))


def test_junta_todos_los_motivos():
    r = validar(monto="5", fecha=date(2027, 1, 1), usado=True)
    assert r.motivos == ("fecha_futura", "operacion_repetida", "monto_no_coincide")


def test_si_falta_un_dato_es_ilegible_y_no_rechazado():
    assert validar(monto=None, nro="") == ResultadoComprobante(
        "ilegible", ("falta_monto", "falta_nro_operacion")
    )


@pytest.mark.parametrize(
    "titular, cbu, motivos",
    [
        ("Demo ART S.A.", "9990001800000000012345", ()),
        (None, "99900018 00000000012345", ()),
        ("Juan Pérez", None, ("destino_incorrecto",)),
        ("Demo ART SA", "9990001800000000099999", ("destino_incorrecto",)),
        (None, None, ("destino_no_visible",)),
        (None, "****2345", ("destino_no_visible",)),
    ],
)
def test_destino(titular, cbu, motivos):
    assert validar(titular=titular, cbu=cbu).motivos == motivos
