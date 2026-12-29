from decimal import Decimal

import pytest

from tests.datos import CUIT, Charla, charla_verificada, crear_contrato, lectura


# ---------- Identidad ----------

def test_sin_cuit_no_se_informa_nada(conn):
    c = Charla(conn, crear_contrato(conn, 300_000))
    c.dice("cuánto debo?")
    r = c.usa("consultar_deuda", cuit=None)
    assert r.es_error and "300" not in str(r.datos)
    for nombre, args in [("generar_plan_de_pago", {"cantidad_cuotas": 3, "confirmado": False}),
                         ("registrar_promesa_de_pago", {"fecha": "2026-12-22"}),
                         ("leer_comprobante", {})]:
        assert c.usa(nombre, **args).datos["error"] == "identidad_sin_verificar"


def test_cuit_incompleto_se_vuelve_a_pedir(conn):
    c = Charla(conn, crear_contrato(conn, 300_000))
    c.dice("30-0000")
    r = c.usa("consultar_deuda", cuit="30-0000")
    assert r.es_error and not r.escalado


def test_cuit_de_otro_escala(conn):
    c = Charla(conn, crear_contrato(conn, 300_000))
    c.dice("30-00001001-0")
    assert c.usa("consultar_deuda", cuit="30-00001001-0").escalado
    assert c.consultar("SELECT motivo FROM escalamientos") == [("datos_no_coinciden",)]
    assert c.consultar("SELECT estado FROM conversaciones") == [("humano",)]


def test_el_modelo_no_puede_inventar_el_cuit(conn):
    c = Charla(conn, crear_contrato(conn, 300_000))
    c.dice("no me acuerdo el cuit")
    r = c.usa("consultar_deuda", cuit=CUIT)
    assert r.datos["error"] == "cuit_no_informado_por_el_asegurado"


def test_consultar_deuda(conn):
    c = charla_verificada(conn, 100_000, 200_000)
    d = c.usa("consultar_deuda", cuit=None).datos
    assert d["total_pendiente"] == "$ 300.000,00" and len(d["periodos_pendientes"]) == 2
    assert d["planes_posibles"][-1] == {
        "cantidad_cuotas": 6, "valor_cuota": "$ 59.000,00", "total": "$ 354.000,00"}


# ---------- Plan ----------

def test_un_plan_no_se_confirma_en_el_mismo_turno(conn):
    c = charla_verificada(conn, 300_000)
    c.usa("generar_plan_de_pago", cantidad_cuotas=3, confirmado=False)
    r = c.usa("generar_plan_de_pago", cantidad_cuotas=3, confirmado=True)
    assert r.datos["error"] == "plan_sin_proponer"
    c.dice("dale")  # escrito antes de que el agente le mostrara la propuesta
    assert c.usa("generar_plan_de_pago", cantidad_cuotas=3, confirmado=True).es_error


def _aceptar(c: Charla, n: int) -> None:
    c.usa("generar_plan_de_pago", cantidad_cuotas=n, confirmado=False)
    c.responde()
    c.dice("dale")
    assert c.usa("generar_plan_de_pago", cantidad_cuotas=n, confirmado=True).datos["estado"] == "vigente"


def test_aceptar_un_plan(conn):
    c = charla_verificada(conn, 100_000, 200_000)
    _aceptar(c, 4)
    assert c.consultar("SELECT DISTINCT estado FROM deudas") == [("en_plan",)]
    assert c.consultar("SELECT count(*), sum(importe) FROM cuotas") == [(4, Decimal("336000.00"))]
    r = c.usa("generar_plan_de_pago", cantidad_cuotas=2, confirmado=False)
    assert r.datos["error"] == "ya_hay_un_plan_vigente"


def test_confirmar_otra_cantidad_no_vale(conn):
    c = charla_verificada(conn, 300_000)
    c.usa("generar_plan_de_pago", cantidad_cuotas=3, confirmado=False)
    c.responde()
    c.dice("dale, en 6")
    assert c.usa("generar_plan_de_pago", cantidad_cuotas=6, confirmado=True).es_error


def test_12_cuotas_ofrece_alternativas_sin_escalar(conn):
    r = charla_verificada(conn, 300_000).usa("generar_plan_de_pago", cantidad_cuotas=12, confirmado=False)
    assert not r.escalado and [o["cantidad_cuotas"] for o in r.datos["opciones_posibles"]] == [2, 3, 4, 5, 6]


def test_deuda_sobre_el_tope_escala(conn):
    c = charla_verificada(conn, 2_300_000)
    assert c.usa("consultar_deuda", cuit=None).datos["planes_posibles"] == []
    assert c.usa("generar_plan_de_pago", cantidad_cuotas=3, confirmado=False).escalado


# ---------- Comprobantes ----------

def test_comprobante_por_el_total(conn):
    c = charla_verificada(conn, 100_000, 200_000)
    c.lecturas = [lectura()]
    c.dice(foto="a.png")
    r = c.usa("leer_comprobante")
    assert r.datos["estado"] == "validado" and r.datos["saldo_restante"] == "$ 0,00"
    assert c.consultar("SELECT DISTINCT estado FROM deudas") == [("pago_informado",)]
    assert c.usa("leer_comprobante").datos["error"] == "no_hay_foto_nueva"


def test_pagar_todas_las_cuotas_cumple_el_plan(conn):
    c = charla_verificada(conn, 300_000)
    _aceptar(c, 2)
    for i in (1, 2):
        c.lecturas = [lectura(monto="150000", nro_operacion=f"OP-{i}")]
        c.dice(foto=f"{i}.png")
        assert c.usa("leer_comprobante").datos["estado"] == "validado"
        esperado = ("vigente", "en_plan") if i == 1 else ("cumplido", "pago_informado")
        assert c.consultar("SELECT p.estado, d.estado FROM planes_de_pago p "
                           "JOIN deudas d ON d.plan_id = p.id") == [esperado]


def test_pagar_todo_junto_con_un_plan_vigente(conn):
    c = charla_verificada(conn, 300_000)
    _aceptar(c, 3)
    c.lecturas = [lectura()]
    c.dice(foto="a.png")
    assert c.usa("leer_comprobante").datos["saldo_restante"] == "$ 0,00"
    assert c.consultar("SELECT estado FROM planes_de_pago") == [("cumplido",)]


@pytest.mark.parametrize("cambios, motivo", [
    ({"monto": "$ 5.000"}, "monto_no_coincide"),
    ({"fecha": "01/01/2026"}, "fecha_vieja"),
    ({"titular_destino": "Otra Persona"}, "destino_incorrecto"),
    ({"titular_destino": None}, "destino_no_visible"),
])
def test_comprobante_invalido_escala_y_no_imputa(conn, cambios, motivo):
    c = charla_verificada(conn, 300_000)
    c.lecturas = [lectura(**cambios)]
    c.dice(foto="a.png")
    assert c.usa("leer_comprobante").escalado
    assert c.consultar("SELECT motivos FROM comprobantes") == [([motivo],)]
    assert c.consultar("SELECT estado FROM deudas") == [("pendiente",)]


def test_operacion_repetida_aunque_cambie_el_formato(conn):
    c = charla_verificada(conn, 300_000)
    _aceptar(c, 3)
    c.lecturas = [lectura(monto="100000", nro_operacion="op 1"), lectura(monto="100000", nro_operacion="OP-1")]
    c.dice(foto="a.png")
    assert not c.usa("leer_comprobante").escalado
    c.dice(foto="b.png")
    assert c.usa("leer_comprobante").escalado
    assert c.consultar("SELECT motivos FROM comprobantes ORDER BY id")[1] == (["operacion_repetida"],)


def test_segunda_foto_ilegible_escala(conn):
    c = charla_verificada(conn, 300_000)
    c.lecturas = [lectura(monto=None), lectura(es_comprobante=False)]
    c.dice(foto="a.png")
    r = c.usa("leer_comprobante")
    assert r.datos["estado"] == "ilegible" and not r.escalado
    c.dice(foto="b.png")
    assert c.usa("leer_comprobante").escalado


# ---------- Promesas ----------

@pytest.mark.parametrize("fecha, ok", [
    ("2026-12-20", True), ("2026-12-27", True), ("2026-12-28", False), ("2026-12-19", False),
    ("mañana", False),
])
def test_promesa(conn, fecha, ok):
    c = charla_verificada(conn, 300_000)
    assert c.usa("registrar_promesa_de_pago", fecha=fecha).es_error is not ok
    assert c.consultar("SELECT monto FROM promesas_de_pago") == ([(Decimal("300000.00"),)] if ok else [])


def test_promesa_con_plan_es_por_la_proxima_cuota(conn):
    c = charla_verificada(conn, 300_000)
    _aceptar(c, 3)
    assert c.usa("registrar_promesa_de_pago", fecha="2026-12-22").datos["monto"] == "$ 100.000,00"
