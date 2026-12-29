"""Registro de cada paso del agente en agent_steps."""
import json
import time
from typing import Any

from anthropic.types import Message
from psycopg2.extensions import connection


class Traza:
    """Hace commit en cada paso: lo que pasó queda escrito aunque el turno falle después."""

    def __init__(self, conn: connection, conversacion_id: int, mensaje_id: int):
        self.conn, self.conversacion_id, self.mensaje_id = conn, conversacion_id, mensaje_id
        self.nro = 0
        self._inicio = time.monotonic()

    def iniciar(self) -> None:
        """Arranca el cronómetro del próximo paso."""
        self._inicio = time.monotonic()

    def llm(self, respuesta: Message, entrada: Any, para: str | None = None) -> None:
        uso = respuesta.usage
        # La API informa aparte lo que se leyó o escribió en caché.
        tokens_entrada = (uso.input_tokens + (uso.cache_read_input_tokens or 0)
                          + (uso.cache_creation_input_tokens or 0))
        contenido = [b.model_dump(include={"type", "text", "name", "input"})
                     for b in respuesta.content if b.type in ("text", "tool_use")]
        salida = {"stop_reason": respuesta.stop_reason, "contenido": contenido,
                  "tokens_de_cache": uso.cache_read_input_tokens or 0}
        self._guardar("llm", para, entrada, salida, respuesta.model, tokens_entrada,
                      uso.output_tokens)

    def herramienta(self, nombre: str, entrada: Any, salida: Any) -> None:
        self._guardar("herramienta", nombre, entrada, salida)

    def error(self, detalle: str) -> None:
        self._guardar("error", None, None, {"detalle": detalle})

    def _guardar(self, tipo: str, herramienta: str | None, entrada: Any, salida: Any,
                 modelo: str | None = None, t_entrada: int | None = None,
                 t_salida: int | None = None) -> None:
        self.nro += 1
        with self.conn.cursor() as cur:
            cur.execute(
                """INSERT INTO agent_steps (conversacion_id, mensaje_id, nro_paso, tipo, herramienta,
                       entrada, salida, modelo, tokens_entrada, tokens_salida, duracion_ms)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (self.conversacion_id, self.mensaje_id, self.nro, tipo, herramienta,
                 json.dumps(entrada, ensure_ascii=False), json.dumps(salida, ensure_ascii=False),
                 modelo, t_entrada, t_salida, int((time.monotonic() - self._inicio) * 1000)),
            )
        self.conn.commit()
        self.iniciar()
