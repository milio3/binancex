"""Modelos del motor fiscal AEAT (FIFO), caché de cotizaciones EUR y cuadre."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.tipos import DecimalExacto


class CotizacionHistoricaEur(Base):
    """Caché persistente de precios históricos en EUR por moneda y minuto UTC."""

    __tablename__ = "cotizaciones_historicas_eur"
    __table_args__ = (
        UniqueConstraint("moneda", "minuto_utc", name="uq_cotizacion_moneda_minuto"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    moneda: Mapped[str] = mapped_column(String(32), index=True)
    minuto_utc: Mapped[str] = mapped_column(String(20), index=True)
    precio_eur: Mapped[Decimal] = mapped_column(DecimalExacto)
    fuente: Mapped[str] = mapped_column(String(64))


class LoteFifo(Base):
    """Lote de adquisición homogéneo por activo para valoración FIFO estricta."""

    __tablename__ = "lotes_fifo"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    moneda: Mapped[str] = mapped_column(String(32), index=True)
    transaccion_origen_id: Mapped[int] = mapped_column(
        ForeignKey("transacciones_unificadas.id", ondelete="CASCADE"),
        index=True,
    )
    fecha_adquisicion_utc: Mapped[datetime] = mapped_column(DateTime, index=True)
    cantidad_inicial: Mapped[Decimal] = mapped_column(DecimalExacto)
    cantidad_disponible: Mapped[Decimal] = mapped_column(DecimalExacto)
    coste_unitario_eur: Mapped[Decimal] = mapped_column(DecimalExacto)
    coste_total_eur: Mapped[Decimal] = mapped_column(DecimalExacto)
    origen_tipo: Mapped[str] = mapped_column(String(48))


class TransmisionFifo(Base):
    """Registro detallado lote a lote de cada venta, permuta o consumo por comisión."""

    __tablename__ = "transmisiones_fifo"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    transaccion_id: Mapped[int] = mapped_column(
        ForeignKey("transacciones_unificadas.id", ondelete="CASCADE"),
        index=True,
    )
    lote_id: Mapped[int | None] = mapped_column(
        ForeignKey("lotes_fifo.id", ondelete="SET NULL"),
        nullable=True,
    )
    anio_fiscal: Mapped[int] = mapped_column(Integer, index=True)
    moneda: Mapped[str] = mapped_column(String(32), index=True)
    rol: Mapped[str] = mapped_column(String(32), default="PRINCIPAL")
    fecha_adquisicion_utc: Mapped[datetime] = mapped_column(DateTime)
    fecha_transmision_utc: Mapped[datetime] = mapped_column(DateTime, index=True)
    dias_tenencia: Mapped[int] = mapped_column(Integer)
    cantidad_consumida: Mapped[Decimal] = mapped_column(DecimalExacto)
    valor_transmision_eur: Mapped[Decimal] = mapped_column(DecimalExacto)
    coste_adquisicion_eur: Mapped[Decimal] = mapped_column(DecimalExacto)
    ganancia_perdida_eur: Mapped[Decimal] = mapped_column(DecimalExacto)
    es_hueco_fifo: Mapped[bool] = mapped_column(Boolean, default=False)


class InstantaneaSaldo(Base):
    """Snapshot real de saldos reportado por la API de Binance para auditoría."""

    __tablename__ = "instantaneas_saldo"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    moneda: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    saldo_spot: Mapped[Decimal] = mapped_column(DecimalExacto, default=Decimal("0"))
    saldo_funding: Mapped[Decimal] = mapped_column(DecimalExacto, default=Decimal("0"))
    saldo_earn: Mapped[Decimal] = mapped_column(DecimalExacto, default=Decimal("0"))
    saldo_total_api: Mapped[Decimal] = mapped_column(DecimalExacto, default=Decimal("0"))
    capturado_en_madrid: Mapped[str] = mapped_column(String(40))


class ResumenCuadreActivo(Base):
    """Comparativa matemática de saldos: API real vs CSV bruto vs Libro Maestro."""

    __tablename__ = "resumen_cuadre_activos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    moneda: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    saldo_api: Mapped[Decimal] = mapped_column(DecimalExacto, default=Decimal("0"))
    saldo_csv_neto: Mapped[Decimal] = mapped_column(DecimalExacto, default=Decimal("0"))
    saldo_libro_maestro: Mapped[Decimal] = mapped_column(DecimalExacto, default=Decimal("0"))
    diferencia: Mapped[Decimal] = mapped_column(DecimalExacto, default=Decimal("0"))
    estado: Mapped[str] = mapped_column(String(32), index=True)
    actualizado_en_madrid: Mapped[str] = mapped_column(String(40))
