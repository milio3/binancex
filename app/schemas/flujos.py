"""Esquemas Pydantic para la pestaña y API de Entradas y Salidas de la cuenta."""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel


class FlujoCuentaOut(BaseModel):
    """Representación estructurada de una entrada o salida de la cuenta de Binance."""

    id: int
    fecha_utc: datetime
    fecha_madrid: str
    anio_fiscal: int
    sentido: str  # ENTRADA | SALIDA
    canal: str  # FIAT | CRIPTO_ONCHAIN | CRIPTO_OFFCHAIN | AIRDROP | EARN_REBATE
    canal_legible: str
    tipo_evento: str
    categoria_origen: str

    moneda: str
    cantidad: Decimal
    cantidad_texto: str
    contrapartida_texto: str | None = None

    moneda_comision: str | None = None
    cantidad_comision: Decimal | None = None
    cantidad_comision_texto: str | None = None
    valor_eur_comision: Decimal | None = None
    valor_eur_operacion: Decimal | None = None

    red: str
    es_offchain: bool = False
    memo_tag: str | None = None

    direccion_origen: str | None = None
    origen_etiqueta: str
    direccion_destino: str | None = None
    destino_etiqueta: str

    tx_id_blockchain: str | None = None
    order_id: str | None = None
    url_explorador_tx: str | None = None
    url_explorador_origen: str | None = None
    url_explorador_destino: str | None = None

    origen_dato: str
    es_traspaso_propio: bool
    notas: str | None = None


class KpisFlujos(BaseModel):
    """Métricas comparativas agregadas de entradas, salidas y comisiones."""

    total_todas: int
    total_entradas: int
    total_salidas: int
    entradas_eur: Decimal
    salidas_eur: Decimal
    flujo_neto_eur: Decimal
    comisiones_eur: Decimal
    entradas_fiat_eur: Decimal
    entradas_cripto_eur: Decimal
    salidas_fiat_eur: Decimal
    salidas_cripto_eur: Decimal


class PaginaFlujos(BaseModel):
    """Respuesta paginada de flujos de entrada y salida."""

    total: int
    pagina: int
    tamano_pagina: int
    total_paginas: int
    kpis: KpisFlujos
    redes_disponibles: list[str]
    items: list[FlujoCuentaOut]
