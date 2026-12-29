"""Conexión a Postgres."""
import os
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg2
from dotenv import load_dotenv
from psycopg2.extensions import connection

load_dotenv()  # copia las variables de .env a os.environ (sin pisar las ya definidas)


def database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("Falta DATABASE_URL. Copiá .env.example a .env")
    return url


@contextmanager  # permite usar la función con `with`; lo que sigue al yield corre al salir
def transaccion(url: str | None = None) -> Iterator[connection]:
    """Commit si el bloque termina bien, rollback si lanza una excepción."""
    conn = psycopg2.connect(url or database_url())
    try:
        with conn:  # en psycopg2 esto maneja commit/rollback, pero NO cierra la conexión
            yield conn
    finally:
        conn.close()


@contextmanager
def base_descartable(sufijo: str) -> Iterator[str]:
    """Crea una base vacía con el schema al día, devuelve su URL y la borra al salir.

    La usan los tests y las evals: así nunca tocan la base de la demo y pueden correr en paralelo.
    """
    from psycopg2 import sql
    from psycopg2.extensions import make_dsn, parse_dsn

    from mini_primo.migrar import migrar  # importado acá: migrar importa este módulo

    partes = parse_dsn(database_url())
    nombre = f"{partes['dbname']}_{sufijo}"
    admin = psycopg2.connect(database_url())
    admin.autocommit = True  # CREATE/DROP DATABASE no se permiten dentro de una transacción
    try:
        with admin.cursor() as cur:
            cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(nombre)))
            try:
                url = make_dsn(**(partes | {"dbname": nombre}))
                with transaccion(url) as conn:
                    migrar(conn)
                yield url
            finally:
                cur.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(nombre)))
    finally:
        admin.close()
