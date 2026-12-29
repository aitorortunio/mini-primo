"""Fixtures compartidas: pytest las inyecta en los tests según el nombre del parámetro."""
import os
from collections.abc import Iterator

import psycopg2
import pytest
from psycopg2.extensions import connection

from mini_primo.db import base_descartable


@pytest.fixture(scope="session")  # se crea una sola vez para toda la corrida
def url_test() -> Iterator[str]:
    """Base descartable propia de esta corrida: no toca la demo y permite correr en paralelo."""
    with base_descartable(f"test_{os.getpid()}") as url:
        yield url  # lo que sigue corre cuando terminaron todos los tests


@pytest.fixture
def conn(url_test: str) -> Iterator[connection]:
    """Al final se vacía la base: los tests del agente hacen commit de verdad."""
    conexion = psycopg2.connect(url_test)
    yield conexion
    conexion.rollback()
    with conexion, conexion.cursor() as cur:
        cur.execute("TRUNCATE aseguradoras CASCADE")  # arrastra a todas las que la referencian
    conexion.close()
