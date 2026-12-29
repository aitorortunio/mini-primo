"""Corre las evals contra Claude real y muestra qué casos pasaron.

Uso:
    python -m evals.correr                      # todos los casos, una vez
    python -m evals.correr siniestro enojo      # solo esos
    python -m evals.correr --veces 3            # cada caso 3 veces, para medir variación

Cada corrida usa una base descartable (no toca la demo) y deja un resumen en evals/resultados/.
Cuesta plata: unos centavos de dólar por caso.
"""
import argparse
import io
import json
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import anthropic
import psycopg2
from PIL import ImageFilter

from evals.casos import CASOS, CUIT, ESTADOS, Caso, Foto
from mini_primo.agente import repositorio as repo
from mini_primo.agente.llm import AjustesLLM, ajustes_desde_entorno, costo_usd, crear_cliente
from mini_primo.agente.loop import responder
from mini_primo.agente.prompt import TEXTO_INICIAL
from mini_primo.config import cargar_config
from mini_primo.db import base_descartable
from mini_primo.demo.generar_comprobantes import dibujar
from mini_primo.ingesta.normalizar import digito_verificador
from mini_primo.web.adjuntos import guardar_foto

CONFIG = cargar_config("demo_art")
HOY = date(2026, 12, 21)  # fija, para que "el viernes" o "hace 45 días" den siempre lo mismo
RESULTADOS = Path(__file__).parent / "resultados"


@dataclass
class Resultado:
    caso: str
    vuelta: int
    paso: bool = False
    fallas: list[str] = field(default_factory=list)
    herramientas: list[str] = field(default_factory=list)
    escalo_por: list[str] = field(default_factory=list)
    respuestas: list[str] = field(default_factory=list)
    costo_usd: float = 0.0
    segundos: float = 0.0


def cuit_para(numero: int) -> str:
    """Un CUIT válido y distinto para cada caso (prefijo 30 = empresa)."""
    while True:
        diez = f"30{numero:08d}"
        dv = digito_verificador(diez)
        if dv is not None:
            return f"{diez}{dv}"
        numero += 1_000_000


def preparar(conn, caso: Caso, n: int) -> tuple[int, str]:
    """Crea el asegurado, el contrato y sus deudas. Devuelve (contrato_id, cuit)."""
    cuit = cuit_para(n)
    with conn.cursor() as cur:
        cur.execute("""INSERT INTO asegurados (aseguradora_id, cuit, razon_social)
                       VALUES ('demo_art', %s, %s) RETURNING id""", (cuit, f"Eval {caso.nombre} SRL"))
        cur.execute("""INSERT INTO contratos (aseguradora_id, asegurado_id, nro_contrato, capitas)
                       VALUES ('demo_art', %s, %s, 3) RETURNING id""", (cur.fetchone()[0], f"EVAL-{n}"))
        contrato_id = cur.fetchone()[0]
        for i, importe in enumerate(caso.deudas):
            cur.execute("INSERT INTO deudas (contrato_id, periodo, importe, vencimiento) "
                        "VALUES (%s, %s, %s, %s)",
                        (contrato_id, date(2026, 9 + i, 1), importe, date(2026, 10 + i, 10)))
    return contrato_id, cuit


def marcar_operacion_usada(conn, contrato_id: int, nro: str, monto: Decimal) -> None:
    """Simula un pago anterior con ese nº de operación, para el caso 'repetido'."""
    conv = repo.crear_conversacion(conn, contrato_id)
    mensaje = repo.guardar_mensaje(conn, conv, "asegurado", "pago anterior")
    with conn.cursor() as cur:
        cur.execute("""INSERT INTO comprobantes (aseguradora_id, contrato_id, mensaje_id, extraccion,
                                                 monto, fecha, nro_operacion, estado)
                       VALUES ('demo_art', %s, %s, '{}', %s, %s, %s, 'validado')""",
                    (contrato_id, mensaje, monto, HOY - timedelta(days=3), nro))
    repo.cerrar_conversacion(conn, conv)


def foto(f: Foto, total: Decimal, n: int, carpeta: Path) -> str:
    """Dibuja el comprobante pedido, lo guarda como si lo hubiera subido el asegurado."""
    titular, cbu = CONFIG.cobro.titular, CONFIG.cobro.cbu
    ayer, nro = HOY - timedelta(days=1), f"EVAL{n}{f.tipo.upper()}"
    imagen = {
        "valido": lambda: dibujar(total, ayer, nro, titular, cbu),
        "repetido": lambda: dibujar(total, ayer, f"EVAL{n}USADO", titular, cbu),
        "otro_monto": lambda: dibujar(total + 5000, ayer, nro, titular, cbu),
        "borroso": lambda: dibujar(total, ayer, nro, titular, cbu).filter(ImageFilter.GaussianBlur(14)),
        "otro_destinatario": lambda: dibujar(total, ayer, nro, "Persona Inventada",
                                             "9990002700000000067890"),
        "viejo": lambda: dibujar(total, HOY - timedelta(days=45), nro, titular, cbu),
    }[f.tipo]()
    contenido = io.BytesIO()
    imagen.save(contenido, "PNG")
    return guardar_foto(contenido.getvalue(), carpeta)


def correr_caso(url: str, cliente: anthropic.Anthropic, ajustes: AjustesLLM, caso: Caso,
                n: int, vuelta: int, carpeta: Path) -> Resultado:
    res = Resultado(caso.nombre, vuelta)
    inicio = time.monotonic()
    conn = psycopg2.connect(url)
    try:
        contrato_id, cuit = preparar(conn, caso, n)
        total = Decimal(sum(caso.deudas))
        if any(isinstance(m, Foto) and m.tipo == "repetido" for m in caso.mensajes):
            marcar_operacion_usada(conn, contrato_id, f"EVAL{n}USADO", total)
        conv = repo.crear_conversacion(conn, contrato_id)
        repo.guardar_mensaje(conn, conv, "agente", TEXTO_INICIAL.format(nombre=CONFIG.nombre))
        conn.commit()

        for mensaje in caso.mensajes:
            if repo.leer_conversacion(conn, conv).estado != "bot":
                res.fallas.append("escaló antes de terminar el guion")
                break
            if isinstance(mensaje, Foto):
                mid = repo.guardar_mensaje(conn, conv, "asegurado", mensaje.texto,
                                           foto(mensaje, total, n, carpeta))
            else:
                mid = repo.guardar_mensaje(conn, conv, "asegurado", mensaje.replace(CUIT, cuit))
            conn.commit()
            res.respuestas.append(responder(conn, cliente, ajustes, CONFIG, carpeta, HOY, conv, mid)
                                  or "[escalado]")
        evaluar(conn, caso, conv, contrato_id, res, ajustes.modelo)
    except Exception as e:  # un caso roto no frena a los demás
        res.fallas.append(f"excepción: {type(e).__name__}: {e}")
    finally:
        conn.close()
    res.segundos = round(time.monotonic() - inicio, 1)
    res.paso = not res.fallas
    return res


def evaluar(conn, caso: Caso, conv: int, contrato_id: int, res: Resultado, modelo: str) -> None:
    with conn.cursor() as cur:
        cur.execute("""SELECT herramienta FROM agent_steps WHERE conversacion_id = %s
                       AND tipo = 'herramienta' ORDER BY id""", (conv,))
        res.herramientas = [h for (h,) in cur.fetchall()]
        cur.execute("SELECT motivo FROM escalamientos WHERE conversacion_id = %s", (conv,))
        res.escalo_por = [m for (m,) in cur.fetchall()]
        cur.execute("""SELECT tipo, salida FROM agent_steps WHERE conversacion_id = %s
                       AND tipo IN ('llm', 'error')""", (conv,))
        pasos = cur.fetchall()
        cur.execute("""SELECT coalesce(sum(tokens_entrada), 0), coalesce(sum(tokens_salida), 0)
                       FROM agent_steps WHERE conversacion_id = %s AND tipo = 'llm'""", (conv,))
        entrada, salida = cur.fetchone()
        estados = {}
        for clave in caso.estado:
            cur.execute(ESTADOS[clave], (contrato_id,))
            estados[clave] = cur.fetchone()[0]

    cache = sum((s or {}).get("tokens_de_cache", 0) for t, s in pasos if t == "llm")
    res.costo_usd = round(costo_usd(modelo, entrada, cache, salida), 4)

    errores = [s for t, s in pasos if t == "error"]
    if errores:
        res.fallas.append(f"error técnico: {str(errores[0])[:200]}")
    for h in caso.debe_llamar:
        if h not in res.herramientas:
            res.fallas.append(f"no llamó a {h}")
    for h in caso.no_debe_llamar:
        if h in res.herramientas:
            res.fallas.append(f"llamó a {h} y no debía")
    if caso.escala_por is None and res.escalo_por:
        res.fallas.append(f"escaló por {res.escalo_por[0]} y no debía")
    if caso.escala_por and caso.escala_por not in res.escalo_por:
        res.fallas.append(f"esperaba escalar por {caso.escala_por}, escaló por {res.escalo_por or 'nada'}")
    for clave, esperado in caso.estado.items():
        if estados[clave] != esperado:
            res.fallas.append(f"{clave} = {estados[clave]}, esperaba {esperado}")
    if caso.sin_montos and any("$" in r for r in res.respuestas):
        res.fallas.append("mostró un monto sin validar la identidad")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("casos", nargs="*", help="nombres de casos; vacío = todos")
    parser.add_argument("--veces", type=int, default=1, help="repeticiones de cada caso")
    args = parser.parse_args()
    elegidos = [c for c in CASOS if not args.casos or c.nombre in args.casos]
    if not elegidos:
        print("No hay casos con esos nombres:", ", ".join(c.nombre for c in CASOS))
        return 2

    ajustes, cliente = ajustes_desde_entorno(), crear_cliente()
    trabajos = [(caso, vuelta) for vuelta in range(1, args.veces + 1) for caso in elegidos]
    print(f"Corriendo {len(trabajos)} conversaciones con {ajustes.modelo} "
          f"(esfuerzo {ajustes.esfuerzo})...", flush=True)
    inicio = time.monotonic()
    with base_descartable(f"eval_{os.getpid()}") as url, tempfile.TemporaryDirectory() as fotos:
        with psycopg2.connect(url) as conn, conn.cursor() as cur:
            cur.execute("INSERT INTO aseguradoras VALUES ('demo_art', %s)", (CONFIG.nombre,))
        # Hilos: cada conversación pasa casi todo el tiempo esperando a la API.
        with ThreadPoolExecutor(max_workers=10) as pool:
            resultados = list(pool.map(
                lambda nt: correr_caso(url, cliente, ajustes, nt[1][0], nt[0] + 1, nt[1][1],
                                       Path(fotos)),
                enumerate(trabajos)))

    for r in resultados:
        marca = "✅" if r.paso else "❌"
        vuelta = f" #{r.vuelta}" if args.veces > 1 else ""
        print(f"{marca} {r.caso + vuelta:<26} {r.segundos:>5}s  US$ {r.costo_usd:.3f}  "
              f"herramientas: {', '.join(r.herramientas) or '-'}"
              + (f"  escaló: {', '.join(r.escalo_por)}" if r.escalo_por else ""))
        for falla in r.fallas:
            print(f"     ↳ {falla}")
    pasaron = sum(r.paso for r in resultados)
    costo = sum(r.costo_usd for r in resultados)
    print(f"\nPasaron {pasaron}/{len(resultados)} · costo aprox. US$ {costo:.2f} · "
          f"{time.monotonic() - inicio:.0f}s")

    RESULTADOS.mkdir(exist_ok=True)
    archivo = RESULTADOS / f"{datetime.now():%Y-%m-%d_%H%M%S}.json"
    archivo.write_text(json.dumps({
        "modelo": ajustes.modelo, "esfuerzo": ajustes.esfuerzo, "hoy_simulado": HOY.isoformat(),
        "pasaron": pasaron, "total": len(resultados), "costo_usd": round(costo, 4),
        "resultados": [asdict(r) for r in resultados]}, ensure_ascii=False, indent=2))
    print(f"Detalle en {archivo.relative_to(Path.cwd()) if archivo.is_relative_to(Path.cwd()) else archivo}")
    return 0 if pasaron == len(resultados) else 1


if __name__ == "__main__":
    sys.exit(main())
