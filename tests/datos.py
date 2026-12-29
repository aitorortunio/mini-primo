"""Atajos para armar escenarios en la base de test."""
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from psycopg2.extensions import connection

from mini_primo.agente import repositorio as repo
from mini_primo.agente.herramientas import Contexto, Resultado, ejecutar
from mini_primo.agente.vision import LecturaComprobante
from mini_primo.config import cargar_config

CONFIG = cargar_config("demo_art")
HOY = date(2026, 12, 20)
CUIT = "30000010002"


def lectura(**cambios: Any) -> LecturaComprobante:
    base = dict(es_comprobante=True, monto="$ 300.000,00", fecha="19/12/2026", nro_operacion="OP-1",
                titular_destino="Demo ART S.A.", cbu_destino=None)
    return LecturaComprobante(**(base | cambios))


def crear_contrato(conn: connection, *importes: int, cuit: str = CUIT, nro: str = "1") -> int:
    with conn.cursor() as cur:
        cur.execute("INSERT INTO aseguradoras VALUES ('demo_art', 'Demo ART') ON CONFLICT DO NOTHING")
        cur.execute("""INSERT INTO asegurados (aseguradora_id, cuit, razon_social)
                       VALUES ('demo_art', %s, 'Taller Uno') RETURNING id""", (cuit,))
        cur.execute("""INSERT INTO contratos (aseguradora_id, asegurado_id, nro_contrato, capitas)
                       VALUES ('demo_art', %s, %s, 3) RETURNING id""", (cur.fetchone()[0], nro))
        contrato_id = cur.fetchone()[0]
        for i, importe in enumerate(importes):
            cur.execute("INSERT INTO deudas (contrato_id, periodo, importe, vencimiento) "
                        "VALUES (%s, %s, %s, %s)",
                        (contrato_id, date(2026, 9 + i, 1), importe, date(2026, 10 + i, 10)))
    return contrato_id


@dataclass
class Charla:
    """Simula turnos: `dice` agrega un mensaje del asegurado; `usa` ejecuta una herramienta."""
    conn: connection
    contrato_id: int
    lecturas: list[LecturaComprobante] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.id = repo.crear_conversacion(self.conn, self.contrato_id)
        self.mensaje_id = repo.guardar_mensaje(self.conn, self.id, "agente", "Hola")

    def dice(self, texto: str | None = None, foto: str | None = None) -> None:
        self.mensaje_id = repo.guardar_mensaje(self.conn, self.id, "asegurado", texto, foto)

    def responde(self) -> None:
        repo.guardar_mensaje(self.conn, self.id, "agente", "ok")

    def usa(self, nombre: str, **argumentos: Any) -> Resultado:
        ctx = Contexto(self.conn, CONFIG, self.id, self.mensaje_id, HOY,
                       leer_foto=lambda archivo: self.lecturas.pop(0))
        return ejecutar(ctx, nombre, argumentos)

    def consultar(self, query: str) -> list[tuple]:
        with self.conn.cursor() as cur:
            cur.execute(query)
            return cur.fetchall()


def charla_verificada(conn: connection, *importes: int) -> Charla:
    charla = Charla(conn, crear_contrato(conn, *importes))
    charla.dice(f"mi cuit es {CUIT}")
    assert not charla.usa("consultar_deuda", cuit=CUIT).es_error
    return charla
