"""El loop del agente, escrito a mano.

Un turno: mandarle la conversación al modelo; si pide herramientas, ejecutarlas y devolverle
los resultados; repetir hasta que responda con texto o haya que pasarle el caso a un humano.
"""
import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any

import anthropic
from psycopg2.extensions import connection

from mini_primo.agente import repositorio as repo
from mini_primo.agente.control import montos_sin_respaldo
from mini_primo.agente.herramientas import ESQUEMAS, Contexto, ejecutar
from mini_primo.agente.llm import AjustesLLM
from mini_primo.agente.prompt import TEXTO_ESCALADO, instrucciones
from mini_primo.agente.traza import Traza
from mini_primo.agente.vision import LecturaComprobante, leer_imagen
from mini_primo.config import ConfigAseguradora

MAX_VUELTAS = 8
log = logging.getLogger(__name__)


class TurnoFallido(Exception):
    """El agente no pudo terminar el turno: se escala como error_tecnico."""


@contextmanager
def _un_turno_a_la_vez(conn: connection, conversacion_id: int) -> Iterator[None]:
    """Si llegan dos mensajes juntos, el segundo espera a que termine el primero."""
    with conn.cursor() as cur:
        # Lock con nombre propio (no bloquea ninguna tabla); sobrevive a los commits.
        cur.execute("SELECT pg_advisory_lock(%s)", (conversacion_id,))
        conn.commit()
        try:
            yield
        finally:
            conn.rollback()  # por si quedó una transacción a medias
            cur.execute("SELECT pg_advisory_unlock(%s)", (conversacion_id,))
            conn.commit()


def _armar_mensajes(historial: list[tuple[str, str, bool]]) -> list[dict[str, Any]]:
    """Solo textos: los resultados de herramientas de otros turnos no se guardan acá,
    así el modelo tiene que volver a consultar la deuda en vez de usar un monto viejo."""
    # La API exige que el primer mensaje sea del usuario, y acá empieza hablando el bot.
    mensajes: list[dict[str, Any]] = [{"role": "user", "content": "[Inicio de la conversación]"}]
    for rol, texto, tiene_foto in historial:
        if rol == "asegurado":
            foto = "[El asegurado mandó una foto]" if tiene_foto else ""
            mensajes.append({"role": "user", "content": f"{foto}\n{texto}".strip()})
        else:
            prefijo = "[Respondió una persona del equipo] " if rol == "operador" else ""
            mensajes.append({"role": "assistant", "content": prefijo + texto})
    return mensajes


def responder(conn: connection, cliente: anthropic.Anthropic, ajustes: AjustesLLM,
              config: ConfigAseguradora, carpeta_fotos: Path, hoy: date,
              conversacion_id: int, mensaje_id: int) -> str | None:
    """Contesta un mensaje ya guardado. None = la conversación la lleva un humano."""
    with _un_turno_a_la_vez(conn, conversacion_id):
        conv = repo.leer_conversacion(conn, conversacion_id)
        if conv is None or conv.estado != "bot":
            return None

        traza = Traza(conn, conversacion_id, mensaje_id)

        def leer_foto(archivo: str) -> LecturaComprobante:
            traza.iniciar()
            lectura, respuesta = leer_imagen(cliente, ajustes, carpeta_fotos / archivo)
            traza.llm(respuesta, {"foto": archivo}, para="leer_comprobante")
            return lectura

        ctx = Contexto(conn, config, conversacion_id, mensaje_id, hoy, leer_foto)
        try:
            texto = _correr(ctx, conv, cliente, ajustes, traza)
        except Exception as e:  # amplio a propósito: el asegurado nunca se queda sin respuesta
            log.exception("Falló el turno de la conversación %s", conversacion_id)
            conn.rollback()
            traza.error(f"{type(e).__name__}: {e}"[:1000])
            repo.escalar(conn, conversacion_id, "error_tecnico",
                         "El agente no pudo responder. El detalle está en los pasos.")
            texto = None

        texto = texto or TEXTO_ESCALADO
        repo.guardar_mensaje(conn, conversacion_id, "agente", texto)
        conn.commit()
        return texto


def _correr(ctx: Contexto, conv: repo.Conversacion, cliente: anthropic.Anthropic,
            ajustes: AjustesLLM, traza: Traza) -> str | None:
    """Devuelve el texto para el asegurado, o None si se escaló."""
    historial = repo.historial(ctx.conn, conv.id, ctx.mensaje_id)
    mensajes = _armar_mensajes(historial)
    sistema = instrucciones(ctx.config, ctx.hoy, conv.verificada)
    fuentes = [historial[-1][1]]  # de dónde puede salir un monto: este mensaje y las herramientas
    ya_corregido = False

    for _ in range(MAX_VUELTAS):
        traza.iniciar()
        respuesta = cliente.messages.create(
            model=ajustes.modelo,
            max_tokens=8000,  # incluye lo que razona antes de contestar
            output_config={"effort": ajustes.esfuerzo},
            cache_control={"type": "ephemeral"},  # abarata reenviar lo mismo en cada vuelta
            system=sistema,
            tools=ESQUEMAS,
            messages=mensajes,
        )
        traza.llm(respuesta, mensajes[-1])
        # Se devuelve el contenido entero, sin tocar: incluye bloques internos de razonamiento.
        mensajes.append({"role": "assistant", "content": respuesta.content})

        if respuesta.stop_reason == "tool_use":
            resultados = []
            for pedido in (b for b in respuesta.content if b.type == "tool_use"):
                traza.iniciar()
                resultado = ejecutar(ctx, pedido.name, pedido.input)
                traza.herramienta(pedido.name, pedido.input, resultado.datos)  # commit de ambos
                if resultado.escalado:
                    return None
                contenido = json.dumps(resultado.datos, ensure_ascii=False)
                fuentes.append(contenido)
                resultados.append({"type": "tool_result", "tool_use_id": pedido.id,
                                   "content": contenido, "is_error": resultado.es_error})
            # Todos los resultados van juntos, en un solo mensaje.
            mensajes.append({"role": "user", "content": resultados})
            continue

        if respuesta.stop_reason != "end_turn":  # max_tokens, refusal...
            raise TurnoFallido(f"stop_reason={respuesta.stop_reason}")

        texto = "\n".join(b.text for b in respuesta.content if b.type == "text").strip()
        if not texto:
            raise TurnoFallido("respuesta vacía")
        inventados = montos_sin_respaldo(texto, fuentes)
        if not inventados:
            return texto
        if ya_corregido:
            raise TurnoFallido(f"montos sin respaldo: {inventados}")
        ya_corregido = True
        mensajes.append({"role": "user", "content": (
            f"[Control automático] Tu respuesta no se envió: {', '.join(inventados)} no sale de "
            "ninguna herramienta de este turno. Consultá la herramienta que corresponda o "
            "escribila de nuevo sin ese monto. No menciones este control.")})

    raise TurnoFallido(f"más de {MAX_VUELTAS} vueltas")
