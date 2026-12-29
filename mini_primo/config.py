"""Carga y valida las reglas de negocio de una aseguradora."""
import tomllib
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

CARPETA = Path(__file__).resolve().parent.parent / "config" / "aseguradoras"


# frozen=True: el objeto no se puede modificar después de creado.
@dataclass(frozen=True)
class ReglasCartera:
    capitas_min: int
    capitas_max: int


@dataclass(frozen=True)
class ReglasPlan:
    cuotas_min: int
    cuotas_max: int
    cuotas_sin_interes: int
    tasa_mensual: Decimal
    cuota_minima: Decimal
    deuda_maxima: Decimal
    dias_primera_cuota: int


@dataclass(frozen=True)
class ReglasPromesa:
    dias_max: int


@dataclass(frozen=True)
class ReglasComprobante:
    tolerancia: Decimal
    antiguedad_max_dias: int
    max_fotos_ilegibles: int


@dataclass(frozen=True)
class CuentaCobro:
    titular: str
    cbu: str


@dataclass(frozen=True)
class ConfigAseguradora:
    id: str
    nombre: str
    cartera: ReglasCartera
    plan: ReglasPlan
    promesa: ReglasPromesa
    comprobante: ReglasComprobante
    cobro: CuentaCobro


def cargar_config(aseguradora_id: str, carpeta: Path = CARPETA) -> ConfigAseguradora:
    ruta = carpeta / f"{aseguradora_id}.toml"
    with ruta.open("rb") as f:
        # parse_float=Decimal: 0.03 se lee exacto, sin pasar nunca por float.
        datos = tomllib.load(f, parse_float=Decimal)

    # ** pasa cada clave del TOML como argumento con nombre:
    # si falta una regla o sobra una mal escrita, falla acá y no en medio de una charla.
    config = ConfigAseguradora(
        id=datos["aseguradora"]["id"],
        nombre=datos["aseguradora"]["nombre"],
        cartera=ReglasCartera(**datos["cartera"]),
        plan=ReglasPlan(**datos["plan_de_pago"]),
        promesa=ReglasPromesa(**datos["promesa"]),
        comprobante=ReglasComprobante(**datos["comprobante"]),
        cobro=CuentaCobro(**datos["cobro"]),
    )
    if config.id != aseguradora_id:
        raise ValueError(f"{ruta.name} declara id={config.id!r}")
    if not 1 <= config.plan.cuotas_min <= config.plan.cuotas_max:
        raise ValueError(f"{ruta.name}: rango de cuotas inválido")
    if config.cartera.capitas_min > config.cartera.capitas_max:
        raise ValueError(f"{ruta.name}: rango de cápitas inválido")
    return config
