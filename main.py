import re
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

BASE_DIR = Path(__file__).resolve().parent
CARPETA_PRODUCTOS = BASE_DIR / "static" / "imagenes" / "productos"

app = FastAPI(title="Tienda de Vestidos de Baño")
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")

EXTENSIONES = {".jpg", ".jpeg", ".png", ".webp"}


def orden_natural(texto: str):
    """Ordena 2.jpeg antes que 10.jpeg."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", texto)]


def cargar_imagenes():
    if not CARPETA_PRODUCTOS.exists():
        return []
    archivos = sorted(
        (a.name for a in CARPETA_PRODUCTOS.iterdir() if a.suffix.lower() in EXTENSIONES),
        key=orden_natural,
    )
    return archivos


@app.get("/")
def inicio(request: Request):
    return templates.TemplateResponse(
        request, "index.html", {"imagenes": cargar_imagenes()}
    )