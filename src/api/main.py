"""Aplicación FastAPI principal."""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import inspect, text

from src.api.admin_routes import admin_router
from src.api.deps import verify_admin_access, verify_optional_api_key
from src.api.routes import router
from src.database import init_db, get_engine
from src.version import VERSION


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Inicializa la DB y ejecuta migraciones al arrancar."""
    engine = get_engine()
    init_db(engine)
    # Migraciones: añadir columnas si no existen
    try:
        with engine.connect() as conn:
            conn.execute(text("ALTER TABLE fide.players ADD COLUMN IF NOT EXISTS foa_title VARCHAR(50)"))
            conn.execute(text("ALTER TABLE fide.players ADD COLUMN IF NOT EXISTS foa_rating INTEGER"))
            conn.execute(text("ALTER TABLE fide.players ADD COLUMN IF NOT EXISTS flag_std VARCHAR(5)"))
            conn.execute(text("ALTER TABLE fide.players ADD COLUMN IF NOT EXISTS flag_rpd VARCHAR(5)"))
            conn.execute(text("ALTER TABLE fide.players ADD COLUMN IF NOT EXISTS flag_blz VARCHAR(5)"))
            conn.execute(
                text(
                    "ALTER TABLE fide.players ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()"
                )
            )
            conn.commit()
    except Exception:
        pass
    yield


app = FastAPI(
    title="FIDE Scraper API",
    description="API para consultar datos de jugadores de la Federación Internacional de Ajedrez",
    version=VERSION,
    lifespan=lifespan,
)

app.include_router(router, dependencies=[Depends(verify_optional_api_key)])
app.include_router(admin_router, dependencies=[Depends(verify_admin_access)])


@app.get("/health")
def health():
    """Health check legado, equivalente a liveness."""
    return {"status": "ok"}


@app.get("/health/live")
def health_live():
    """Confirma que el proceso HTTP está respondiendo."""
    return {"status": "ok"}


@app.get("/health/ready", responses={503: {"description": "Servicio no disponible"}})
def health_ready():
    """Comprueba conexión y estructura mínima requerida para servir la API."""
    engine = None
    try:
        engine = get_engine()
        with engine.connect() as conn:
            conn.execute(text("SELECT 1")).scalar_one()
            inspector = inspect(conn)
            schema_ready = inspector.has_schema("fide")
            tables_ready = all(
                inspector.has_table(table_name, schema="fide")
                for table_name in ("players", "player_rating_history")
            )
        if not schema_ready or not tables_ready:
            return JSONResponse(status_code=503, content={"status": "not_ready"})
    except Exception:
        return JSONResponse(status_code=503, content={"status": "not_ready"})
    finally:
        if engine is not None:
            engine.dispose()

    return {"status": "ok"}


_STATIC_DIR = Path(__file__).resolve().parent / "static"


@app.middleware("http")
async def admin_security_headers(request, call_next):
    response = await call_next(request)
    if request.url.path == "/admin-ui" or request.url.path.startswith(("/admin-ui/", "/admin/")):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
    if request.url.path == "/admin-ui" or request.url.path.startswith("/admin-ui/"):
        response.headers["Content-Security-Policy"] = "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/admin-ui", include_in_schema=False)
def admin_ui():
    return FileResponse(_STATIC_DIR / "index.html", media_type="text/html")


app.mount("/admin-ui/assets", StaticFiles(directory=_STATIC_DIR), name="admin-ui-assets")
