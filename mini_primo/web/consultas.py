"""SQL de solo lectura para las pantallas."""
from typing import Any

from psycopg2.extensions import connection
from psycopg2.extras import RealDictCursor  # devuelve cada fila como dict en vez de tupla

from mini_primo.agente.llm import costo_usd


def _filas(conn: connection, query: str, *parametros: Any) -> list[dict[str, Any]]:
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(query, parametros)
        return cur.fetchall()


def contratos(conn: connection, aseguradora_id: str) -> list[dict[str, Any]]:
    return _filas(conn, """
        SELECT c.id, c.nro_contrato, c.capitas, a.razon_social, a.cuit,
               COALESCE((SELECT sum(importe) FROM deudas d
                         WHERE d.contrato_id = c.id AND d.estado = 'pendiente'), 0)
             + COALESCE((SELECT sum(q.importe) FROM cuotas q JOIN planes_de_pago p ON p.id = q.plan_id
                         WHERE p.contrato_id = c.id AND p.estado = 'vigente'
                           AND q.estado = 'pendiente'), 0) AS deuda
        FROM contratos c JOIN asegurados a ON a.id = c.asegurado_id
        WHERE c.aseguradora_id = %s ORDER BY c.nro_contrato""", aseguradora_id)


def conversacion(conn: connection, conversacion_id: int) -> dict[str, Any] | None:
    filas = _filas(conn, """
        SELECT v.id, v.estado, v.contrato_id, c.nro_contrato, a.razon_social, a.cuit
        FROM conversaciones v JOIN contratos c ON c.id = v.contrato_id
        JOIN asegurados a ON a.id = c.asegurado_id WHERE v.id = %s""", conversacion_id)
    return filas[0] if filas else None


def conversacion_abierta(conn: connection, contrato_id: int) -> dict[str, Any] | None:
    filas = _filas(conn, """SELECT id, estado FROM conversaciones
                            WHERE contrato_id = %s AND estado <> 'cerrada'
                            ORDER BY id DESC LIMIT 1""", contrato_id)
    return filas[0] if filas else None


def mensajes(conn: connection, conversacion_id: int) -> list[dict[str, Any]]:
    return _filas(conn, """
        SELECT id, rol, texto, adjunto_path AS foto,
               to_char(creado_en AT TIME ZONE 'America/Argentina/Buenos_Aires', 'HH24:MI') AS hora
        FROM mensajes WHERE conversacion_id = %s ORDER BY id""", conversacion_id)


def pasos(conn: connection, conversacion_id: int) -> list[dict[str, Any]]:
    return _filas(conn, """SELECT mensaje_id, nro_paso, tipo, herramienta, entrada, salida, modelo,
                                  tokens_entrada, tokens_salida, duracion_ms
                           FROM agent_steps WHERE conversacion_id = %s
                           ORDER BY mensaje_id, nro_paso""", conversacion_id)


def escalamientos(conn: connection, estado: str) -> list[dict[str, Any]]:
    return _filas(conn, """
        SELECT e.conversacion_id, e.motivo, e.resumen, a.razon_social, c.nro_contrato,
               to_char(e.creado_en AT TIME ZONE 'America/Argentina/Buenos_Aires',
                       'DD/MM HH24:MI') AS creado
        FROM escalamientos e JOIN conversaciones v ON v.id = e.conversacion_id
        JOIN contratos c ON c.id = v.contrato_id JOIN asegurados a ON a.id = c.asegurado_id
        WHERE e.estado = %s ORDER BY e.id LIMIT 100""", estado)


def escalamiento_pendiente(conn: connection, conversacion_id: int) -> dict[str, Any] | None:
    filas = _filas(conn, """SELECT motivo, resumen FROM escalamientos
                            WHERE conversacion_id = %s AND estado = 'pendiente'""", conversacion_id)
    return filas[0] if filas else None


def metricas(conn: connection) -> dict[str, Any]:
    """Los números de /metricas. Cuenta las conversaciones donde el asegurado escribió algo."""
    conversaciones = _filas(conn, """
        SELECT count(*) AS total,
               count(*) FILTER (WHERE NOT EXISTS (
                   SELECT 1 FROM escalamientos e WHERE e.conversacion_id = v.id)) AS automaticas
        FROM conversaciones v
        WHERE EXISTS (SELECT 1 FROM mensajes m WHERE m.conversacion_id = v.id
                      AND m.rol = 'asegurado')""")[0]
    montos = _filas(conn, """
        SELECT (SELECT coalesce(sum(monto), 0) FROM comprobantes
                WHERE estado = 'validado') AS informado,
               (SELECT coalesce(sum(q.importe), 0) FROM cuotas q
                JOIN planes_de_pago p ON p.id = q.plan_id
                WHERE p.estado = 'vigente' AND q.estado = 'pendiente') AS en_planes,
               -- La última promesa de cada contrato, solo si todavía debe algo:
               -- una promesa que después se pagó ya está contada en "informado".
               (SELECT coalesce(sum(monto), 0) FROM (
                    SELECT DISTINCT ON (contrato_id) contrato_id, monto
                    FROM promesas_de_pago ORDER BY contrato_id, id DESC) AS ultima
                WHERE EXISTS (SELECT 1 FROM deudas d WHERE d.contrato_id = ultima.contrato_id
                              AND d.estado = 'pendiente')
                   OR EXISTS (SELECT 1 FROM cuotas q JOIN planes_de_pago p ON p.id = q.plan_id
                              WHERE p.contrato_id = ultima.contrato_id AND p.estado = 'vigente'
                                AND q.estado = 'pendiente')) AS prometido""")[0]
    por_motivo = _filas(conn, """
        SELECT motivo, count(*) AS total, count(*) FILTER (WHERE estado = 'pendiente') AS pendientes
        FROM escalamientos GROUP BY motivo ORDER BY total DESC, motivo""")
    tokens = _filas(conn, """
        SELECT modelo, sum(tokens_entrada) AS entrada, sum(tokens_salida) AS salida,
               sum(coalesce((salida->>'tokens_de_cache')::int, 0)) AS de_cache
        FROM agent_steps WHERE tipo = 'llm' GROUP BY modelo""")
    latencia = _filas(conn, """
        SELECT round(avg(ms) / 1000.0, 1) AS promedio_s,
               round((percentile_cont(0.9) WITHIN GROUP (ORDER BY ms) / 1000.0)::numeric, 1) AS p90_s
        FROM (SELECT sum(duracion_ms) AS ms FROM agent_steps GROUP BY mensaje_id) AS turnos""")[0]

    total = conversaciones["total"]
    costo = sum(costo_usd(t["modelo"], t["entrada"], t["de_cache"], t["salida"]) for t in tokens)
    return {
        "conversaciones": total,
        "automaticas": conversaciones["automaticas"],
        "pct_automaticas": round(100 * conversaciones["automaticas"] / total) if total else None,
        **montos,
        "por_motivo": por_motivo,
        "escalamientos": sum(m["total"] for m in por_motivo),
        "costo_por_conversacion": costo / total if total else None,
        "latencia": latencia,
    }
