"""Punto de entrada principal FastAPI de BinanceX."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.api.health import router as health_router
from app.api.v1.auditoria import router as auditoria_router
from app.api.v1.datos_personales import router as datos_personales_router
from app.api.v1.flujos import router as flujos_router
from app.api.v1.informes import router as informes_router
from app.api.v1.ingesta import router as ingesta_router
from app.api.v1.transacciones import router as transacciones_router
from app.core.config import obtener_configuracion
from app.core.database import inicializar_bd
from app.web.routes import router as web_router


@asynccontextmanager
async def ciclo_vida(_app: FastAPI) -> AsyncIterator[None]:
    """Inicializa directorios y tablas SQLite WAL al arrancar la aplicación."""
    cfg = obtener_configuracion()
    cfg.asegurar_directorios()
    inicializar_bd()
    yield


def crear_aplicacion() -> FastAPI:
    """Factoría principal de la instancia FastAPI."""
    cfg = obtener_configuracion()
    aplicacion = FastAPI(
        title=cfg.NOMBRE_APP,
        version=cfg.VERSION,
        lifespan=ciclo_vida,
    )
    aplicacion.mount("/static", StaticFiles(directory="app/web/static"), name="static")
    aplicacion.include_router(health_router)
    aplicacion.include_router(ingesta_router)
    aplicacion.include_router(transacciones_router)
    aplicacion.include_router(flujos_router)
    aplicacion.include_router(informes_router)
    aplicacion.include_router(auditoria_router)
    aplicacion.include_router(datos_personales_router)
    aplicacion.include_router(web_router)
    return aplicacion


app = crear_aplicacion()
