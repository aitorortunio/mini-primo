"""Validación de comprobantes. El LLM lee la foto; acá se decide si sirve."""
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from mini_primo.config import CuentaCobro, ReglasComprobante
from mini_primo.ingesta.normalizar import clave_nombre


@dataclass(frozen=True)
class DatosComprobante:
    """Lo extraído de la foto. None = no se pudo leer."""
    monto: Decimal | None
    fecha: date | None
    nro_operacion: str | None
    titular_destino: str | None = None
    cbu_destino: str | None = None


@dataclass(frozen=True)
class CuotaPendiente:
    id: int
    numero: int
    importe: Decimal


@dataclass(frozen=True)
class ResultadoComprobante:
    estado: str  # 'validado' | 'rechazado' | 'ilegible'
    motivos: tuple[str, ...] = ()
    cuota_id: int | None = None  # None en un comprobante validado = pagó el total


def _coincide(monto: Decimal, esperado: Decimal, tolerancia: Decimal) -> bool:
    return esperado > 0 and abs(monto - esperado) <= esperado * tolerancia


def _problema_de_destino(datos: DatosComprobante, cobro: CuentaCobro) -> str | None:
    """Alcanza con ver titular o CBU, pero nada de lo visible puede contradecir la config."""
    coincidencias: list[bool] = []
    if datos.titular_destino:
        coincidencias.append(clave_nombre(datos.titular_destino) == clave_nombre(cobro.titular))
    cbu = re.sub(r"[^0-9]", "", datos.cbu_destino or "")
    if len(cbu) == 22:  # un CBU enmascarado (****2345) cuenta como no visible
        coincidencias.append(cbu == cobro.cbu)
    if not coincidencias:
        return "destino_no_visible"
    return None if all(coincidencias) else "destino_incorrecto"


def validar_comprobante(
    datos: DatosComprobante,
    deuda_total: Decimal,
    cuotas_pendientes: Sequence[CuotaPendiente],
    nro_operacion_usado: bool,
    hoy: date,
    reglas: ReglasComprobante,
    cobro: CuentaCobro,
) -> ResultadoComprobante:
    """`deuda_total` es el saldo pendiente: con un plan vigente, la suma de sus cuotas."""
    if datos.monto is None or datos.fecha is None or not datos.nro_operacion:
        faltan = tuple(
            f"falta_{campo}"
            for campo in ("monto", "fecha", "nro_operacion")
            if not getattr(datos, campo)
        )
        return ResultadoComprobante("ilegible", faltan)

    # Junta todos los motivos en vez de cortar en el primero: le sirve al operador.
    motivos: list[str] = []
    if datos.fecha > hoy:
        motivos.append("fecha_futura")
    elif datos.fecha < hoy - timedelta(days=reglas.antiguedad_max_dias):
        motivos.append("fecha_vieja")
    if nro_operacion_usado:
        motivos.append("operacion_repetida")
    if problema := _problema_de_destino(datos, cobro):
        motivos.append(problema)

    cuota_id: int | None = None
    if not _coincide(datos.monto, deuda_total, reglas.tolerancia):
        # Las cuotas suelen ser iguales entre sí: se imputa a la más antigua.
        for cuota in sorted(cuotas_pendientes, key=lambda c: c.numero):
            if _coincide(datos.monto, cuota.importe, reglas.tolerancia):
                cuota_id = cuota.id
                break
        else:  # el else de un for corre solo si nunca hubo break
            motivos.append("monto_no_coincide")

    if motivos:
        return ResultadoComprobante("rechazado", tuple(motivos))
    return ResultadoComprobante("validado", cuota_id=cuota_id)
