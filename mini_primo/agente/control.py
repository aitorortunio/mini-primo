"""Último control antes de enviar: ningún monto que no venga de una fuente confiable.

Detecta cifras ('$ 1.234,50', '50 mil', '120.000'). No detecta montos en letras
('cincuenta mil'); el prompt pide escribirlos siempre en números.
"""
import re
from collections.abc import Iterable
from decimal import Decimal

from mini_primo.ingesta.normalizar import DatoInvalido, normalizar_monto

_NUMERO = r"[0-9][0-9.,]*"
_PATRON = re.compile(
    rf"""(?P<signo>\$|\bARS)\s*(?P<a>{_NUMERO})(?:\s*(?P<ma>mil\b|mill[oó]n(?:es)?\b))?
       | \b(?P<b>{_NUMERO})\s*(?P<mb>mil\b|mill[oó]n(?:es)?\b|lucas\b|palos?\b|pesos\b)
       | (?<![0-9.,/-])(?P<c>[0-9]{{1,3}}(?:\.[0-9]{{3}})+(?:,[0-9]{{1,2}})?)(?![0-9/-])
       | (?<![0-9.,/-])(?P<d>[0-9]{{5,9}}(?:,[0-9]{{1,2}})?)(?![0-9/-])
    """,
    re.VERBOSE | re.IGNORECASE,  # VERBOSE permite espacios y saltos dentro del patrón
)


def extraer_montos(texto: str) -> dict[str, Decimal | None]:
    """{texto encontrado: valor}. None = parece un monto pero no se entiende."""
    montos: dict[str, Decimal | None] = {}
    for m in _PATRON.finditer(texto):
        numero = (m["a"] or m["b"] or m["c"] or m["d"]).rstrip(".,")
        unidad = (m["ma"] or m["mb"] or "").lower()
        factor = 1_000_000 if unidad.startswith(("mill", "palo")) else (
            1_000 if unidad in ("mil", "lucas") else 1)
        try:
            montos[m[0].strip()] = normalizar_monto(numero) * factor
        except DatoInvalido:
            montos[m[0].strip()] = Decimal(0) if not numero.strip("0.,") else None
    return montos


def montos_sin_respaldo(respuesta: str, fuentes: Iterable[str]) -> list[str]:
    """Montos de la respuesta que no aparecen en ninguna fuente."""
    permitidos = {v for f in fuentes for v in extraer_montos(f).values() if v is not None}
    return [t for t, v in extraer_montos(respuesta).items() if v not in permitidos]
