"""Esquemas DTO para transacciones del Libro Maestro y consultas paginadas."""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict


class TransaccionOut(BaseModel):
    """Representación pública de una transacción unificada."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    fecha_utc: datetime
    fecha_madrid: str
    anio_fiscal: int
    tipo_evento: str
    categoria_origen: str
    moneda_entrada: str | None = None
    cantidad_entrada: Decimal | None = None
    moneda_salida: str | None = None
    cantidad_salida: Decimal | None = None
    moneda_comision: str | None = None
    cantidad_comision: Decimal | None = None
    valor_eur_operacion: Decimal | None = None
    valor_eur_comision: Decimal | None = None
    fuente_cotizacion_eur: str | None = None
    origen_dato: str
    order_id: str | None = None
    trade_id: str | None = None
    tx_id_blockchain: str | None = None
    red_blockchain: str | None = None
    es_traspaso_propio: bool
    notas: str | None = None


class PaginaTransacciones(BaseModel):
    """Resultado paginado de transacciones unificadas."""

    total: int
    pagina: int
    tamano_pagina: int
    total_paginas: int
    items: list[TransaccionOut]
