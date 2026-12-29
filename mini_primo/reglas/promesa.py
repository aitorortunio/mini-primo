"""Validación de promesas de pago."""
from datetime import date, timedelta

from mini_primo.config import ReglasPromesa


def validar_promesa(fecha: date, hoy: date, reglas: ReglasPromesa) -> str | None:
    """Devuelve el motivo de rechazo, o None si la fecha sirve."""
    if fecha < hoy:
        return "fecha_pasada"
    if fecha > hoy + timedelta(days=reglas.dias_max):
        return "fecha_muy_lejana"
    return None
