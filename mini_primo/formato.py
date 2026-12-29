"""Cómo se muestran montos y fechas a las personas."""
from datetime import date
from decimal import Decimal


def pesos(monto: Decimal) -> str:
    """1234.5 → '$ 1.234,50'"""
    return "$ " + f"{monto:,.2f}".translate(str.maketrans(",.", ".,"))


def fecha(f: date) -> str:
    return f.strftime("%d/%m/%Y")
