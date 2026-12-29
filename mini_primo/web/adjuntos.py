"""Guarda las fotos que suben, re-codificadas."""
import io
import uuid
from pathlib import Path

from PIL import Image, ImageOps

LADO_MAXIMO = 1568  # más grande no mejora la lectura y cuesta más tokens


class ImagenInvalida(Exception):
    pass


def guardar_foto(contenido: bytes, carpeta: Path) -> str:
    """Abre la imagen y la vuelve a guardar: descarta lo que no es imagen y los metadatos (GPS)."""
    try:
        with Image.open(io.BytesIO(contenido), formats=["JPEG", "PNG", "WEBP"]) as original:
            foto = ImageOps.exif_transpose(original).convert("RGB")  # endereza fotos de celular
            foto.thumbnail((LADO_MAXIMO, LADO_MAXIMO))  # achica en el lugar, mantiene proporción
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as e:
        raise ImagenInvalida("Mandá una imagen JPG, PNG o WEBP.") from e
    nombre = f"{uuid.uuid4().hex}.png"
    carpeta.mkdir(parents=True, exist_ok=True)
    foto.save(carpeta / nombre)
    return nombre
