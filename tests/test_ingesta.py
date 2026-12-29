from decimal import Decimal

import pytest

from mini_primo.config import cargar_config
from mini_primo.ingesta.cargar import ArchivoInvalido, COLUMNAS, ingestar
from mini_primo.ingesta.generar_csv import COLUMNAS as COLUMNAS_GENERADOR, generar

CONFIG = cargar_config("demo_art")
CUIT_A, CUIT_B = "30000010002", "30-00001001-0"


def fila(cuit=CUIT_A, nombre="Taller Uno", tel="1100000001", contrato="1", capitas="3",
         periodo="2026-10", importe="50000", venc="10/11/2026") -> str:
    return ";".join([cuit, nombre, tel, "", contrato, capitas, periodo, importe, venc])


def cargar(conn, *filas: str):
    contenido = "\n".join([";".join(COLUMNAS), *filas]).encode("cp1252")
    return ingestar(conn, "test.csv", contenido, CONFIG)


def consultar(conn, query: str):
    with conn.cursor() as cur:
        cur.execute(query)
        return cur.fetchall()


def test_el_csv_generado_es_reproducible():
    assert COLUMNAS_GENERADOR == COLUMNAS
    assert generar(7) == generar(7) != generar(8)


@pytest.mark.parametrize("seed", [42, 1, 2, 3])
def test_csv_generado_de_punta_a_punta(conn, seed):
    r = ingestar(conn, "export.csv", generar(seed).encode("cp1252"), CONFIG)

    assert r.por_motivo("rechazo") == {
        "monto_invalido": 3, "fecha_invalida": 1, "periodo_invalido": 1,
        "fuera_de_cartera": 1, "capitas_invalidas": 1, "razon_social_vacia": 1,
        "fila_duplicada": 1, "deuda_en_conflicto": 2, "contrato_en_conflicto": 2,
        "fila_rota": 2, "cuit_invalido": 4,  # la línea TOTAL tiene 9 columnas, sin CUIT
    }
    avisos = r.por_motivo("aviso")
    assert avisos["nombre_distinto"] == 1 and avisos["telefono_distinto"] == 1
    # Ninguna fila se pierde en silencio.
    assert r.total == r.ok + r.rechazadas
    assert consultar(conn, "SELECT count(*) FROM deudas") == [(r.ok,)]
    assert consultar(conn, "SELECT count(*) FROM rechazos_ingesta") == [(len(r.novedades),)]


def test_guarda_los_valores_normalizados(conn):
    cargar(conn, fila(cuit="30-00001000-2", nombre=" Ñandú  SRL", importe="$ 1.234,50"))
    assert consultar(conn, "SELECT cuit, razon_social, telefono FROM asegurados") == [
        ("30000010002", "Ñandú SRL", "5491100000001")]
    assert consultar(conn, "SELECT importe FROM deudas") == [(Decimal("1234.50"),)]


def test_fila_duplicada_se_carga_una_vez(conn):
    r = cargar(conn, fila(), fila(importe="50.000,00"))
    assert r.ok == 1 and r.por_motivo("rechazo") == {"fila_duplicada": 1}


def test_montos_distintos_no_carga_ninguno(conn):
    r = cargar(conn, fila(), fila(), fila(importe="60000"))
    assert r.ok == 0 and r.por_motivo("rechazo") == {"deuda_en_conflicto": 3}


def test_contrato_con_dos_cuit_no_carga_ninguno(conn):
    r = cargar(conn, fila(), fila(cuit=CUIT_B, periodo="2026-11"))
    assert r.ok == 0 and r.por_motivo("rechazo") == {"contrato_en_conflicto": 2}


def test_mismo_cuit_queda_el_primer_dato_no_vacio(conn):
    r = cargar(conn, fila(tel=""), fila(periodo="2026-11", nombre="Otro"),
               fila(periodo="2026-09", tel="1100000002"))
    assert r.ok == 3
    assert consultar(conn, "SELECT razon_social, telefono FROM asegurados") == [
        ("Taller Uno", "5491100000001")]
    assert r.por_motivo("aviso") == {
        "sin_contacto": 1, "nombre_distinto": 1, "telefono_distinto": 1}


def test_una_comilla_sin_cerrar_no_arrastra_a_las_demas(conn):
    r = cargar(conn, fila(nombre='"Taller'), fila(cuit=CUIT_B, contrato="2"))
    assert r.ok == 1 and r.por_motivo("rechazo") == {"fila_rota": 1}


def test_no_carga_dos_veces_el_mismo_archivo(conn):
    cargar(conn, fila())
    with pytest.raises(ArchivoInvalido):
        cargar(conn, fila())


def test_otro_archivo_no_pisa_lo_ya_cargado(conn):
    cargar(conn, fila())
    r = cargar(conn, fila(importe="99999"))
    assert r.por_motivo("rechazo") == {"deuda_ya_cargada": 1}
    r = cargar(conn, fila(cuit=CUIT_B, periodo="2026-11"))
    assert r.por_motivo("rechazo") == {"contrato_en_conflicto": 1}
    assert consultar(conn, "SELECT importe FROM deudas") == [(Decimal("50000.00"),)]


def test_encabezado_inesperado(conn):
    with pytest.raises(ArchivoInvalido):
        ingestar(conn, "x.csv", b"a;b;c\n1;2;3\n", CONFIG)
