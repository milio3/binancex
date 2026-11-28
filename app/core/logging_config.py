"""Configuración de logging estructurado en hora de España y filtrado de ruido HTTP."""

from __future__ import annotations

import copy
from datetime import datetime
import logging
import re
from typing import Any

import uvicorn.config

from app.core.config import ZONA_HORARIA_MADRID

RUTAS_POLLING_SILENCIOSAS = {"/api/v1/proceso/estado", "/api/v1/ingesta/estado"}
PREFIJOS_ESTATICOS_SILENCIOSOS = ("/static/", "/favicon.ico")
_RE_ACCESS_LOG = re.compile(r'"(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+([^"\s]+)\s+HTTP/[^"]+"\s+(\d{3})')


class FormateadorMadrid(logging.Formatter):
    """Formatea la marca temporal de los logs en la zona horaria oficial de España."""

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        dt = datetime.fromtimestamp(record.created, tz=ZONA_HORARIA_MADRID)
        return dt.strftime(datefmt or "%H:%M:%S")


class FiltroAccesoRelevante(logging.Filter):
    """Silencia polling HTMX 200 OK repetitivo y estáticos conservando acciones, errores y /health inicial."""

    def __init__(self, name: str = "") -> None:
        super().__init__(name)
        self._health_registrado: bool = False

    def _extraer_peticion(self, record: logging.LogRecord) -> tuple[str, str, int] | None:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 5:
            try:
                metodo = str(args[1]).upper()
                ruta = str(args[2]).split("?", 1)[0]
                codigo = int(args[4])
                return metodo, ruta, codigo
            except (TypeError, ValueError):
                pass

        coincidencia = _RE_ACCESS_LOG.search(record.getMessage())
        if coincidencia:
            metodo = coincidencia.group(1).upper()
            ruta = coincidencia.group(2).split("?", 1)[0]
            codigo = int(coincidencia.group(3))
            return metodo, ruta, codigo
        return None

    def filter(self, record: logging.LogRecord) -> bool:
        peticion = self._extraer_peticion(record)
        if peticion is None:
            return True

        metodo, ruta, codigo = peticion
        if codigo >= 400:
            return True
        if metodo in {"POST", "PUT", "PATCH", "DELETE"}:
            return True
        if ruta == "/health":
            if not self._health_registrado:
                self._health_registrado = True
                return True
            return False
        if ruta in RUTAS_POLLING_SILENCIOSAS:
            return False
        if ruta.startswith(PREFIJOS_ESTATICOS_SILENCIOSOS):
            return False
        return True


def construir_log_config_uvicorn() -> dict[str, Any]:
    """Construye la configuración de logging para Uvicorn con filtro de acceso y logger BinanceX."""
    log_config: dict[str, Any] = copy.deepcopy(uvicorn.config.LOGGING_CONFIG)

    formatters = log_config.setdefault("formatters", {})
    formatters["binancex"] = {
        "()": "app.core.logging_config.FormateadorMadrid",
        "format": "%(asctime)s [%(levelname)s] %(message)s",
        "datefmt": "%H:%M:%S",
    }

    filters = log_config.setdefault("filters", {})
    filters["filtro_acceso_relevante"] = {
        "()": "app.core.logging_config.FiltroAccesoRelevante",
    }

    handlers = log_config.setdefault("handlers", {})
    access_handler = handlers.setdefault("access", {})
    access_filters = access_handler.setdefault("filters", [])
    if "filtro_acceso_relevante" not in access_filters:
        access_filters.append("filtro_acceso_relevante")

    handlers["binancex"] = {
        "class": "logging.StreamHandler",
        "formatter": "binancex",
        "stream": "ext://sys.stdout",
    }

    loggers = log_config.setdefault("loggers", {})
    loggers["binancex"] = {
        "handlers": ["binancex"],
        "level": "INFO",
        "propagate": False,
    }
    return log_config


def obtener_logger(nombre: str = "binancex") -> logging.Logger:
    """Devuelve el logger de actividad operativa de BinanceX."""
    return logging.getLogger(nombre)
