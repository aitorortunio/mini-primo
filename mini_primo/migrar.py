"""Aplica en orden los .sql de migrations/ que todavía no corrieron.

Uso: python -m mini_primo.migrar
"""
from pathlib import Path

from psycopg2.extensions import connection

from mini_primo.db import transaccion

CARPETA = Path(__file__).resolve().parent.parent / "migrations"


def migrar(conn: connection) -> list[str]:
    """Devuelve los nombres de las migraciones aplicadas. El commit lo hace quien llama."""
    aplicadas_ahora: list[str] = []
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                nombre      TEXT PRIMARY KEY,
                aplicada_en TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        cur.execute("SELECT nombre FROM schema_migrations")
        ya_aplicadas = {fila[0] for fila in cur.fetchall()}

        for archivo in sorted(CARPETA.glob("*.sql")):
            if archivo.name in ya_aplicadas:
                continue
            cur.execute(archivo.read_text(encoding="utf-8"))
            cur.execute("INSERT INTO schema_migrations (nombre) VALUES (%s)", (archivo.name,))
            aplicadas_ahora.append(archivo.name)
    return aplicadas_ahora


if __name__ == "__main__":
    with transaccion() as conexion:
        nuevas = migrar(conexion)
    print("Aplicadas: " + ", ".join(nuevas) if nuevas else "Nada para aplicar.")
