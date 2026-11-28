"""Modelos de staging (API cruda + CSV mayor) y Libro Maestro unificado."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.tipos import DecimalExacto


class EventoApiCrudo(Base):
    """Evento normalizado proveniente de la API REST Read-Only de Binance."""

    __tablename__ = "eventos_api_crudos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    dominio: Mapped[str] = mapped_column(String(64), index=True)
    clave_unica_nativa: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    fecha_utc: Mapped[datetime] = mapped_column(DateTime, index=True)
    datos_json: Mapped[str] = mapped_column(Text)
    archivo_boveda_id: Mapped[int | None] = mapped_column(
        ForeignKey("archivos_boveda.id", ondelete="SET NULL"),
        nullable=True,
    )
    conciliado: Mapped[bool] = mapped_column(Boolean, default=False)
    creado_en_madrid: Mapped[str] = mapped_column(String(40))


class ApunteCsvMayor(Base):
    """Fila individual del extracto anual 'Generar todos los extractos' de Binance."""

    __tablename__ = "apuntes_csv_mayor"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    archivo_boveda_id: Mapped[int] = mapped_column(
        ForeignKey("archivos_boveda.id", ondelete="CASCADE"),
        index=True,
    )
    hash_fila: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_id_binance: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fecha_utc: Mapped[datetime] = mapped_column(DateTime, index=True)
    cuenta: Mapped[str] = mapped_column(String(64), index=True)
    operacion: Mapped[str] = mapped_column(String(128), index=True)
    moneda: Mapped[str] = mapped_column(String(32), index=True)
    variacion: Mapped[Decimal] = mapped_column(DecimalExacto)
    observacion: Mapped[str | None] = mapped_column(Text, nullable=True)
    id_grupo_mayor: Mapped[str | None] = mapped_column(String(128), index=True, nullable=True)
    conciliado: Mapped[bool] = mapped_column(Boolean, default=False)


class TransaccionUnificada(Base):
    """Libro Maestro canónico resultante de reconciliar API + Libro Mayor CSV."""

    __tablename__ = "transacciones_unificadas"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    clave_idempotencia: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    fecha_utc: Mapped[datetime] = mapped_column(DateTime, index=True)
    fecha_madrid: Mapped[str] = mapped_column(String(40))
    anio_fiscal: Mapped[int] = mapped_column(Integer, index=True)

    tipo_evento: Mapped[str] = mapped_column(String(48), index=True)
    categoria_origen: Mapped[str] = mapped_column(String(128))

    moneda_entrada: Mapped[str | None] = mapped_column(String(32), index=True, nullable=True)
    cantidad_entrada: Mapped[Decimal | None] = mapped_column(DecimalExacto, nullable=True)

    moneda_salida: Mapped[str | None] = mapped_column(String(32), index=True, nullable=True)
    cantidad_salida: Mapped[Decimal | None] = mapped_column(DecimalExacto, nullable=True)

    moneda_comision: Mapped[str | None] = mapped_column(String(32), nullable=True)
    cantidad_comision: Mapped[Decimal | None] = mapped_column(DecimalExacto, nullable=True)

    precio_unitario_par: Mapped[Decimal | None] = mapped_column(DecimalExacto, nullable=True)
    valor_eur_operacion: Mapped[Decimal | None] = mapped_column(DecimalExacto, nullable=True)
    valor_eur_comision: Mapped[Decimal | None] = mapped_column(DecimalExacto, nullable=True)
    fuente_cotizacion_eur: Mapped[str | None] = mapped_column(String(128), nullable=True)

    origen_dato: Mapped[str] = mapped_column(String(32), index=True)
    order_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    trade_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    tx_id_blockchain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    red_blockchain: Mapped[str | None] = mapped_column(String(64), nullable=True)
    direccion_destino: Mapped[str | None] = mapped_column(String(255), nullable=True)

    es_traspaso_propio: Mapped[bool] = mapped_column(Boolean, default=True)
    notas: Mapped[str | None] = mapped_column(Text, nullable=True)
