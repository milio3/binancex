"""Registro centralizado de modelos ORM para inicialización automática de tablas."""

from app.models.boveda import ArchivoBoveda, EstadoSincronizacion
from app.models.fiscal import (
    CotizacionHistoricaEur,
    InstantaneaSaldo,
    LoteFifo,
    ResumenCuadreActivo,
    TransmisionFifo,
)
from app.models.transacciones import ApunteCsvMayor, EventoApiCrudo, TransaccionUnificada

__all__ = [
    "ArchivoBoveda",
    "EstadoSincronizacion",
    "EventoApiCrudo",
    "ApunteCsvMayor",
    "TransaccionUnificada",
    "CotizacionHistoricaEur",
    "LoteFifo",
    "TransmisionFifo",
    "InstantaneaSaldo",
    "ResumenCuadreActivo",
]
