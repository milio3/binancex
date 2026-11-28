"""Punto de entrada principal FastAPI de BinanceX."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.health import router as health_router
from app.core.config import obtener_configuracion
from app.core.database import inicializar_bd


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
    aplicacion.include_router(health_router)
    return aplicacion


app = crear_aplicacion()
