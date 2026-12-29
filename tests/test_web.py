import io

import pytest
from PIL import Image

from mini_primo.web.app import crear_app
from tests.claude_falso import ClaudeFalso, texto, usa
from tests.datos import CUIT, crear_contrato


@pytest.fixture
def armar(conn, url_test, tmp_path):
    """Devuelve una función que crea la app con un guion y abre un chat."""
    def _armar(*guion):
        contrato_id = crear_contrato(conn, 300_000)
        conn.commit()
        falso = ClaudeFalso(*guion)
        # test_client simula un navegador sin levantar un servidor
        web = crear_app(falso.cliente, url_test, tmp_path).test_client()
        r = web.post(f"/contratos/{contrato_id}/chat")
        return web, r.headers["Location"].rsplit("/", 1)[1], contrato_id
    return _armar


def png() -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (3000, 100), "white").save(b, "PNG")
    return b.getvalue()


def test_chat_completo(armar):
    web, conv, contrato = armar(usa(("consultar_deuda", {"cuit": CUIT})), texto("Debés $ 300.000"))
    assert "$ 300.000,00" in web.get("/").text
    assert web.get(f"/chat/{conv}").status_code == 200
    r = web.post(f"/api/conversaciones/{conv}/mensajes", data={"texto": CUIT}).json
    assert [m["rol"] for m in r["mensajes"]] == ["agente", "asegurado", "agente"]
    # volver a entrar sigue la misma charla; "nueva" empieza otra
    assert web.post(f"/contratos/{contrato}/chat").headers["Location"].endswith(f"/{conv}")
    assert not web.post(f"/contratos/{contrato}/chat", data={"nueva": "1"}).headers["Location"].endswith(f"/{conv}")
    assert web.post(f"/api/conversaciones/{conv}/mensajes", data={"texto": "hola"}).status_code == 409


def test_operador_responde_y_devuelve_al_bot(armar):
    web, conv, _ = armar(
        usa(("escalar_a_humano", {"motivo": "enojo", "resumen": "<b>furioso</b>"})), texto("Hola de nuevo"))
    web.post(f"/api/conversaciones/{conv}/mensajes", data={"texto": "son un desastre"})
    cola = web.get("/operador").text
    assert "enojo" in cola and "&lt;b&gt;furioso" in cola
    assert "escalar_a_humano" in web.get(f"/operador/{conv}").text

    web.post(f"/operador/{conv}", data={"texto": "Soy Ana", "accion": "responder"})
    assert web.get(f"/api/conversaciones/{conv}").json["estado"] == "humano"
    web.post(f"/operador/{conv}", data={"texto": "", "accion": "resolver"})
    r = web.post(f"/api/conversaciones/{conv}/mensajes", data={"texto": "gracias"}).json
    assert r["estado"] == "bot" and r["mensajes"][-1]["texto"] == "Hola de nuevo"


def test_fotos(armar, tmp_path):
    web, conv, _ = armar(texto("Pasame el CUIT"))
    url = f"/api/conversaciones/{conv}/mensajes"
    assert web.post(url, data={"foto": (io.BytesIO(b"<html>"), "a.png")}).status_code == 400
    assert web.post(url, data={"texto": "  "}).status_code == 400
    r = web.post(url, data={"foto": (io.BytesIO(png()), "../../a.png")}).json
    nombre = r["mensajes"][1]["foto"]
    assert Image.open(tmp_path / nombre).width == 1568
    assert web.get(f"/fotos/{nombre}").status_code == 200


def test_rechaza_formularios_de_otros_sitios_e_ids_inexistentes(armar):
    web, conv, contrato = armar()
    r = web.post(f"/contratos/{contrato}/chat", headers={"Origin": "http://otro.example"})
    assert r.status_code == 403
    assert web.get("/chat/999999").status_code == 404
    assert web.post("/contratos/999999/chat").status_code == 404
