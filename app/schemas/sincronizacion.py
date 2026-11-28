"""Esquemas DTO para estado de sincronización API, ingesta CSV y bóveda."""

from pydantic import BaseModel, ConfigDict


class ArchivoBovedaOut(BaseModel):
    """Metadatos de un artefacto crudo archivado en la bóveda SHA-256."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    tipo_origen: str
    nombre_archivo: str
    ruta_relativa: str
    sha256: str
    tamano_bytes: int
    rango_desde_utc: str | None = None
    rango_hasta_utc: str | None = None
    registros_detectados: int
    creado_en_madrid: str


class ResultadoIngestaCsv(BaseModel):
    """Resumen de importación de archivos CSV/TAR.GZ/ZIP."""

    archivos_procesados: int
    filas_nuevas: int
    filas_duplicadas_omitidas: int
    grupos_creados: int


class PeticionSincronizacion(BaseModel):
    """Parámetros de disparo manual de sincronización API."""

    fecha_inicio: str | None = None
    incluir_spot: bool = True
    incluir_earn: bool = True
    incluir_fiat: bool = True
    simbolos_extra: list[str] = []
