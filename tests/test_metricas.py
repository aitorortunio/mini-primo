from decimal import Decimal

from mini_primo.web import consultas
from mini_primo.web.app import crear_app
from tests.claude_falso import ClaudeFalso
from tests.datos import Charla, charla_verificada, crear_contrato, lectura


def test_metricas_vacias(conn):
    m = consultas.metricas(conn)
    assert m["conversaciones"] == 0 and m["pct_automaticas"] is None
    assert m["informado"] == m["en_planes"] == m["prometido"] == 0
    assert m["costo_por_conversacion"] is None


def test_metricas(conn, url_test, tmp_path):
    # 1) Plan de 3 cuotas, paga la primera y promete la segunda: no escala.
    c = charla_verificada(conn, 300_000)
    c.usa("generar_plan_de_pago", cantidad_cuotas=3, confirmado=False)
    c.responde()
    c.dice("dale")
    c.usa("generar_plan_de_pago", cantidad_cuotas=3, confirmado=True)
    c.dice("pagué la primera", foto="cuota1.png")
    c.lecturas.append(lectura(monto="$ 100.000,00"))
    assert c.usa("leer_comprobante").datos["estado"] == "validado"
    c.usa("registrar_promesa_de_pago", fecha="2026-12-22")

    # 2) Otra que escala por enojo.
    e = Charla(conn, crear_contrato(conn, 50_000, cuit="30712345671", nro="2"))
    e.dice("son un desastre")
    e.usa("escalar_a_humano", motivo="enojo", resumen="enojado")

    # 3) Promete y después paga todo: esa promesa ya no cuenta como "prometido".
    p = Charla(conn, crear_contrato(conn, 40_000, cuit="30000010053", nro="4"))
    p.dice("30000010053")
    assert not p.usa("consultar_deuda", cuit="30000010053").es_error
    p.usa("registrar_promesa_de_pago", fecha="2026-12-21")
    p.dice("ya pagué", foto="total.png")
    p.lecturas.append(lectura(monto="$ 40.000,00", nro_operacion="OP-2"))
    assert p.usa("leer_comprobante").datos["estado"] == "validado"

    # 4) Una abierta en la que el asegurado no escribió: no cuenta.
    Charla(conn, crear_contrato(conn, 10_000, cuit="30000010037", nro="3"))

    with conn.cursor() as cur:  # un paso de IA: 1.000 tokens de entrada y 100 de salida
        cur.execute("""INSERT INTO agent_steps (conversacion_id, mensaje_id, nro_paso, tipo, salida,
                                                modelo, tokens_entrada, tokens_salida, duracion_ms)
                       VALUES (%s, %s, 99, 'llm', '{"tokens_de_cache": 0}', 'claude-opus-5-5',
                               1000, 100, 2000)""", (c.id, c.mensaje_id))
    conn.commit()

    m = consultas.metricas(conn)
    assert (m["conversaciones"], m["automaticas"], m["pct_automaticas"]) == (3, 2, 67)
    assert m["informado"] == Decimal("140000.00")
    assert m["en_planes"] == Decimal("200000.00")
    assert m["prometido"] == Decimal("100000.00")  # solo la del plan: la otra ya se pagó
    assert m["por_motivo"] == [{"motivo": "enojo", "total": 1, "pendientes": 1}]
    assert round(m["costo_por_conversacion"], 6) == 0.002  # (1000 × 4 + 100 × 20) / 1M / 3

    pagina = crear_app(ClaudeFalso().cliente, url_test, tmp_path).test_client().get("/metricas").text
    assert "67 %" in pagina and "$ 140.000,00" in pagina and "enojo" in pagina
