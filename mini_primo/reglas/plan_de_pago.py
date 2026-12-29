"""Cálculo de planes de pago. Funciones puras: sin base, sin LLM, sin reloj."""
import calendar
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from mini_primo.config import ReglasPlan

CENTAVO = Decimal("0.01")


@dataclass(frozen=True)
class Cuota:
    numero: int
    importe: Decimal
    vencimiento: date


@dataclass(frozen=True)
class Plan:
    deuda_base: Decimal
    tasa_mensual: Decimal  # 0 si el plan no lleva interés
    total: Decimal
    cuotas: tuple[Cuota, ...]


@dataclass(frozen=True)
class PlanRechazado:
    motivo: str  # 'deuda_supera_tope' | 'cantidad_fuera_de_rango' | 'cuota_menor_al_minimo'
    cuotas_posibles: tuple[int, ...]  # alternativas que sí cumplen las reglas


def _tasa(cantidad: int, reglas: ReglasPlan) -> Decimal:
    return Decimal(0) if cantidad <= reglas.cuotas_sin_interes else reglas.tasa_mensual


def _total(deuda: Decimal, cantidad: int, reglas: ReglasPlan) -> Decimal:
    """Interés simple: deuda × (1 + tasa × cantidad de cuotas)."""
    total = deuda * (1 + _tasa(cantidad, reglas) * cantidad)
    return total.quantize(CENTAVO, ROUND_HALF_UP)


def _motivo_de_rechazo(deuda: Decimal, cantidad: int, reglas: ReglasPlan) -> str | None:
    if deuda > reglas.deuda_maxima:
        return "deuda_supera_tope"
    if not reglas.cuotas_min <= cantidad <= reglas.cuotas_max:
        return "cantidad_fuera_de_rango"
    if _total(deuda, cantidad, reglas) / cantidad < reglas.cuota_minima:
        return "cuota_menor_al_minimo"
    return None


def cuotas_posibles(deuda: Decimal, reglas: ReglasPlan) -> tuple[int, ...]:
    """Cantidades de cuotas que se pueden ofrecer para esta deuda."""
    rango = range(reglas.cuotas_min, reglas.cuotas_max + 1)
    return tuple(n for n in rango if _motivo_de_rechazo(deuda, n, reglas) is None)


def _sumar_meses(fecha: date, meses: int) -> date:
    """31/01 + 1 mes = 28/02: si el día no existe, usa el último del mes."""
    anio, mes0 = divmod(fecha.year * 12 + fecha.month - 1 + meses, 12)
    ultimo_dia = calendar.monthrange(anio, mes0 + 1)[1]
    return date(anio, mes0 + 1, min(fecha.day, ultimo_dia))


def calcular_plan(
    deuda: Decimal, cantidad: int, hoy: date, reglas: ReglasPlan
) -> Plan | PlanRechazado:
    if deuda <= 0:
        raise ValueError("La deuda tiene que ser mayor a cero")

    motivo = _motivo_de_rechazo(deuda, cantidad, reglas)
    if motivo:
        return PlanRechazado(motivo, cuotas_posibles(deuda, reglas))

    total = _total(deuda, cantidad, reglas)
    base = (total / cantidad).quantize(CENTAVO, ROUND_HALF_UP)
    # La última cuota absorbe el redondeo, así la suma da exactamente el total.
    importes = [base] * (cantidad - 1) + [total - base * (cantidad - 1)]

    primera = hoy + timedelta(days=reglas.dias_primera_cuota)
    cuotas = tuple(
        Cuota(numero=i + 1, importe=importe, vencimiento=_sumar_meses(primera, i))
        for i, importe in enumerate(importes)
    )
    return Plan(deuda, _tasa(cantidad, reglas), total, cuotas)
