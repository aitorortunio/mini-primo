"""Siembra la base de la demo con 10 conversaciones reales con Claude.

Uso:
    python -m mini_primo.demo.sembrar               # falla si ya hay conversaciones
    python -m mini_primo.demo.sembrar --desde-cero  # borra las conversaciones y vuelve a sembrar

Sirve para que /metricas y la cola del operador tengan datos de verdad: cada respuesta la
escribe el modelo y cada paso queda en la traza. Cuesta unos US$ 0,50.
"""
import argparse
import io
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

from psycopg2.extensions import connection

from mini_primo.agente import repositorio as repo
from mini_primo.agente.llm import ajustes_desde_entorno, crear_cliente
from mini_primo.agente.loop import responder
from mini_primo.agente.prompt import TEXTO_INICIAL
from mini_primo.config import cargar_config
from mini_primo.db import transaccion
from mini_primo.demo.generar_comprobantes import dibujar
from mini_primo.web.adjuntos import guardar_foto
from mini_primo.web.app import FOTOS, hoy_en_argentina

CONFIG = cargar_config("demo_art")
CUIT = "{cuit}"
FOTO_VALIDA, FOTO_OTRO_MONTO = "FOTO_VALIDA", "FOTO_OTRO_MONTO"

# contrato → mensajes del asegurado. La mitad termina sola y la otra mitad escala.
GUIONES = {
    "500003": [CUIT, (FOTO_VALIDA, "Ya pagué todo, te mando el comprobante")],
    "500037": [CUIT, "Lo pago todo hoy", (FOTO_VALIDA, "Listo, ahí está")],
    "500033": [CUIT, "¿Lo puedo pagar en 3 cuotas?", "Sí, confirmo"],
    "500027": [CUIT, "Ahora no tengo, te lo pago el viernes"],
    "500005": [CUIT, "Te lo pago el lunes que viene"],
    "500031": [CUIT, "Quiero pagarlo en 12 cuotas", "No, necesito 12 sí o sí"],
    "500034": [CUIT, "Un empleado se cayó en la obra, ¿cómo hago la denuncia?"],
    "500025": [CUIT, "Ya pagué y me siguen reclamando. Se lo paso a mi abogado"],
    "500901": [CUIT, "Quiero pagarlo en 6 cuotas"],
    "500018": [CUIT, (FOTO_OTRO_MONTO, "Ahí te pagué")],
}

# Borra todo lo que generaron las conversaciones; la cartera cargada queda igual.
BORRAR = """
    DELETE FROM agent_steps; DELETE FROM comprobantes; DELETE FROM promesas_de_pago;
    DELETE FROM escalamientos;
    UPDATE deudas SET estado = 'pendiente', plan_id = NULL;
    DELETE FROM cuotas; DELETE FROM planes_de_pago;
    DELETE FROM mensajes; DELETE FROM conversaciones;
"""


def _foto(tipo: str, conn: connection, contrato_id: int, nro_contrato: str) -> str:
    total, ayer = repo.estado_deuda(conn, contrato_id).total, hoy_en_argentina() - timedelta(days=1)
    monto = total if tipo == FOTO_VALIDA else total + 5000
    imagen = dibujar(monto, ayer, f"SEM{nro_contrato}{int(monto)}", CONFIG.cobro.titular,
                     CONFIG.cobro.cbu)
    contenido = io.BytesIO()
    imagen.save(contenido, "PNG")
    return guardar_foto(contenido.getvalue(), FOTOS)


def sembrar_uno(nro_contrato: str, mensajes: list) -> str:
    cliente, ajustes = crear_cliente(), ajustes_desde_entorno()
    with transaccion() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT c.id, a.cuit FROM contratos c JOIN asegurados a ON a.id = c.asegurado_id
                           WHERE c.aseguradora_id = %s AND c.nro_contrato = %s""",
                        (CONFIG.id, nro_contrato))
            contrato_id, cuit = cur.fetchone()
        conv = repo.crear_conversacion(conn, contrato_id)
        repo.guardar_mensaje(conn, conv, "agente", TEXTO_INICIAL.format(nombre=CONFIG.nombre))
        conn.commit()
        for mensaje in mensajes:
            if repo.leer_conversacion(conn, conv).estado != "bot":
                break
            if isinstance(mensaje, tuple):
                tipo, texto = mensaje
                mid = repo.guardar_mensaje(conn, conv, "asegurado", texto,
                                           _foto(tipo, conn, contrato_id, nro_contrato))
            else:
                mid = repo.guardar_mensaje(conn, conv, "asegurado", mensaje.replace(CUIT, cuit))
            conn.commit()
            responder(conn, cliente, ajustes, CONFIG, FOTOS, hoy_en_argentina(), conv, mid)
        estado = repo.leer_conversacion(conn, conv).estado
    return f"{nro_contrato}: {'escalada' if estado == 'humano' else 'resuelta por el bot'}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--desde-cero", action="store_true",
                        help="borra todas las conversaciones de la demo antes de sembrar")
    args = parser.parse_args()
    with transaccion() as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM conversaciones")
        hay = cur.fetchone()[0]
        if hay and not args.desde_cero:
            raise SystemExit(f"Ya hay {hay} conversaciones. Usá --desde-cero para borrarlas y empezar de nuevo.")
        if hay:
            cur.execute(BORRAR)
            print(f"Borradas {hay} conversaciones.")
    print(f"Sembrando {len(GUIONES)} conversaciones con Claude real...", flush=True)
    with ThreadPoolExecutor(max_workers=len(GUIONES)) as pool:  # esperan a la API, no a la CPU
        for linea in pool.map(lambda g: sembrar_uno(*g), GUIONES.items()):
            print(" ", linea)
    print("Listo: abrí /metricas y /operador.")


if __name__ == "__main__":
    main()
