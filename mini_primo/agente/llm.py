"""Cliente de Anthropic y ajustes del modelo, desde variables de entorno."""
import os
from dataclasses import dataclass

import anthropic


@dataclass(frozen=True)
class AjustesLLM:
    modelo: str
    esfuerzo: str  # low | medium | high: cuánto razona (y cuánto tarda y cuesta)


def ajustes_desde_entorno() -> AjustesLLM:
    return AjustesLLM(os.environ.get("LLM_MODEL") or "claude-opus-5-5",
                      os.environ.get("LLM_EFFORT") or "low")


def crear_cliente() -> anthropic.Anthropic:
    """Lee ANTHROPIC_API_KEY del entorno. El SDK reintenta solo los errores transitorios."""
    return anthropic.Anthropic(timeout=60.0, max_retries=2)


# US$ por millón de tokens: (entrada sin caché, leída de caché, salida). Fuente: precios públicos.
PRECIOS = {"claude-opus-5-5": (4.0, 0.20, 20.0), "claude-sonnet-5-5": (2.0, 0.10, 10.0),
           "claude-haiku-5-5": (0.10, 0.01, 0.50)}


def costo_usd(modelo: str, entrada: int, de_cache: int, salida: int) -> float:
    """Aproximado: no distingue la escritura en caché, que cuesta un poco más que la entrada."""
    p_entrada, p_cache, p_salida = PRECIOS.get(modelo, PRECIOS["claude-opus-5-5"])
    return ((entrada - de_cache) * p_entrada + de_cache * p_cache + salida * p_salida) / 1e6
