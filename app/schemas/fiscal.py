"""Esquemas DTO para resultados fiscales AEAT, lotes FIFO y auditoría de saldos."""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict


class ResumenFiscalAnual(BaseModel):
    """Resumen fiscal AEAT consolidado para un ejercicio o histórico completo."""

    anio: int | None = None
    total_transacciones: int
    total_transmisiones_fifo: int
    valor_transmision_total_eur: Decimal
    coste_adquisicion_total_eur: Decimal
    ganancia_patrimonial_neta_eur: Decimal
    ganancias_brutas_eur: Decimal
    perdidas_brutas_eur: Decimal
    ingresos_earn_eur: Decimal
    ingresos_airdrops_otros_eur: Decimal
    reembolsos_fee_eur: Decimal
    comisiones_totales_eur: Decimal
    huecos_fifo_detectados: int


class LoteFifoOut(BaseModel):
    """Lote vivo restante para trazabilidad fuera de Binance."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    moneda: str
    fecha_adquisicion_utc: datetime
    cantidad_inicial: Decimal
    cantidad_disponible: Decimal
    coste_unitario_eur: Decimal
    coste_total_eur: Decimal
    origen_tipo: str


class CuadreActivoOut(BaseModel):
    """Estado de reconciliación matemática de un activo."""

    model_config = ConfigDict(from_attributes=True)

    moneda: str
    saldo_api: Decimal
    saldo_csv_neto: Decimal
    saldo_libro_maestro: Decimal
    diferencia: Decimal
    estado: str
    actualizado_en_madrid: str
