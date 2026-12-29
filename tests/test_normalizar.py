import random
from datetime import date, timedelta
from decimal import Decimal

import pytest

from mini_primo.ingesta import generar_csv as g
from mini_primo.ingesta import normalizar as n


@pytest.mark.parametrize("texto", ["30000010002", "30-00001000-2", " 30.00001000.2 "])
def test_cuit(texto):
    assert n.normalizar_cuit(texto) == "30000010002"


@pytest.mark.parametrize("texto", ["", "30-00001000-5", "3,00E+10", "3000001000", "abc"])
def test_cuit_invalido(texto):
    with pytest.raises(n.DatoInvalido):
        n.normalizar_cuit(texto)


@pytest.mark.parametrize(
    "texto, esperado",
    [
        ("1.234,50", "1234.50"), ("$ 1.234,50", "1234.50"), ("1234,5", "1234.5"),
        ("1234.50", "1234.50"), ("1,234.50", "1234.50"), ("1.234", "1234"),
        ("1.234.567", "1234567"), ("85000", "85000"),
    ],
)
def test_monto(texto, esperado):
    assert n.normalizar_monto(texto) == Decimal(esperado)


@pytest.mark.parametrize(
    "texto", ["", "a confirmar", "1,234", "-500", "0", "1.23.456", "1.234,567", "9" * 15])
def test_monto_invalido(texto):
    with pytest.raises(n.DatoInvalido):
        n.normalizar_monto(texto)


@pytest.mark.parametrize("texto", ["05/10/2026", "2026-10-05", "05-10-26", "5.10.2026"])
def test_fecha(texto):
    assert n.normalizar_fecha(texto) == date(2026, 10, 5)


@pytest.mark.parametrize("texto", ["", "31/02/2026", "12/25/2026", "ayer"])
def test_fecha_invalida(texto):
    with pytest.raises(n.DatoInvalido):
        n.normalizar_fecha(texto)


@pytest.mark.parametrize("texto", ["2026-10", "10/2026", "202610", "oct-26", "OCT-26"])
def test_periodo(texto):
    assert n.normalizar_periodo(texto) == date(2026, 10, 1)


@pytest.mark.parametrize("texto", ["", "13/2026", "2026-00", "xxx-26"])
def test_periodo_invalido(texto):
    with pytest.raises(n.DatoInvalido):
        n.normalizar_periodo(texto)


@pytest.mark.parametrize(
    "texto", ["1100000001", "+54 9 11 0000-0001", "(011) 0000-0001", "54 11 0000 0001"])
def test_telefono(texto):
    assert n.normalizar_telefono(texto) == "5491100000001"


def test_contacto_inservible_es_none():
    assert n.normalizar_telefono("no tiene") is None
    assert n.normalizar_email("sin mail") is None


def test_clave_nombre():
    assert n.clave_nombre("Panadería Ñandú S.R.L.") == n.clave_nombre("PANADERIA  NANDU SRL")


def test_todo_formato_sucio_vuelve_al_valor_original():
    rng = random.Random(0)
    for i in range(2000):
        monto = Decimal(rng.randint(1, 300_000_000)) / 100
        fecha = date(2025, 1, 1) + timedelta(days=rng.randint(0, 900))
        assert n.normalizar_monto(g._ensuciar_monto(rng, monto)) == monto
        assert n.normalizar_fecha(g._ensuciar_fecha(rng, fecha)) == fecha
        assert n.normalizar_periodo(g._ensuciar_periodo(rng, fecha)) == fecha.replace(day=1)
        assert n.normalizar_cuit(g._ensuciar_cuit(rng, g._cuit(i))) == g._cuit(i)
