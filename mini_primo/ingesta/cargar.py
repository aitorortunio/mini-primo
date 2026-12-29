"""Carga un export del core en Postgres y registra todo lo que no pudo procesar.

Uso: python -m mini_primo.ingesta.cargar data/export_core.csv [--aseguradora demo_art]
"""
import argparse
import csv
import hashlib
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from psycopg2.extensions import connection, cursor

from mini_primo.config import ConfigAseguradora, ReglasCartera, cargar_config
from mini_primo.db import transaccion
from mini_primo.ingesta import normalizar as n
from mini_primo.ingesta.normalizar import DatoInvalido

COLUMNAS = ["cuit", "razon_social", "telefono", "email", "nro_contrato",
            "capitas", "periodo", "importe", "vencimiento"]


@dataclass(frozen=True)
class Fila:
    nro: int
    cruda: str
    cuit: str
    razon_social: str
    telefono: str | None
    email: str | None
    nro_contrato: str
    capitas: int
    periodo: date
    importe: Decimal
    vencimiento: date


@dataclass(frozen=True)
class Novedad:
    """Un rechazo (la fila no se cargó) o un aviso (se cargó, pero algo no cerraba)."""
    tipo: str
    nro_fila: int
    fila_cruda: str
    motivo: str
    detalle: str


@dataclass
class Reporte:
    total: int
    ok: int = 0
    # default_factory crea una lista nueva por objeto (con `= []` la compartirían todos)
    novedades: list[Novedad] = field(default_factory=list)

    def rechazar(self, nro: int, cruda: str, motivo: str, detalle: str) -> None:
        self.novedades.append(Novedad("rechazo", nro, cruda, motivo, detalle))

    def avisar(self, fila: Fila, motivo: str, detalle: str) -> None:
        self.novedades.append(Novedad("aviso", fila.nro, fila.cruda, motivo, detalle))

    def por_motivo(self, tipo: str) -> Counter[str]:
        return Counter(x.motivo for x in self.novedades if x.tipo == tipo)

    @property
    def rechazadas(self) -> int:
        return sum(x.tipo == "rechazo" for x in self.novedades)


class ArchivoInvalido(Exception):
    """El archivo entero no sirve, o ya se había cargado."""


# ---------- 1. Leer y normalizar (sin base) ----------

def _decodificar(contenido: bytes) -> str:
    try:
        return contenido.decode("utf-8-sig")  # -sig descarta el BOM que agrega Excel
    except UnicodeDecodeError:
        return contenido.decode("cp1252", errors="replace")


def _parsear(nro: int, cruda: str, cartera: ReglasCartera) -> Fila:
    campos = next(csv.reader([cruda], delimiter=";"))
    if len(campos) != len(COLUMNAS):
        raise DatoInvalido("fila_rota", f"tiene {len(campos)} columnas, van {len(COLUMNAS)}")
    d = dict(zip(COLUMNAS, campos))
    fila = Fila(
        nro=nro, cruda=cruda,
        cuit=n.normalizar_cuit(d["cuit"]),
        razon_social=n.normalizar_razon_social(d["razon_social"]),
        telefono=n.normalizar_telefono(d["telefono"]),
        email=n.normalizar_email(d["email"]),
        nro_contrato=n.normalizar_contrato(d["nro_contrato"]),
        capitas=n.normalizar_capitas(d["capitas"]),
        periodo=n.normalizar_periodo(d["periodo"]),
        importe=n.normalizar_monto(d["importe"]),
        vencimiento=n.normalizar_fecha(d["vencimiento"]),
    )
    if not cartera.capitas_min <= fila.capitas <= cartera.capitas_max:
        raise DatoInvalido("fuera_de_cartera", f"{fila.capitas} cápitas")
    return fila


def leer_filas(contenido: bytes, cartera: ReglasCartera) -> tuple[list[Fila], Reporte]:
    # Se parsea línea por línea: una comilla sin cerrar rompe esa fila y no el resto.
    lineas = [l.rstrip("\r").replace("\x00", "") for l in _decodificar(contenido).split("\n")]
    if [c.strip().lower() for c in lineas[0].split(";")] != COLUMNAS:
        raise ArchivoInvalido(f"Encabezado inesperado: {lineas[0][:200]!r}")

    con_datos = [(nro, l) for nro, l in enumerate(lineas[1:], start=2) if l.strip()]
    reporte = Reporte(total=len(con_datos))
    filas: list[Fila] = []
    for nro, cruda in con_datos:
        try:
            filas.append(_parsear(nro, cruda, cartera))
        except DatoInvalido as e:
            reporte.rechazar(nro, cruda, e.motivo, e.detalle)
        except csv.Error as e:
            reporte.rechazar(nro, cruda, "fila_rota", str(e))
    return filas, reporte


# ---------- 2. Conflictos dentro del archivo (sin base) ----------

def descartar_conflictos(filas: list[Fila], reporte: Reporte) -> list[Fila]:
    """Si dos filas se contradicen no elegimos una: se rechazan todas las involucradas."""
    cuits: defaultdict[str, set[str]] = defaultdict(set)
    for f in filas:
        cuits[f.nro_contrato].add(f.cuit)

    deudas: defaultdict[tuple[str, date], list[Fila]] = defaultdict(list)
    for f in filas:
        if len(cuits[f.nro_contrato]) > 1:
            reporte.rechazar(f.nro, f.cruda, "contrato_en_conflicto",
                             f"el contrato {f.nro_contrato} aparece con más de un CUIT")
        else:
            deudas[f.nro_contrato, f.periodo].append(f)

    buenas: list[Fila] = []
    for grupo in deudas.values():
        primera, *resto = grupo
        if len({(f.importe, f.vencimiento) for f in grupo}) > 1:
            nros = ", ".join(str(f.nro) for f in grupo)
            for f in grupo:
                reporte.rechazar(f.nro, f.cruda, "deuda_en_conflicto",
                                 f"importe o vencimiento distinto para la misma deuda: filas {nros}")
            continue
        buenas.append(primera)
        for f in resto:
            reporte.rechazar(f.nro, f.cruda, "fila_duplicada", f"repite la fila {primera.nro}")
    return sorted(buenas, key=lambda f: f.nro)


# ---------- 3. Guardar ----------

def _guardar_asegurado(cur: cursor, aseguradora_id: str, f: Fila, reporte: Reporte) -> int:
    cur.execute(
        """SELECT id, razon_social, telefono, email FROM asegurados
           WHERE aseguradora_id = %s AND cuit = %s""",
        (aseguradora_id, f.cuit),
    )
    existente = cur.fetchone()
    if existente is None:
        cur.execute(
            """INSERT INTO asegurados (aseguradora_id, cuit, razon_social, telefono, email)
               VALUES (%s, %s, %s, %s, %s) RETURNING id""",
            (aseguradora_id, f.cuit, f.razon_social, f.telefono, f.email),
        )
        return cur.fetchone()[0]

    asegurado_id, razon_social, telefono, email = existente
    if n.clave_nombre(razon_social) != n.clave_nombre(f.razon_social):
        reporte.avisar(f, "nombre_distinto", f"queda {razon_social!r}, vino {f.razon_social!r}")
    for campo, actual, nuevo in (("telefono", telefono, f.telefono), ("email", email, f.email)):
        if actual and nuevo and actual != nuevo:
            reporte.avisar(f, f"{campo}_distinto", f"queda {actual}, vino {nuevo}")
    # COALESCE devuelve el primer valor no nulo: completa lo que falta, no pisa nada.
    cur.execute(
        """UPDATE asegurados SET telefono = COALESCE(telefono, %s), email = COALESCE(email, %s)
           WHERE id = %s""",
        (f.telefono, f.email, asegurado_id),
    )
    return asegurado_id


def _guardar_fila(cur: cursor, aseguradora_id: str, f: Fila, reporte: Reporte) -> None:
    cur.execute(
        """SELECT c.id, c.capitas, a.cuit FROM contratos c JOIN asegurados a ON a.id = c.asegurado_id
           WHERE c.aseguradora_id = %s AND c.nro_contrato = %s""",
        (aseguradora_id, f.nro_contrato),
    )
    contrato = cur.fetchone()
    if contrato and contrato[2] != f.cuit:
        reporte.rechazar(f.nro, f.cruda, "contrato_en_conflicto",
                         f"el contrato {f.nro_contrato} ya está cargado con otro CUIT")
        return

    asegurado_id = _guardar_asegurado(cur, aseguradora_id, f, reporte)
    if contrato:
        contrato_id = contrato[0]
        if contrato[1] != f.capitas:
            reporte.avisar(f, "capitas_distintas", f"queda {contrato[1]}, vino {f.capitas}")
    else:
        cur.execute(
            """INSERT INTO contratos (aseguradora_id, asegurado_id, nro_contrato, capitas)
               VALUES (%s, %s, %s, %s) RETURNING id""",
            (aseguradora_id, asegurado_id, f.nro_contrato, f.capitas),
        )
        contrato_id = cur.fetchone()[0]

    cur.execute(
        """INSERT INTO deudas (contrato_id, periodo, importe, vencimiento)
           VALUES (%s, %s, %s, %s)
           ON CONFLICT (contrato_id, periodo) DO NOTHING RETURNING id""",
        (contrato_id, f.periodo, f.importe, f.vencimiento),
    )
    if cur.fetchone() is None:
        reporte.rechazar(f.nro, f.cruda, "deuda_ya_cargada", "vino en un archivo anterior")
        return
    reporte.ok += 1
    if f.telefono is None and f.email is None:
        reporte.avisar(f, "sin_contacto", "la fila no trae teléfono ni email utilizables")


def ingestar(conn: connection, nombre: str, contenido: bytes, config: ConfigAseguradora) -> Reporte:
    """Todo en la transacción de quien llama: o entra el archivo completo, o nada."""
    sha256 = hashlib.sha256(contenido).hexdigest()
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM ingestas WHERE aseguradora_id = %s AND sha256 = %s",
                    (config.id, sha256))
        if cur.fetchone():
            raise ArchivoInvalido("Este archivo ya se había cargado. No se cambió nada.")

        filas, reporte = leer_filas(contenido, config.cartera)
        filas = descartar_conflictos(filas, reporte)

        cur.execute("INSERT INTO aseguradoras (id, nombre) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    (config.id, config.nombre))
        for f in filas:
            _guardar_fila(cur, config.id, f, reporte)

        cur.execute(
            """INSERT INTO ingestas
                   (aseguradora_id, archivo, sha256, filas_total, filas_ok, filas_rechazadas)
               VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
            (config.id, nombre, sha256, reporte.total, reporte.ok, reporte.rechazadas),
        )
        ingesta_id = cur.fetchone()[0]
        cur.executemany(
            """INSERT INTO rechazos_ingesta
                   (ingesta_id, tipo, nro_fila, fila_cruda, motivo, detalle)
               VALUES (%s, %s, %s, %s, %s, %s)""",
            [(ingesta_id, x.tipo, x.nro_fila, x.fila_cruda, x.motivo, x.detalle)
             for x in sorted(reporte.novedades, key=lambda x: x.nro_fila)],
        )
    return reporte


def imprimir(reporte: Reporte) -> None:
    print(f"Filas: {reporte.total} | cargadas: {reporte.ok} | rechazadas: {reporte.rechazadas}")
    for tipo, titulo in (("rechazo", "Rechazos"), ("aviso", "Avisos (la fila se cargó igual)")):
        print(f"\n{titulo}:")
        for motivo, cantidad in reporte.por_motivo(tipo).most_common():
            print(f"  {cantidad:>3}  {motivo}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("archivo", type=Path)
    parser.add_argument("--aseguradora", default="demo_art")
    args = parser.parse_args()
    try:
        with transaccion() as conexion:
            resultado = ingestar(conexion, args.archivo.name, args.archivo.read_bytes(),
                                 cargar_config(args.aseguradora))
    except (ArchivoInvalido, FileNotFoundError) as e:
        raise SystemExit(f"Error: {e}")  # imprime el mensaje y sale con código 1
    imprimir(resultado)
