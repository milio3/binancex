"""Configuración tipada y versión centralizada de BinanceX."""

from datetime import datetime
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic_settings import BaseSettings, SettingsConfigDict


ZONA_HORARIA_MADRID = ZoneInfo("Europe/Madrid")


def ahora_madrid() -> datetime:
    """Devuelve la fecha y hora actual en la zona horaria oficial de España."""
    return datetime.now(ZONA_HORARIA_MADRID)


def parsear_anio_opcional(valor: str | int | None) -> int | None:
    """Convierte parámetros de año HTML (incluyendo cadena vacía) en int o None."""
    if valor is None:
        return None
    if isinstance(valor, int):
        return valor
    texto = valor.strip()
    if not texto:
        return None
    try:
        return int(texto)
    except ValueError:
        return None


class Configuracion(BaseSettings):
    """Parámetros operativos cargados desde variables de entorno y fichero .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    NOMBRE_APP: str = "BinanceX"
    VERSION: str = "0.3.0"
    ENTORNO: str = "desarrollo"
    PUERTO_APP: int = 8050
    TZ: str = "Europe/Madrid"
    HTTP_TIMEOUT_SECONDS: float = 20.0

    # Credenciales Read-Only de Binance (opcionales si solo se procesan extractos CSV)
    BINANCE_API_KEY: str = ""
    BINANCE_API_SECRET: str = ""
    BINANCE_BASE_URL: str = "https://api.binance.com"
    FECHA_INICIO_HISTORIAL: str = "2017-07-01"

    # Rutas locales de datos persistentes y bóveda documental
    RUTA_DATOS: Path = Path("./data")
    RUTA_BOVEDA: Path = Path("./data/boveda_cruda")
    RUTA_EXPORTACIONES: Path = Path("./data/exportaciones")
    DATABASE_URL: str = "sqlite:///./data/binancex.db"

    def asegurar_directorios(self) -> None:
        """Garantiza la existencia de los directorios locales de persistencia."""
        self.RUTA_DATOS.mkdir(parents=True, exist_ok=True)
        self.RUTA_BOVEDA.mkdir(parents=True, exist_ok=True)
        (self.RUTA_BOVEDA / "api_json").mkdir(parents=True, exist_ok=True)
        (self.RUTA_BOVEDA / "csv_mayor").mkdir(parents=True, exist_ok=True)
        self.RUTA_EXPORTACIONES.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def obtener_configuracion() -> Configuracion:
    """Retorna la instancia cacheada de configuración global."""
    cfg = Configuracion()
    cfg.asegurar_directorios()
    return cfg
