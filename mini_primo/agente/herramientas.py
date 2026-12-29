"""Las 5 herramientas del agente: qué ve el modelo (ESQUEMAS) y qué ejecuta el código.

El modelo nunca manda el contrato ni un monto: salen de la conversación y de la base.
"""
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Any

from psycopg2.extensions import connection

from mini_primo.agente import repositorio as repo
from mini_primo.agente.vision import LecturaComprobante
from mini_primo.config import ConfigAseguradora
from mini_primo.formato import fecha as fmt_fecha
from mini_primo.formato import pesos
from mini_primo.ingesta.normalizar import (
    DatoInvalido, normalizar_cuit, normalizar_fecha, normalizar_monto,
)
from mini_primo.reglas.comprobante import (
    DatosComprobante, ResultadoComprobante, validar_comprobante,
)
from mini_primo.reglas.plan_de_pago import Plan, PlanRechazado, calcular_plan, cuotas_posibles
from mini_primo.reglas.promesa import validar_promesa


@dataclass(frozen=True)
class Contexto:
    """Todo lo que una herramienta necesita y el modelo no controla."""
    conn: connection
    config: ConfigAseguradora
    conversacion_id: int
    mensaje_id: int
    hoy: date
    leer_foto: Callable[[str], LecturaComprobante]


@dataclass(frozen=True)
class Resultado:
    datos: dict[str, Any]
    es_error: bool = False
    escalado: bool = False


def _error(motivo: str, que_hacer: str, **extra: Any) -> Resultado:
    return Resultado({"error": motivo, "que_hacer": que_hacer, **extra}, es_error=True)


def _escalar(ctx: Contexto, motivo: str, resumen: str) -> Resultado:
    repo.escalar(ctx.conn, ctx.conversacion_id, motivo, resumen)
    return Resultado({"escalado": True, "motivo": motivo}, escalado=True)


# ---------- consultar_deuda ----------

def _verificar_identidad(ctx: Contexto, conv: repo.Conversacion, cuit: str | None) -> Resultado | None:
    """None = verificado."""
    if not cuit:
        return _error("identidad_sin_verificar", "Pedile el CUIT del contrato.")
    try:
        cuit = normalizar_cuit(cuit)
    except DatoInvalido:
        return _error("cuit_incompleto_o_mal_escrito", "Pedile que revise el CUIT: son 11 números.")
    # El CUIT tiene que haberlo escrito el asegurado: el modelo no puede suponerlo.
    escrito = any(cuit in re.sub(r"[\s.-]", "", t)
                  for t in repo.textos_del_asegurado(ctx.conn, conv.id))
    if not escrito:
        return _error("cuit_no_informado_por_el_asegurado", "Pedile el CUIT del contrato.")
    if cuit != conv.cuit:
        return _escalar(ctx, "datos_no_coinciden", f"Informó el CUIT {cuit}, que no es el del contrato.")
    repo.marcar_verificada(ctx.conn, conv.id)
    return None


def _describir_plan(plan: Plan) -> dict[str, Any]:
    return {
        "cantidad_cuotas": len(plan.cuotas),
        "con_interes": plan.tasa_mensual > 0,
        "total": pesos(plan.total),
        "cuotas": [{"numero": c.numero, "importe": pesos(c.importe),
                    "vence": fmt_fecha(c.vencimiento)} for c in plan.cuotas],
    }


def _opciones_de_plan(ctx: Contexto, estado: repo.EstadoDeuda) -> list[dict[str, Any]]:
    """Resumen de cada plan que las reglas permiten."""
    opciones = []
    for n in cuotas_posibles(estado.total_suelto, ctx.config.plan):
        plan = calcular_plan(estado.total_suelto, n, ctx.hoy, ctx.config.plan)
        assert isinstance(plan, Plan)
        opciones.append({"cantidad_cuotas": n, "valor_cuota": pesos(plan.cuotas[0].importe),
                         "total": pesos(plan.total)})
    return opciones


def consultar_deuda(ctx: Contexto, conv: repo.Conversacion, cuit: str | None) -> Resultado:
    if not conv.verificada and (problema := _verificar_identidad(ctx, conv, cuit)):
        return problema
    estado = repo.estado_deuda(ctx.conn, conv.contrato_id)
    datos: dict[str, Any] = {
        "razon_social": conv.razon_social,
        "total_pendiente": pesos(estado.total),
        "periodos_pendientes": [{"periodo": f"{d.periodo:%m/%Y}", "importe": pesos(d.importe),
                                 "vencimiento": fmt_fecha(d.vencimiento)} for d in estado.sueltas],
        "transferir_a": {"titular": ctx.config.cobro.titular, "cbu": ctx.config.cobro.cbu},
    }
    if estado.plan_id:
        datos["plan_vigente"] = [{"cuota": c.numero, "importe": pesos(c.importe),
                                  "vence": fmt_fecha(c.vencimiento)} for c in estado.cuotas]
    elif estado.total > ctx.config.plan.deuda_maxima:
        datos["planes_posibles"] = []
        datos["nota"] = ("No ofrezcas cuotas. Si pide un plan, llamá a generar_plan_de_pago "
                         "con la cantidad que pida: el sistema lo deriva.")
    elif estado.total > 0:
        datos["planes_posibles"] = _opciones_de_plan(ctx, estado)
    return Resultado(datos)


# ---------- generar_plan_de_pago ----------

def generar_plan_de_pago(ctx: Contexto, conv: repo.Conversacion, cantidad_cuotas: int,
                         confirmado: bool) -> Resultado:
    estado = repo.estado_deuda(ctx.conn, conv.contrato_id)
    if estado.plan_id:
        return _error("ya_hay_un_plan_vigente",
                      "Contale su plan actual. Si quiere cambiarlo, escalá por fuera_de_reglas.")
    if not estado.sueltas:
        return _error("sin_deuda_pendiente", "Decile que no tiene deuda pendiente.")

    plan = calcular_plan(estado.total_suelto, cantidad_cuotas, ctx.hoy, ctx.config.plan)
    if isinstance(plan, PlanRechazado):
        if plan.motivo == "deuda_supera_tope":
            return _escalar(ctx, "deuda_supera_tope",
                            f"Pide plan en {cantidad_cuotas} cuotas y debe {pesos(estado.total)}.")
        return _error(plan.motivo, "Explicale y ofrecele las opciones posibles. Si ya se las "
                      "ofreciste e insiste, escalá por fuera_de_reglas.",
                      opciones_posibles=_opciones_de_plan(ctx, estado))

    if not confirmado:
        repo.proponer_plan(ctx.conn, conv, ctx.mensaje_id, plan)
        return Resultado({"estado": "propuesto", **_describir_plan(plan),
                          "que_hacer": "Mostrale el detalle y preguntale si lo confirma."})
    if not repo.activar_plan(ctx.conn, conv, ctx.mensaje_id, plan, [d.id for d in estado.sueltas]):
        return _error("plan_sin_proponer", "Antes de confirmar, generá este plan con "
                      "confirmado=false, mostráselo y esperá su respuesta.")
    return Resultado({"estado": "vigente", **_describir_plan(plan)})


# ---------- leer_comprobante ----------

def _o_none(funcion: Callable[[str], Any], texto: str | None) -> Any:
    try:
        return funcion(texto) if texto else None
    except DatoInvalido:
        return None


def _a_datos(lectura: LecturaComprobante) -> DatosComprobante:
    """Del texto que transcribió el modelo a valores validados, con los parsers de la ingesta."""
    if not lectura.es_comprobante:
        return DatosComprobante(None, None, None)
    return DatosComprobante(
        monto=_o_none(normalizar_monto, lectura.monto),
        fecha=_o_none(normalizar_fecha, lectura.fecha),
        nro_operacion=re.sub(r"[^A-Z0-9]", "", (lectura.nro_operacion or "").upper()) or None,
        titular_destino=lectura.titular_destino,
        cbu_destino=lectura.cbu_destino,
    )


def leer_comprobante(ctx: Contexto, conv: repo.Conversacion) -> Resultado:
    foto = repo.foto_sin_leer(ctx.conn, conv.id)
    if foto is None:
        return _error("no_hay_foto_nueva", "Pedile que mande la foto del comprobante.")
    mensaje_id, archivo = foto

    lectura = ctx.leer_foto(archivo)
    datos = _a_datos(lectura)
    estado = repo.estado_deuda(ctx.conn, conv.contrato_id)
    resultado = validar_comprobante(
        datos, estado.total, estado.cuotas,
        repo.operacion_usada(ctx.conn, ctx.config.id, datos.nro_operacion),
        ctx.hoy, ctx.config.comprobante, ctx.config.cobro,
    )

    def guardar(r: ResultadoComprobante) -> bool:
        return repo.guardar_comprobante(ctx.conn, ctx.config.id, conv.contrato_id, mensaje_id,
                                        lectura.model_dump(), datos, r)

    if not guardar(resultado):
        # replace copia un dataclass cambiando algunos campos
        resultado = replace(resultado, estado="rechazado", motivos=("operacion_repetida",),
                            cuota_id=None)
        guardar(resultado)

    if resultado.estado == "ilegible":
        if repo.fotos_ilegibles(ctx.conn, conv.id) >= ctx.config.comprobante.max_fotos_ilegibles:
            return _escalar(ctx, "comprobante_ilegible", "Mandó más de una foto que no se pudo leer.")
        return Resultado({"estado": "ilegible", "no_se_pudo_leer": list(resultado.motivos),
                          "que_hacer": "Pedile otra foto, más nítida y completa."})
    if resultado.estado == "rechazado":
        return _escalar(ctx, "comprobante_invalido",
                        f"Comprobante por {pesos(datos.monto)} del {fmt_fecha(datos.fecha)}, operación "
                        f"{datos.nro_operacion}. Problemas: {', '.join(resultado.motivos)}. "
                        f"Saldo pendiente: {pesos(estado.total)}.")

    repo.imputar_pago(ctx.conn, conv.contrato_id, estado.plan_id, resultado.cuota_id)
    restante = repo.estado_deuda(ctx.conn, conv.contrato_id)
    return Resultado({
        "estado": "validado", "monto": pesos(datos.monto), "nro_operacion": datos.nro_operacion,
        "imputado_a": "una cuota del plan" if resultado.cuota_id else "el total pendiente",
        "saldo_restante": pesos(restante.total),
        "que_hacer": "Agradecele. Aclará que el pago quedó informado y falta la acreditación.",
    })


# ---------- registrar_promesa_de_pago ----------

def registrar_promesa_de_pago(ctx: Contexto, conv: repo.Conversacion, fecha: str) -> Resultado:
    try:
        dia = date.fromisoformat(fecha)
    except ValueError:
        return _error("fecha_invalida", "Usá el formato AAAA-MM-DD.")
    estado = repo.estado_deuda(ctx.conn, conv.contrato_id)
    if estado.total == 0:
        return _error("sin_deuda_pendiente", "Decile que no tiene deuda pendiente.")
    if motivo := validar_promesa(dia, ctx.hoy, ctx.config.promesa):
        limite = ctx.hoy + timedelta(days=ctx.config.promesa.dias_max)
        return _error(motivo, "Ofrecele una fecha dentro del plazo. Si ya se la ofreciste e "
                      "insiste, escalá por fuera_de_reglas.", fecha_limite=fmt_fecha(limite))
    monto = estado.cuotas[0].importe if estado.cuotas else estado.total
    repo.guardar_promesa(ctx.conn, conv, dia, monto)
    return Resultado({"registrada": True, "fecha": fmt_fecha(dia), "monto": pesos(monto)})


# ---------- escalar_a_humano ----------

def escalar_a_humano(ctx: Contexto, conv: repo.Conversacion, motivo: str, resumen: str) -> Resultado:
    return _escalar(ctx, motivo, resumen)


# ---------- Lo que ve el modelo ----------

def _esquema(nombre: str, descripcion: str, **propiedades: Any) -> dict[str, Any]:
    return {
        "name": nombre, "description": descripcion,
        "strict": True,  # la API garantiza que los argumentos cumplen el esquema
        "input_schema": {"type": "object", "properties": propiedades,
                         "required": list(propiedades), "additionalProperties": False},
    }


ESQUEMAS = [
    _esquema(
        "consultar_deuda",
        "Devuelve la deuda actual, el plan vigente, las cuotas posibles y la cuenta para "
        "transferir. La primera vez valida la identidad con el CUIT. Usala antes de mencionar "
        "cualquier monto: los de mensajes anteriores pueden estar desactualizados.",
        cuit={"anyOf": [{"type": "string"}, {"type": "null"}],
              "description": "El CUIT tal como lo escribió el asegurado. null si ya está verificado."},
    ),
    _esquema(
        "generar_plan_de_pago",
        "Calcula un plan en cuotas. Con confirmado=false lo propone; con confirmado=true activa "
        "uno que ya le mostraste en un mensaje anterior y el asegurado aceptó explícitamente.",
        cantidad_cuotas={"type": "integer", "description": "Las que pidió el asegurado."},
        confirmado={"type": "boolean"},
    ),
    _esquema(
        "leer_comprobante",
        "Lee y valida la foto de comprobante que mandó el asegurado, y registra el pago si es "
        "válida. Usala siempre que haya una foto nueva.",
    ),
    _esquema(
        "registrar_promesa_de_pago",
        "Registra que el asegurado se compromete a pagar en una fecha. El monto lo pone el sistema.",
        fecha={"type": "string", "description": "AAAA-MM-DD"},
    ),
    _esquema(
        "escalar_a_humano",
        "Pasa la conversación a una persona del equipo y termina tu participación.",
        motivo={"type": "string", "enum": ["enojo", "accion_legal", "fuera_de_reglas",
                                           "siniestro_o_cobertura", "datos_no_coinciden"]},
        resumen={"type": "string", "description": "Qué pasó y qué necesita, en 1 o 2 frases, "
                                                  "para quien toma el caso."},
    ),
]

_FUNCIONES: dict[str, Callable[..., Resultado]] = {
    f.__name__: f for f in (consultar_deuda, generar_plan_de_pago, leer_comprobante,
                            registrar_promesa_de_pago, escalar_a_humano)
}
_SIN_VERIFICAR = {"consultar_deuda", "escalar_a_humano"}


def ejecutar(ctx: Contexto, nombre: str, argumentos: dict[str, Any]) -> Resultado:
    funcion = _FUNCIONES.get(nombre)
    if funcion is None:
        return _error("herramienta_inexistente", "Usá solo las herramientas disponibles.")
    conv = repo.leer_conversacion(ctx.conn, ctx.conversacion_id)
    assert conv is not None
    if not conv.verificada and nombre not in _SIN_VERIFICAR:
        return _error("identidad_sin_verificar", "Pedile el CUIT y validalo con consultar_deuda.")
    return funcion(ctx, conv, **argumentos)
