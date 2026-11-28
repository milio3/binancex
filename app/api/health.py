"""Endpoints obligatorios de liveness y readiness."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import obtener_configuracion
from app.core.database import get_db

router = APIRouter(tags=["Salud"])


@router.get("/health")
def comprobar_salud() -> dict[str, str]:
    """Liveness básico del servicio."""
    cfg = obtener_configuracion()
    return {"status": "ok", "version": cfg.VERSION}


@router.get("/ready")
def comprobar_preparacion(db: Session = Depends(get_db)) -> dict[str, str]:
    """Readiness funcional validando conectividad activa con SQLite WAL."""
    try:
        resultado = db.execute(text("SELECT 1;")).scalar_one()
        if resultado != 1:
            raise RuntimeError("Respuesta inesperada de SQLite")
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Base de datos no disponible: {exc}",
        ) from exc
    return {"status": "ready", "db": "ok"}
