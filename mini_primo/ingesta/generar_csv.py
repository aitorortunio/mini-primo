"""Genera un "export del core" sucio y sintético. Misma seed = mismo archivo.

Uso: python -m mini_primo.ingesta.generar_csv [--seed 42] [--salida data/export_core.csv]
"""
import argparse
import random
from datetime import date
from decimal import Decimal
from pathlib import Path

from mini_primo.ingesta.normalizar import digito_verificador

COLUMNAS = ["cuit", "razon_social", "telefono", "email", "nro_contrato",
            "capitas", "periodo", "importe", "vencimiento"]
PERIODOS = [(date(2026, 9, 1), date(2026, 10, 10)),
            (date(2026, 10, 1), date(2026, 11, 10)),
            (date(2026, 11, 1), date(2026, 12, 10))]
RUBROS = ["Panadería", "Ferretería", "Taller", "Kiosco", "Peluquería", "Librería", "Vivero"]
NOMBRES = ["El Ombú", "Ñandú", "La Esquina", "Don Tito", "Del Sur", "San Martín", "Los Álamos"]
MESES = "ene feb mar abr may jun jul ago sep oct nov dic".split()

Fila = dict[str, str]


def _cuit(numero: int) -> str:
    """CUIT con dígito válido pero numeración 30-0000xxxx, para no pisar empresas reales."""
    while (dv := digito_verificador(f"30{numero:08d}")) is None:
        numero += 5000
    return f"30{numero:08d}{dv}"


def _ensuciar_cuit(rng: random.Random, c: str) -> str:
    return rng.choice([c, f"{c[:2]}-{c[2:10]}-{c[10]}", f" {c[:2]}.{c[2:10]}.{c[10]} "])


def _ensuciar_monto(rng: random.Random, monto: Decimal) -> str:
    us = f"{monto:,.2f}"  # 1,234.50
    ar = us.translate(str.maketrans(",.", ".,"))  # intercambia comas y puntos: 1.234,50
    return rng.choice([ar, f"$ {ar}", f"{monto:.2f}", f"{monto:.2f}".replace(".", ","), us])


def _ensuciar_fecha(rng: random.Random, f: date) -> str:
    return f.strftime(rng.choice(["%d/%m/%Y", "%Y-%m-%d", "%d-%m-%y", "%d.%m.%Y"]))


def _ensuciar_periodo(rng: random.Random, p: date) -> str:
    return rng.choice([f"{p:%Y-%m}", f"{p:%m/%Y}", f"{p:%Y%m}", f"{MESES[p.month - 1]}-{p:%y}"])


def _filas_de_asegurado(rng: random.Random, i: int, importe: int | None = None,
                        periodos: int | None = None) -> list[Fila]:
    cuit = _cuit(1000 + i)
    nombre = f"{rng.choice(RUBROS)} {rng.choice(NOMBRES)} {i} {rng.choice(['SRL', 'SA'])}"
    # Los números de abonado que empiezan con 0 no existen: nunca es un teléfono real.
    abonado = f"0{i:07d}"
    telefono = rng.choice([f"11{abonado}", f"+54 9 11 {abonado[:4]}-{abonado[4:]}",
                           f"(011) {abonado[:4]}-{abonado[4:]}", ""])
    email = rng.choice([f"contacto{i}@example.com", f"CONTACTO{i}@EXAMPLE.COM", ""])
    capitas = rng.randint(1, 10)
    filas = []
    for periodo, vencimiento in PERIODOS[-(periodos or rng.randint(1, 3)):]:
        monto = Decimal(importe or capitas * rng.randint(9000, 16000)) + Decimal(
            rng.randint(0, 99)) / 100
        filas.append({
            "cuit": _ensuciar_cuit(rng, cuit),
            "razon_social": rng.choice([nombre, nombre.upper(), f"  {nombre} "]),
            "telefono": telefono, "email": email,
            "nro_contrato": str(500000 + i), "capitas": str(capitas),
            "periodo": _ensuciar_periodo(rng, periodo),
            "importe": _ensuciar_monto(rng, monto),
            "vencimiento": _ensuciar_fecha(rng, vencimiento),
        })
    return filas


def _linea(fila: Fila) -> str:
    return ";".join(fila[c] for c in COLUMNAS)


def generar(seed: int = 42, asegurados: int = 40) -> str:
    """Filas con formato sucio pero cargables + un caso de cada problema conocido."""
    rng = random.Random(seed)  # generador propio: no depende del random global
    lineas: list[str] = []
    for i in range(asegurados):
        lineas += [_linea(f) for f in _filas_de_asegurado(rng, i)]

    # Casos de borde para las reglas: sin plan posible y por encima del tope.
    for i, importe in ((900, 25_000), (901, 2_300_000)):
        lineas += [_linea(f) for f in _filas_de_asegurado(rng, i, importe, periodos=1)]

    def fila(i: int, **cambios: str) -> Fila:
        """Una fila sana de un asegurado nuevo, con los campos indicados pisados."""
        return _filas_de_asegurado(rng, i, periodos=1)[0] | cambios  # | une dos dicts

    # Un dato roto por fila.
    cuit_ok = _cuit(1910)
    cuit_mal = cuit_ok[:10] + str((int(cuit_ok[10]) + 1) % 10)
    for i, cambios in enumerate([
        {"cuit": cuit_mal}, {"cuit": "3,00E+10"}, {"cuit": ""},
        {"importe": "a confirmar"}, {"importe": "1,234"}, {"importe": "-5.000,00"},
        {"vencimiento": "31/02/2026"}, {"periodo": "13/2026"},
        {"capitas": "45"}, {"capitas": "varias"}, {"razon_social": "  "},
    ], start=910):
        lineas.append(_linea(fila(i, **cambios)))

    # Duplicado con otro formato: es la misma deuda.
    f = fila(930, importe="85000,00", periodo="2026-11", cuit=_cuit(1930))
    lineas += [_linea(f), _linea(f | {"importe": "$ 85.000,00", "periodo": "nov-26"})]
    # Misma deuda, montos distintos.
    f = fila(931, importe="90000,00")
    lineas += [_linea(f), _linea(f | {"importe": "95000,00"})]
    # Mismo contrato en dos CUIT.
    f = fila(932)
    lineas += [_linea(f), _linea(fila(933, nro_contrato=f["nro_contrato"]))]
    # Mismo CUIT con otro nombre y otro teléfono, en dos períodos.
    f = fila(934, periodo="2026-10", telefono="1100000934")
    lineas += [_linea(f), _linea(f | {
        "periodo": "2026-11", "razon_social": "Vivero Renombrado SA", "telefono": "1100009999"})]
    # Teléfono inservible: la fila se carga igual.
    lineas.append(_linea(fila(935, telefono="no tiene")))

    # Líneas rotas.
    lineas += [_linea(fila(940))[:38], _linea(fila(941)) + ";;", "TOTAL GENERAL;;;;;;;;"]

    rng.shuffle(lineas)
    return "\n".join([";".join(COLUMNAS), *lineas]) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--salida", type=Path, default=Path("data/export_core.csv"))
    args = parser.parse_args()
    contenido = generar(args.seed)
    args.salida.parent.mkdir(parents=True, exist_ok=True)
    # cp1252 es la codificación típica de un export viejo de Windows.
    args.salida.write_bytes(contenido.encode("cp1252"))
    print(f"{args.salida}: {contenido.count(chr(10)) - 1} filas (seed {args.seed})")
