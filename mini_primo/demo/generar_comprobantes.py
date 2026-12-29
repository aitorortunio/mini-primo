"""Dibuja comprobantes ficticios para probar la demo con un contrato.

Uso: python -m mini_primo.demo.generar_comprobantes 500003 [--monto 59000]
Deja las imágenes en data/comprobantes/<contrato>/. Para probar "operación repetida",
mandá dos veces el mismo archivo.
"""
import argparse
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from mini_primo.agente.repositorio import estado_deuda
from mini_primo.config import CuentaCobro, cargar_config
from mini_primo.db import transaccion
from mini_primo.formato import fecha, pesos
from mini_primo.web.app import hoy_en_argentina


# La fuente que trae Pillow no tiene tildes: los textos de la imagen van sin ellas.
def dibujar(monto: Decimal, dia: date, nro: str, titular: str | None, cbu: str | None) -> Image.Image:
    img = Image.new("RGB", (720, 1000), "#f3f4f8")
    d = ImageDraw.Draw(img)
    chica, media, grande = (ImageFont.load_default(size=s) for s in (22, 28, 52))
    d.rectangle((0, 0, 720, 120), fill="#34406b")
    d.text((40, 42), "Banco Ficticio (DEMO)", font=media, fill="white")
    d.text((40, 160), "Transferencia realizada", font=media, fill="#222")
    d.text((40, 210), pesos(monto), font=grande, fill="#111")
    y = 330
    for etiqueta, valor in [("Fecha", fecha(dia)), ("Nro. de operacion", nro),
                            ("Titular destino", titular), ("CBU destino", cbu), ("Concepto", "Varios")]:
        if valor:
            d.text((40, y), etiqueta, font=chica, fill="#667")
            d.text((40, y + 28), valor, font=media, fill="#111")
            y += 100
    d.text((40, 940), "Imagen ficticia de prueba. Sin valor.", font=chica, fill="#889")
    return img


def generar(contrato: str, total: Decimal, cobro: CuentaCobro, hoy: date) -> dict[str, Image.Image]:
    ayer, destino = hoy - timedelta(days=1), (cobro.titular, cobro.cbu)

    def nro(i: int) -> str:
        return f"DEMO{contrato}{int(total)}{i:02d}"

    valido = dibujar(total, ayer, nro(1), *destino)
    return {
        "valido": valido,
        "otro_monto": dibujar(total + 5000, ayer, nro(2), *destino),
        "borroso": valido.filter(ImageFilter.GaussianBlur(14)),
        "otro_destinatario": dibujar(total, ayer, nro(3), "Persona Inventada", "9990002700000000067890"),
        "sin_destinatario": dibujar(total, ayer, nro(4), None, None),
        "viejo": dibujar(total, hoy - timedelta(days=45), nro(5), *destino),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("contrato", help="número de contrato, como figura en la lista")
    parser.add_argument("--monto", type=Decimal, help="por defecto, todo lo pendiente")
    args = parser.parse_args()
    config = cargar_config("demo_art")
    with transaccion() as conn, conn.cursor() as cur:
        cur.execute("SELECT id FROM contratos WHERE aseguradora_id = %s AND nro_contrato = %s",
                    (config.id, args.contrato))
        fila = cur.fetchone()
        if not fila:
            raise SystemExit(f"No existe el contrato {args.contrato}")
        total = args.monto or estado_deuda(conn, fila[0]).total
    if total <= 0:
        raise SystemExit("El contrato no tiene deuda pendiente. Usá --monto.")
    carpeta = Path("data/comprobantes") / args.contrato
    carpeta.mkdir(parents=True, exist_ok=True)
    for nombre, imagen in generar(args.contrato, total, config.cobro, hoy_en_argentina()).items():
        imagen.save(carpeta / f"{nombre}.png")
        print(carpeta / f"{nombre}.png")
