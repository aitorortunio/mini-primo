"""Texto sucio → valores limpios. Funciones puras; si no pueden, lanzan DatoInvalido."""
import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal


class DatoInvalido(Exception):
    def __init__(self, motivo: str, detalle: str):
        super().__init__(f"{motivo}: {detalle}")
        self.motivo = motivo
        self.detalle = detalle


def digito_verificador(diez_digitos: str) -> int | None:
    """Módulo 11 del CUIT. None = esa combinación no puede existir."""
    pesos = (5, 4, 3, 2, 7, 6, 5, 4, 3, 2)
    resto = 11 - sum(int(d) * p for d, p in zip(diez_digitos, pesos)) % 11
    return {11: 0, 10: None}.get(resto, resto)


def normalizar_cuit(texto: str) -> str:
    cuit = re.sub(r"[\s.-]", "", texto)
    if not re.fullmatch(r"[0-9]{11}", cuit):
        raise DatoInvalido("cuit_invalido", f"{texto!r} no tiene 11 dígitos")
    if digito_verificador(cuit[:10]) != int(cuit[10]):
        raise DatoInvalido("cuit_invalido", f"{texto!r}: no cierra el dígito verificador")
    return cuit


# Formatos aceptados. Lo que no encaja en ninguno se rechaza: no adivinamos plata.
_MONTO_AR = re.compile(r"[0-9]{1,3}(\.[0-9]{3})+(,[0-9]{1,2})?|[0-9]+(,[0-9]{1,2})?")
_MONTO_US = re.compile(r"[0-9]{1,3}(,[0-9]{3})+\.[0-9]{1,2}|[0-9]+\.[0-9]{1,2}")


def normalizar_monto(texto: str) -> Decimal:
    """'1.234' se lee como mil (formato argentino). '1,234' es ambiguo y se rechaza."""
    limpio = re.sub(r"^(\$|ARS)", "", re.sub(r"\s", "", texto.upper()))
    if _MONTO_AR.fullmatch(limpio):
        monto = Decimal(limpio.replace(".", "").replace(",", "."))
    elif _MONTO_US.fullmatch(limpio):
        monto = Decimal(limpio.replace(",", ""))
    else:
        raise DatoInvalido("monto_invalido", f"{texto!r} no es un monto reconocible")
    if not 0 < monto < Decimal(10) ** 12:  # el límite es el de NUMERIC(14,2)
        raise DatoInvalido("monto_invalido", f"{texto!r} está fuera de rango")
    return monto


def normalizar_fecha(texto: str) -> date:
    """Siempre día/mes, nunca mes/día."""
    limpio = re.sub(r"[-.]", "/", texto.strip())
    for formato in ("%d/%m/%Y", "%Y/%m/%d", "%d/%m/%y"):
        try:
            return datetime.strptime(limpio, formato).date()
        except ValueError:
            continue
    raise DatoInvalido("fecha_invalida", f"{texto!r} no es una fecha válida")


_MESES = {m: i for i, m in enumerate(
    "ene feb mar abr may jun jul ago sep oct nov dic".split(), start=1)}


def normalizar_periodo(texto: str) -> date:
    """Primer día del mes. Acepta 2026-10, 10/2026, 202610 y oct-26."""
    limpio = texto.strip().lower()
    if m := re.fullmatch(r"(20[0-9]{2})-?([0-9]{2})", limpio):  # := asigna y evalúa a la vez
        anio, mes = int(m[1]), int(m[2])
    elif m := re.fullmatch(r"([0-9]{1,2})/(20[0-9]{2})", limpio):
        anio, mes = int(m[2]), int(m[1])
    elif m := re.fullmatch(r"([a-z]{3})-([0-9]{2})", limpio):
        anio, mes = 2000 + int(m[2]), _MESES.get(m[1], 0)
    else:
        anio, mes = 0, 0
    if not 1 <= mes <= 12:
        raise DatoInvalido("periodo_invalido", f"{texto!r} no es un período válido")
    return date(anio, mes, 1)


def normalizar_capitas(texto: str) -> int:
    if not re.fullmatch(r"[0-9]{1,6}", texto.strip()):
        raise DatoInvalido("capitas_invalidas", f"{texto!r} no es un número entero")
    return int(texto)


def normalizar_contrato(texto: str) -> str:
    nro = texto.strip()
    if not re.fullmatch(r"[0-9]+", nro):
        raise DatoInvalido("contrato_invalido", f"{texto!r} no es un número de contrato")
    return nro


def normalizar_razon_social(texto: str) -> str:
    nombre = " ".join(texto.split())
    if not nombre:
        raise DatoInvalido("razon_social_vacia", "la razón social está vacía")
    return nombre


def normalizar_telefono(texto: str) -> str | None:
    """Formato WhatsApp argentino: 549 + 10 dígitos. None si no se puede."""
    digitos = re.sub(r"[^0-9]", "", texto)
    if len(digitos) > 10:
        digitos = re.sub(r"^(549|54|0)", "", digitos)
    return f"549{digitos}" if len(digitos) == 10 else None


def normalizar_email(texto: str) -> str | None:
    email = texto.strip().lower()
    return email if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) else None


def clave_nombre(nombre: str) -> str:
    """Para comparar: 'Panadería Sur S.R.L.' y 'PANADERIA SUR SRL' son lo mismo."""
    sin_tildes = unicodedata.normalize("NFKD", nombre).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", sin_tildes.lower())
