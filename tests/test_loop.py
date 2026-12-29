import json
from pathlib import Path

import pytest
from PIL import Image

from mini_primo.agente.herramientas import ESQUEMAS
from mini_primo.agente.llm import AjustesLLM
from mini_primo.agente.loop import MAX_VUELTAS, responder
from mini_primo.agente.prompt import TEXTO_ESCALADO
from tests.claude_falso import ClaudeFalso, texto, usa
from tests.datos import CONFIG, CUIT, HOY, Charla, crear_contrato, lectura

CONSULTA = usa(("consultar_deuda", {"cuit": CUIT}))


def charla(conn, mensaje: str) -> Charla:
    c = Charla(conn, crear_contrato(conn, 300_000))
    c.dice(mensaje)
    conn.commit()
    return c


def turno(c: Charla, falso: ClaudeFalso, carpeta="/no-existe"):
    return responder(c.conn, falso.cliente, AjustesLLM("modelo", "low"), CONFIG, Path(carpeta), HOY,
                     c.id, c.mensaje_id)


def test_herramienta_y_respuesta(conn):
    c = charla(conn, f"hola, {CUIT}")
    falso = ClaudeFalso(CONSULTA, texto("Debés $ 300.000,00"))
    assert turno(c, falso) == "Debés $ 300.000,00"

    primero, segundo = falso.pedidos
    assert primero["messages"][0]["role"] == "user" and primero["messages"][-1]["role"] == "user"
    assert "NO está verificada" in primero["system"]
    resultado = segundo["messages"][-1]["content"][0]
    assert resultado["tool_use_id"] == "toolu_0" and "300.000,00" in resultado["content"]
    assert c.consultar("SELECT nro_paso, tipo, herramienta FROM agent_steps ORDER BY nro_paso") == [
        (1, "llm", None), (2, "herramienta", "consultar_deuda"), (3, "llm", None)]


def test_dos_herramientas_vuelven_en_un_solo_mensaje(conn):
    c = charla(conn, f"{CUIT}, pago el martes")
    falso = ClaudeFalso(usa(("consultar_deuda", {"cuit": CUIT}),
                            ("registrar_promesa_de_pago", {"fecha": "2026-12-22"})), texto("Listo"))
    assert turno(c, falso) == "Listo"
    assert len(falso.pedidos[1]["messages"][-1]["content"]) == 2


def test_monto_inventado_se_corrige(conn):
    c = charla(conn, CUIT)
    falso = ClaudeFalso(CONSULTA, texto("Te lo dejo en $ 200.000"), texto("Debés $ 300.000"))
    assert turno(c, falso) == "Debés $ 300.000"
    assert "$ 200.000" in falso.pedidos[2]["messages"][-1]["content"]


def test_monto_inventado_dos_veces_escala_y_no_se_envia(conn):
    c = charla(conn, CUIT)
    assert turno(c, ClaudeFalso(CONSULTA, texto("$ 200.000"), texto("$ 123.000"))) == TEXTO_ESCALADO
    assert c.consultar("SELECT motivo FROM escalamientos") == [("error_tecnico",)]
    assert c.consultar("SELECT count(*) FROM mensajes WHERE texto LIKE '%$%'") == [(0,)]


def test_escalar_corta_el_loop_y_el_bot_no_responde_mas(conn):
    c = charla(conn, "los voy a denunciar")
    falso = ClaudeFalso(usa(("escalar_a_humano", {"motivo": "accion_legal", "resumen": "Amenaza"})))
    assert turno(c, falso) == TEXTO_ESCALADO
    assert len(falso.pedidos) == 1
    c.dice("hola?")
    conn.commit()
    assert turno(c, falso) is None and len(falso.pedidos) == 1


@pytest.mark.parametrize("guion", [
    [500], [{"stop_reason": "refusal", "content": []}], [{"stop_reason": "max_tokens", "content": []}],
    [texto("")], [CONSULTA] * MAX_VUELTAS,
], ids=["error_http", "rechazo", "cortada", "vacia", "demasiadas_vueltas"])
def test_fallas_terminan_en_un_humano(conn, guion):
    c = charla(conn, CUIT)
    assert turno(c, ClaudeFalso(*guion)) == TEXTO_ESCALADO
    assert c.consultar("SELECT motivo FROM escalamientos") == [("error_tecnico",)]
    assert c.consultar("SELECT count(*) FROM agent_steps WHERE tipo = 'error'") == [(1,)]


def test_mensaje_que_llega_durante_un_turno_queda_ultimo(conn):
    c = charla(conn, "uno")
    c.dice("dos")
    c.responde()  # la respuesta a "uno" se guardó después de "dos"
    conn.commit()
    falso = ClaudeFalso(texto("ok"))
    turno(c, falso)
    assert [m["content"] for m in falso.pedidos[0]["messages"][-3:]] == ["uno", "ok", "dos"]


def test_foto_de_punta_a_punta(conn, tmp_path):
    Image.new("RGB", (50, 50), "white").save(tmp_path / "a.png")
    c = charla(conn, CUIT)
    turno(c, ClaudeFalso(CONSULTA, texto("Debés $ 300.000")))
    c.dice(foto="a.png")
    conn.commit()
    falso = ClaudeFalso(usa(("leer_comprobante", {})), texto(lectura().model_dump_json()),
                        texto("¡Gracias! Registramos $ 300.000,00"))
    assert turno(c, falso, tmp_path).startswith("¡Gracias!")
    pedido_foto = falso.pedidos[1]
    assert "tools" not in pedido_foto and pedido_foto["output_config"]["format"]["type"] == "json_schema"
    assert "[El asegurado mandó una foto]" in json.dumps(falso.pedidos[0], ensure_ascii=False)
    assert c.consultar("SELECT estado FROM deudas") == [("pago_informado",)]


def test_todos_los_esquemas_son_estrictos():
    for e in ESQUEMAS:
        assert e["strict"] and e["input_schema"]["additionalProperties"] is False
