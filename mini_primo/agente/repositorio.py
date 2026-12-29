"""SQL de conversaciones y cobranza. Ninguna función hace commit: decide quien llama."""
import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from psycopg2.extensions import connection

from mini_primo.reglas.comprobante import CuotaPendiente, DatosComprobante, ResultadoComprobante
from mini_primo.reglas.plan_de_pago import Plan


@dataclass(frozen=True)
class Conversacion:
    id: int
    contrato_id: int
    estado: str
    verificada: bool
    cuit: str
    razon_social: str


@dataclass(frozen=True)
class DeudaPendiente:
    id: int
    periodo: date
    importe: Decimal
    vencimiento: date


@dataclass(frozen=True)
class CuotaDePlan(CuotaPendiente):
    vencimiento: date


@dataclass(frozen=True)
class EstadoDeuda:
    sueltas: list[DeudaPendiente]   # períodos que no están en un plan
    plan_id: int | None             # plan vigente, si hay
    cuotas: list[CuotaDePlan]       # cuotas sin pagar del plan vigente

    @property
    def total_suelto(self) -> Decimal:
        return sum((d.importe for d in self.sueltas), Decimal(0))

    @property
    def total(self) -> Decimal:
        return self.total_suelto + sum((c.importe for c in self.cuotas), Decimal(0))


# ---------- Conversaciones ----------

def crear_conversacion(conn: connection, contrato_id: int) -> int:
    with conn.cursor() as cur:
        cur.execute("INSERT INTO conversaciones (contrato_id) VALUES (%s) RETURNING id",
                    (contrato_id,))
        return cur.fetchone()[0]


def leer_conversacion(conn: connection, conversacion_id: int) -> Conversacion | None:
    with conn.cursor() as cur:
        cur.execute(
            """SELECT v.id, v.contrato_id, v.estado, v.verificada_en IS NOT NULL,
                      a.cuit, a.razon_social
               FROM conversaciones v
               JOIN contratos c ON c.id = v.contrato_id
               JOIN asegurados a ON a.id = c.asegurado_id
               WHERE v.id = %s""",
            (conversacion_id,),
        )
        fila = cur.fetchone()
    return Conversacion(*fila) if fila else None


def marcar_verificada(conn: connection, conversacion_id: int) -> None:
    with conn.cursor() as cur:
        cur.execute("UPDATE conversaciones SET verificada_en = now() WHERE id = %s",
                    (conversacion_id,))


def guardar_mensaje(conn: connection, conversacion_id: int, rol: str, texto: str | None,
                    adjunto: str | None = None) -> int:
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO mensajes (conversacion_id, rol, texto, adjunto_path)
               VALUES (%s, %s, %s, %s) RETURNING id""",
            (conversacion_id, rol, texto, adjunto),
        )
        return cur.fetchone()[0]


def historial(conn: connection, conversacion_id: int, hasta: int) -> list[tuple[str, str, bool]]:
    """(rol, texto, tiene_foto), terminando en el mensaje `hasta`.

    Si el asegurado mandó otro mensaje mientras el agente contestaba, el orden por id
    dejaría una respuesta al final. Por eso el mensaje a responder va siempre último.
    """
    with conn.cursor() as cur:
        cur.execute(
            """SELECT rol, COALESCE(texto, ''), adjunto_path IS NOT NULL FROM mensajes
               WHERE conversacion_id = %(conv)s AND (rol <> 'asegurado' OR id <= %(hasta)s)
               ORDER BY id = %(hasta)s, id""",  # false < true
            {"conv": conversacion_id, "hasta": hasta},
        )
        return cur.fetchall()


def textos_del_asegurado(conn: connection, conversacion_id: int) -> list[str]:
    with conn.cursor() as cur:
        cur.execute("""SELECT texto FROM mensajes WHERE conversacion_id = %s
                       AND rol = 'asegurado' AND texto IS NOT NULL""", (conversacion_id,))
        return [f[0] for f in cur.fetchall()]


# ---------- Deuda ----------

def estado_deuda(conn: connection, contrato_id: int) -> EstadoDeuda:
    with conn.cursor() as cur:
        cur.execute("""SELECT id, periodo, importe, vencimiento FROM deudas
                       WHERE contrato_id = %s AND estado = 'pendiente' ORDER BY periodo""",
                    (contrato_id,))
        sueltas = [DeudaPendiente(*f) for f in cur.fetchall()]
        cur.execute("SELECT id FROM planes_de_pago WHERE contrato_id = %s AND estado = 'vigente'",
                    (contrato_id,))
        plan = cur.fetchone()
        cuotas: list[CuotaDePlan] = []
        if plan:
            cur.execute("""SELECT id, numero, importe, vencimiento FROM cuotas
                           WHERE plan_id = %s AND estado = 'pendiente' ORDER BY numero""", plan)
            cuotas = [CuotaDePlan(*f) for f in cur.fetchall()]
    return EstadoDeuda(sueltas, plan[0] if plan else None, cuotas)


# ---------- Planes ----------

def proponer_plan(conn: connection, conv: Conversacion, mensaje_id: int, plan: Plan) -> None:
    with conn.cursor() as cur:
        cur.execute("""UPDATE planes_de_pago SET estado = 'cancelado'
                       WHERE contrato_id = %s AND estado = 'propuesto' AND cant_cuotas = %s""",
                    (conv.contrato_id, len(plan.cuotas)))
        cur.execute(
            """INSERT INTO planes_de_pago (contrato_id, conversacion_id, mensaje_id, deuda_base,
                                           cant_cuotas, tasa_mensual, total)
               VALUES (%s, %s, %s, %s, %s, %s, %s)""",
            (conv.contrato_id, conv.id, mensaje_id, plan.deuda_base, len(plan.cuotas),
             plan.tasa_mensual, plan.total),
        )


def activar_plan(conn: connection, conv: Conversacion, mensaje_id: int, plan: Plan,
                 deuda_ids: list[int]) -> bool:
    """Pasa a vigente una propuesta idéntica que el asegurado ya haya visto."""
    with conn.cursor() as cur:
        cur.execute(
            """UPDATE planes_de_pago p SET estado = 'vigente'
               WHERE p.conversacion_id = %s AND p.estado = 'propuesto'
                 AND p.cant_cuotas = %s AND p.deuda_base = %s AND p.total = %s
                 AND EXISTS (SELECT 1 FROM mensajes m      -- hubo una respuesta en el medio
                             WHERE m.conversacion_id = p.conversacion_id AND m.rol = 'agente'
                               AND m.id > p.mensaje_id AND m.id < %s)
               RETURNING p.id""",
            (conv.id, len(plan.cuotas), plan.deuda_base, plan.total, mensaje_id),
        )
        fila = cur.fetchone()
        if fila is None:
            return False
        cur.executemany(
            "INSERT INTO cuotas (plan_id, numero, importe, vencimiento) VALUES (%s, %s, %s, %s)",
            [(fila[0], c.numero, c.importe, c.vencimiento) for c in plan.cuotas],
        )
        # psycopg2 convierte una lista de Python en un array de Postgres: por eso ANY.
        cur.execute("UPDATE deudas SET estado = 'en_plan', plan_id = %s WHERE id = ANY(%s)",
                    (fila[0], deuda_ids))
        cur.execute("""UPDATE planes_de_pago SET estado = 'cancelado'
                       WHERE contrato_id = %s AND estado = 'propuesto'""", (conv.contrato_id,))
    return True


# ---------- Comprobantes ----------

def foto_sin_leer(conn: connection, conversacion_id: int) -> tuple[int, str] | None:
    """(mensaje_id, archivo) de la foto más antigua que todavía no se procesó."""
    with conn.cursor() as cur:
        cur.execute(
            """SELECT m.id, m.adjunto_path FROM mensajes m
               WHERE m.conversacion_id = %s AND m.rol = 'asegurado' AND m.adjunto_path IS NOT NULL
                 AND NOT EXISTS (SELECT 1 FROM comprobantes c WHERE c.mensaje_id = m.id)
               ORDER BY m.id LIMIT 1""",
            (conversacion_id,),
        )
        return cur.fetchone()


def operacion_usada(conn: connection, aseguradora_id: str, nro: str | None) -> bool:
    with conn.cursor() as cur:
        cur.execute("""SELECT EXISTS (SELECT 1 FROM comprobantes WHERE aseguradora_id = %s
                       AND nro_operacion = %s AND estado = 'validado')""", (aseguradora_id, nro))
        return cur.fetchone()[0]


def guardar_comprobante(conn: connection, aseguradora_id: str, contrato_id: int, mensaje_id: int,
                        extraccion: dict, datos: DatosComprobante,
                        resultado: ResultadoComprobante) -> bool:
    """False si otro pedido validó el mismo número de operación un instante antes."""
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO comprobantes (aseguradora_id, contrato_id, mensaje_id, extraccion, monto,
                                         fecha, nro_operacion, estado, motivos, cuota_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT DO NOTHING RETURNING id""",
            (aseguradora_id, contrato_id, mensaje_id, json.dumps(extraccion), datos.monto,
             datos.fecha, datos.nro_operacion, resultado.estado, list(resultado.motivos),
             resultado.cuota_id),
        )
        return cur.fetchone() is not None


def fotos_ilegibles(conn: connection, conversacion_id: int) -> int:
    with conn.cursor() as cur:
        cur.execute("""SELECT count(*) FROM comprobantes c JOIN mensajes m ON m.id = c.mensaje_id
                       WHERE m.conversacion_id = %s AND c.estado = 'ilegible'""",
                    (conversacion_id,))
        return cur.fetchone()[0]


def imputar_pago(conn: connection, contrato_id: int, plan_id: int | None,
                 cuota_id: int | None) -> None:
    """cuota_id None = pagó todo lo pendiente."""
    with conn.cursor() as cur:
        if cuota_id is not None:
            cur.execute("UPDATE cuotas SET estado = 'pago_informado' WHERE id = %s", (cuota_id,))
        else:
            cur.execute("""UPDATE deudas SET estado = 'pago_informado'
                           WHERE contrato_id = %s AND estado = 'pendiente'""", (contrato_id,))
            cur.execute("UPDATE cuotas SET estado = 'pago_informado' WHERE plan_id = %s", (plan_id,))
            cur.execute("""UPDATE planes_de_pago SET estado = 'cancelado'
                           WHERE contrato_id = %s AND estado = 'propuesto'""", (contrato_id,))
        # Si no quedan cuotas, el plan está cumplido y sus períodos, pagos.
        cur.execute(
            """UPDATE planes_de_pago SET estado = 'cumplido'
               WHERE id = %s AND NOT EXISTS (
                   SELECT 1 FROM cuotas WHERE plan_id = %s AND estado = 'pendiente')
               RETURNING id""",
            (plan_id, plan_id),
        )
        if cur.fetchone():
            cur.execute("UPDATE deudas SET estado = 'pago_informado' WHERE plan_id = %s", (plan_id,))


# ---------- Promesas y escalamientos ----------

def guardar_promesa(conn: connection, conv: Conversacion, fecha: date, monto: Decimal) -> None:
    with conn.cursor() as cur:
        cur.execute("""INSERT INTO promesas_de_pago
                           (contrato_id, conversacion_id, fecha_prometida, monto)
                       VALUES (%s, %s, %s, %s)""", (conv.contrato_id, conv.id, fecha, monto))


def escalar(conn: connection, conversacion_id: int, motivo: str, resumen: str) -> None:
    with conn.cursor() as cur:
        cur.execute("""INSERT INTO escalamientos (conversacion_id, motivo, resumen)
                       VALUES (%s, %s, %s) ON CONFLICT DO NOTHING""",
                    (conversacion_id, motivo, resumen))
        cur.execute("UPDATE conversaciones SET estado = 'humano' WHERE id = %s", (conversacion_id,))


def resolver(conn: connection, conversacion_id: int) -> None:
    """El operador terminó: la conversación vuelve al bot."""
    with conn.cursor() as cur:
        cur.execute("""UPDATE escalamientos SET estado = 'resuelto', resuelto_en = now()
                       WHERE conversacion_id = %s AND estado = 'pendiente'""", (conversacion_id,))
        cur.execute("UPDATE conversaciones SET estado = 'bot' WHERE id = %s AND estado = 'humano'",
                    (conversacion_id,))


def cerrar_conversacion(conn: connection, conversacion_id: int) -> None:
    with conn.cursor() as cur:
        cur.execute("UPDATE conversaciones SET estado = 'cerrada' WHERE id = %s", (conversacion_id,))
