"""Fixtures de aislamiento estricto de base de datos para pytest."""

from collections.abc import Generator
from pathlib import Path

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import obtener_configuracion
from app.core.database import Base, crear_motor, get_db
from app.main import crear_aplicacion


@pytest.fixture()
def entorno_aislado(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[dict[str, object], None, None]:
    """Aísla completamente SQLite, bóveda cruda y exportaciones en un directorio temporal."""
    ruta_db = tmp_path / "test_binancex.db"
    ruta_boveda = tmp_path / "boveda_cruda"
    ruta_export = tmp_path / "exportaciones"
    ruta_boveda.mkdir(parents=True, exist_ok=True)
    (ruta_boveda / "api_json").mkdir(parents=True, exist_ok=True)
    (ruta_boveda / "csv_mayor").mkdir(parents=True, exist_ok=True)
    ruta_export.mkdir(parents=True, exist_ok=True)

    url_db = f"sqlite:///{ruta_db.as_posix()}"
    monkeypatch.setenv("ENTORNO", "pruebas")
    monkeypatch.setenv("RUTA_DATOS", str(tmp_path))
    monkeypatch.setenv("RUTA_BOVEDA", str(ruta_boveda))
    monkeypatch.setenv("RUTA_EXPORTACIONES", str(ruta_export))
    monkeypatch.setenv("DATABASE_URL", url_db)
    monkeypatch.setenv("BINANCE_API_KEY", "clave_prueba")
    monkeypatch.setenv("BINANCE_API_SECRET", "secreto_prueba")
    obtener_configuracion.cache_clear()

    cfg_test = obtener_configuracion()
    motor: Engine = crear_motor(url_db)
    import app.models  # noqa: F401

    Base.metadata.create_all(bind=motor)
    SessionTest = sessionmaker(bind=motor, autoflush=False, autocommit=False, expire_on_commit=False)

    def _override_get_db() -> Generator[Session, None, None]:
        sesion = SessionTest()
        try:
            yield sesion
        finally:
            sesion.close()

    app = crear_aplicacion()
    app.dependency_overrides[get_db] = _override_get_db

    with TestClient(app) as cliente_http:
        yield {
            "app": app,
            "client": cliente_http,
            "engine": motor,
            "session_factory": SessionTest,
            "config": cfg_test,
            "tmp_path": tmp_path,
        }

    app.dependency_overrides.clear()
    motor.dispose()
    obtener_configuracion.cache_clear()


@pytest.fixture()
def db_session(entorno_aislado: dict[str, object]) -> Generator[Session, None, None]:
    """Proporciona una sesión SQLite efímera aislada para pruebas unitarias de servicios."""
    factory = entorno_aislado["session_factory"]
    assert callable(factory)
    sesion: Session = factory()
    try:
        yield sesion
    finally:
        sesion.close()
