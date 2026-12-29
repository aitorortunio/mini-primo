"""Servidor web: chat simulado del asegurado y vista del operador.

Uso: python -m mini_primo.web.app   →   http://localhost:5001
"""
import os
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import anthropic
from flask import (
    Flask, abort, jsonify, redirect, render_template, request, send_from_directory, url_for,
)

from mini_primo.agente import repositorio as repo
from mini_primo.agente.llm import ajustes_desde_entorno, crear_cliente
from mini_primo.agente.loop import responder
from mini_primo.agente.prompt import TEXTO_INICIAL
from mini_primo.config import cargar_config
from mini_primo.db import transaccion
from mini_primo.formato import pesos
from mini_primo.web import consultas
from mini_primo.web.adjuntos import ImagenInvalida, guardar_foto

FOTOS = Path(__file__).resolve().parent.parent.parent / "data" / "adjuntos"


def hoy_en_argentina() -> date:
    return datetime.now(ZoneInfo("America/Argentina/Buenos_Aires")).date()


def crear_app(cliente: anthropic.Anthropic | None = None, url_db: str | None = None,
              carpeta_fotos: Path = FOTOS, aseguradora: str = "demo_art") -> Flask:
    """Arma la app. Recibir las dependencias por parámetro permite testearla con otras."""
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024  # más de 10 MB: Flask responde 413
    app.jinja_env.filters["pesos"] = pesos  # permite {{ monto | pesos }} en los templates
    config = cargar_config(aseguradora)
    ajustes = ajustes_desde_entorno()
    cliente = cliente or crear_cliente()

    @app.before_request  # corre antes de cada pedido; si devuelve algo, corta ahí
    def rechazar_otros_sitios():
        """Sin login, evita que otra página abierta en el navegador mande formularios acá."""
        origen = request.headers.get("Origin")
        if request.method == "POST" and origen and urlparse(origen).netloc != request.host:
            abort(403)

    def _conversacion_o_404(conn, conversacion_id: int) -> dict:
        return consultas.conversacion(conn, conversacion_id) or abort(404)  # abort lanza excepción

    # ---------- Asegurado ----------

    @app.get("/")
    def inicio():
        with transaccion(url_db) as conn:
            return render_template("inicio.html", contratos=consultas.contratos(conn, config.id),
                                   nombre=config.nombre)

    @app.post("/contratos/<int:contrato_id>/chat")  # <int:...> valida y convierte el parámetro
    def abrir_chat(contrato_id: int):
        """Abre el chat del contrato. Con nueva=1 cierra el actual y empieza otro."""
        with transaccion(url_db) as conn:
            if not any(c["id"] == contrato_id for c in consultas.contratos(conn, config.id)):
                abort(404)
            abierta = consultas.conversacion_abierta(conn, contrato_id)
            empezar_otra = request.form.get("nueva") == "1"
            if abierta and (not empezar_otra or abierta["estado"] == "humano"):
                conversacion_id = abierta["id"]  # un caso en manos de un humano no se abandona
            else:
                if abierta:
                    repo.cerrar_conversacion(conn, abierta["id"])
                conversacion_id = repo.crear_conversacion(conn, contrato_id)
                repo.guardar_mensaje(conn, conversacion_id, "agente",
                                     TEXTO_INICIAL.format(nombre=config.nombre))
        return redirect(url_for("chat", conversacion_id=conversacion_id))

    @app.get("/chat/<int:conversacion_id>")
    def chat(conversacion_id: int):
        with transaccion(url_db) as conn:
            return render_template("chat.html", conv=_conversacion_o_404(conn, conversacion_id),
                                   nombre=config.nombre)

    def _estado(conn, conversacion_id: int):
        conv = _conversacion_o_404(conn, conversacion_id)
        return jsonify(estado=conv["estado"], mensajes=consultas.mensajes(conn, conversacion_id))

    @app.get("/api/conversaciones/<int:conversacion_id>")
    def ver_conversacion(conversacion_id: int):
        with transaccion(url_db) as conn:
            return _estado(conn, conversacion_id)

    @app.post("/api/conversaciones/<int:conversacion_id>/mensajes")
    def enviar_mensaje(conversacion_id: int):
        texto = request.form.get("texto", "").strip()[:2000] or None
        foto = request.files.get("foto")
        with transaccion(url_db) as conn:
            if _conversacion_o_404(conn, conversacion_id)["estado"] == "cerrada":
                return jsonify(error="Esta conversación ya se cerró."), 409
            try:
                archivo = guardar_foto(foto.read(), carpeta_fotos) if foto else None
            except ImagenInvalida as e:
                return jsonify(error=str(e)), 400
            if not texto and not archivo:
                return jsonify(error="El mensaje está vacío."), 400
            mensaje_id = repo.guardar_mensaje(conn, conversacion_id, "asegurado", texto, archivo)
            conn.commit()  # el mensaje queda guardado aunque el agente falle
            responder(conn, cliente, ajustes, config, carpeta_fotos, hoy_en_argentina(),
                      conversacion_id, mensaje_id)
            return _estado(conn, conversacion_id)

    @app.get("/fotos/<nombre>")
    def foto(nombre: str):
        return send_from_directory(carpeta_fotos, nombre)  # impide salir de la carpeta con ../

    # ---------- Operador ----------

    @app.get("/operador")
    def operador():
        with transaccion(url_db) as conn:
            return render_template("operador.html",
                                   pendientes=consultas.escalamientos(conn, "pendiente"),
                                   resueltos=consultas.escalamientos(conn, "resuelto"))

    @app.get("/operador/<int:conversacion_id>")
    def caso(conversacion_id: int):
        with transaccion(url_db) as conn:
            return render_template(
                "caso.html", conv=_conversacion_o_404(conn, conversacion_id),
                mensajes=consultas.mensajes(conn, conversacion_id),
                pasos=consultas.pasos(conn, conversacion_id),
                escalamiento=consultas.escalamiento_pendiente(conn, conversacion_id))

    @app.post("/operador/<int:conversacion_id>")
    def atender(conversacion_id: int):
        texto = request.form.get("texto", "").strip()[:2000]
        with transaccion(url_db) as conn:
            if _conversacion_o_404(conn, conversacion_id)["estado"] != "humano":
                abort(409)
            if texto:
                repo.guardar_mensaje(conn, conversacion_id, "operador", texto)
            if request.form.get("accion") == "resolver":
                repo.resolver(conn, conversacion_id)
        # Redirigir después de un POST evita reenviar el formulario al recargar.
        return redirect(url_for("caso", conversacion_id=conversacion_id))

    @app.get("/metricas")
    def metricas():
        with transaccion(url_db) as conn:
            return render_template("metricas.html", m=consultas.metricas(conn))

    return app


if __name__ == "__main__":
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("AVISO: falta ANTHROPIC_API_KEY en .env. Las pantallas andan, pero todo mensaje "
              "va a terminar escalado por error_tecnico.")
    crear_app().run(host="127.0.0.1", port=5001)  # solo accesible desde esta máquina
