import hmac
import io
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path

import psycopg2
from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from PIL import Image, ImageOps
from starlette.middleware.sessions import SessionMiddleware

BASE_DIR = Path(__file__).resolve().parent
CARPETA_PRODUCTOS = BASE_DIR / "static" / "imagenes" / "productos"
EXTENSIONES = {".jpg", ".jpeg", ".png", ".webp"}

# ---------- Configuración (variables de entorno en Vercel) ----------
DATABASE_URL = os.environ.get("DATABASE_URL", "")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
SECRET_KEY = os.environ.get("SECRET_KEY", "")
EN_VERCEL = bool(os.environ.get("VERCEL"))
ADMIN_ACTIVO = bool(DATABASE_URL and ADMIN_PASSWORD and SECRET_KEY)

MAX_BYTES = 4 * 1024 * 1024  # Vercel acepta peticiones de hasta ~4.5 MB

app = FastAPI(
    title="Tienda de Vestidos de Baño",
    docs_url=None, redoc_url=None, openapi_url=None,  # oculta /docs
)
app.add_middleware(
    SessionMiddleware,
    secret_key=SECRET_KEY or "sin-configurar",
    max_age=60 * 60 * 24 * 7,  # la sesión dura 7 días
    same_site="lax",
    https_only=EN_VERCEL,
)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")


# ---------- Base de datos (Neon) ----------
_tabla_lista = False


@contextmanager
def conexion():
    global _tabla_lista
    con = psycopg2.connect(DATABASE_URL, connect_timeout=10)
    try:
        if not _tabla_lista:
            with con.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS prendas (
                        id SERIAL PRIMARY KEY,
                        imagen BYTEA NOT NULL,
                        creado TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                    """
                )
            con.commit()
            _tabla_lista = True
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def ids_fotos():
    """IDs de las fotos subidas desde el panel (las más nuevas primero)."""
    if not DATABASE_URL:
        return []
    try:
        with conexion() as con, con.cursor() as cur:
            cur.execute("SELECT id FROM prendas ORDER BY id DESC")
            return [fila[0] for fila in cur.fetchall()]
    except Exception as error:
        print("Error de base de datos:", error)
        return []  # la página pública sigue funcionando


# ---------- Fotos de la carpeta static (las que ya tenías) ----------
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


# ---------- Utilidades ----------
def procesar_foto(datos: bytes) -> bytes:
    """Endereza, reduce a máx. 1400 px y convierte a JPEG liviano."""
    img = Image.open(io.BytesIO(datos))
    img = ImageOps.exif_transpose(img).convert("RGB")
    img.thumbnail((1400, 1400))
    salida = io.BytesIO()
    img.save(salida, "JPEG", quality=85, optimize=True)
    return salida.getvalue()


def es_admin(request: Request) -> bool:
    return ADMIN_ACTIVO and request.session.get("admin") is True


def variables_faltantes():
    return [
        nombre
        for nombre, valor in (
            ("DATABASE_URL", DATABASE_URL),
            ("ADMIN_PASSWORD", ADMIN_PASSWORD),
            ("SECRET_KEY", SECRET_KEY),
        )
        if not valor
    ]


# ---------- Páginas públicas ----------
@app.get("/")
def inicio(request: Request):
    return templates.TemplateResponse(
        request,
        "index.html",
        {"imagenes": cargar_imagenes(), "fotos_db": ids_fotos()},
    )


@app.get("/foto/{foto_id}")
def foto(foto_id: int):
    if not DATABASE_URL:
        return Response(status_code=404)
    with conexion() as con, con.cursor() as cur:
        cur.execute("SELECT imagen FROM prendas WHERE id = %s", (foto_id,))
        fila = cur.fetchone()
    if not fila:
        return Response(status_code=404)
    return Response(
        bytes(fila[0]),
        media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


# ---------- Panel privado ----------
@app.get("/admin")
def admin(request: Request, error: str = ""):
    logueado = es_admin(request)
    return templates.TemplateResponse(
        request,
        "admin.html",
        {
            "activo": ADMIN_ACTIVO,
            "faltan": variables_faltantes(),
            "logueado": logueado,
            "error": error,
            "fotos": ids_fotos() if logueado else [],
        },
    )


@app.post("/admin/login")
def login(request: Request, password: str = Form("")):
    if ADMIN_ACTIVO and hmac.compare_digest(
        password.encode("utf-8"), ADMIN_PASSWORD.encode("utf-8")
    ):
        request.session["admin"] = True
        return RedirectResponse("/admin", status_code=303)
    time.sleep(1)  # frena a quien intente adivinar la contraseña
    return RedirectResponse("/admin?error=1", status_code=303)


@app.post("/admin/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/admin", status_code=303)


@app.post("/admin/subir")
async def subir(request: Request, archivo: UploadFile = File(...)):
    if not es_admin(request):
        return JSONResponse({"ok": False, "error": "No autorizado"}, status_code=401)

    datos = await archivo.read()
    if len(datos) > MAX_BYTES:
        return JSONResponse({"ok": False, "error": "Foto muy pesada"}, status_code=413)

    try:
        jpeg = procesar_foto(datos)
    except Exception:
        return JSONResponse({"ok": False, "error": "Imagen no válida"}, status_code=400)

    try:
        with conexion() as con, con.cursor() as cur:
            cur.execute(
                "INSERT INTO prendas (imagen) VALUES (%s) RETURNING id",
                (psycopg2.Binary(jpeg),),
            )
            nuevo_id = cur.fetchone()[0]
    except Exception as error:
        print("Error al guardar la foto:", error)
        return JSONResponse(
            {
                "ok": False,
                "error": "No se pudo guardar en la base de datos ("
                + type(error).__name__
                + ")",
            },
            status_code=500,
        )
    return {"ok": True, "id": nuevo_id}


@app.post("/admin/borrar/{foto_id}")
def borrar(request: Request, foto_id: int):
    if not es_admin(request):
        return RedirectResponse("/admin", status_code=303)
    with conexion() as con, con.cursor() as cur:
        cur.execute("DELETE FROM prendas WHERE id = %s", (foto_id,))
    return RedirectResponse("/admin", status_code=303)