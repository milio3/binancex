"""Modelos de bóveda documental inmutable y control incremental de sincronización."""

from sqlalchemy import Boolean, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class ArchivoBoveda(Base):
    """Registro inmutable de cada artefacto crudo custodiado (JSON API o CSV mayor)."""

    __tablename__ = "archivos_boveda"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tipo_origen: Mapped[str] = mapped_column(String(32), index=True)
    nombre_archivo: Mapped[str] = mapped_column(String(255))
    ruta_relativa: Mapped[str] = mapped_column(String(512), unique=True)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    tamano_bytes: Mapped[int] = mapped_column(Integer)
    rango_desde_utc: Mapped[str | None] = mapped_column(String(40), nullable=True)
    rango_hasta_utc: Mapped[str | None] = mapped_column(String(40), nullable=True)
    registros_detectados: Mapped[int] = mapped_column(Integer, default=0)
    creado_en_madrid: Mapped[str] = mapped_column(String(40))


class EstadoSincronizacion(Base):
    """Cursor incremental por endpoint y símbolo para reanudar sin repetir descargas."""

    __tablename__ = "estados_sincronizacion"
    __table_args__ = (
        UniqueConstraint("dominio", "clave_curso", name="uq_sync_dominio_clave"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    dominio: Mapped[str] = mapped_column(String(64), index=True)
    clave_curso: Mapped[str] = mapped_column(String(64), default="GLOBAL")
    ultimo_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ultimo_timestamp_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_registros: Mapped[int] = mapped_column(Integer, default=0)
    completado: Mapped[bool] = mapped_column(Boolean, default=False)
    actualizado_en_madrid: Mapped[str] = mapped_column(String(40))
