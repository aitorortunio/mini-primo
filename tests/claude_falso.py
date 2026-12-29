"""Cliente real de Anthropic con la red reemplazada por respuestas guionadas.

El SDK arma y parsea los pedidos como siempre: solo se simula el servidor.
"""
import json
from typing import Any

import anthropic
import httpx2


def texto(t: str) -> dict[str, Any]:
    return {"stop_reason": "end_turn", "content": [{"type": "text", "text": t}]}


def usa(*pedidos: tuple[str, dict[str, Any]]) -> dict[str, Any]:
    return {"stop_reason": "tool_use", "content": [
        {"type": "tool_use", "id": f"toolu_{i}", "name": n, "input": a}
        for i, (n, a) in enumerate(pedidos)]}


class ClaudeFalso:
    def __init__(self, *guion: dict[str, Any] | int):
        self.guion = list(guion)  # un int simula un error HTTP con ese código
        self.pedidos: list[dict[str, Any]] = []
        self.cliente = anthropic.Anthropic(
            api_key="test", max_retries=0,
            http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(self._atender)))

    def _atender(self, request: httpx2.Request) -> httpx2.Response:
        self.pedidos.append(json.loads(request.content))
        paso = self.guion.pop(0)
        if isinstance(paso, int):
            return httpx2.Response(paso, json={"type": "error", "error": {
                "type": "api_error", "message": "falla simulada"}})
        return httpx2.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": "falso",
            "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 5}, **paso})
