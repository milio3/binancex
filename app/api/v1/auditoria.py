"""Endpoints de auditoría de saldos, lotes vivos FIFO y verificación SHA-256."""

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db, verificar_integridad_sqlite
from app.models.fiscal import LoteFifo, ResumenCuadreActivo
from app.schemas.fiscal import CuadreActivoOut, LoteFifoOut
from app.services.boveda_documental import verificar_integridad_boveda

router = APIRouter(prefix="/api/v1/auditoria", tags=["Auditoría"])


@router.get("/cuadre")
def obtener_cuadre_y_lotes_vivos(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Retorna la comparativa matemática de saldos y los lotes FIFO vivos post-Binance."""
    cuadres = db.scalars(
        select(ResumenCuadreActivo).order_by(ResumenCuadreActivo.moneda.asc())
    ).all()
    lotes = db.scalars(
        select(LoteFifo)
        .where(LoteFifo.cantidad_disponible > 0)
        .order_by(LoteFifo.moneda.asc(), LoteFifo.fecha_adquisicion_utc.asc())
    ).all()
    return {
        "cuadres": [CuadreActivoOut.model_validate(c) for c in cuadres],
        "lotes_vivos": [LoteFifoOut.model_validate(l) for l in lotes],
    }


@router.get("/boveda")
def verificar_boveda_y_bd(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Ejecuta verificación criptográfica SHA-256 de archivos crudos y PRAGMA integrity_check."""
    return {
        "sqlite": verificar_integridad_sqlite(db),
        "boveda": verificar_integridad_boveda(db),
    }
