"""Motor SQLite en modo WAL, gestión de sesiones, auditoría y respaldo en caliente."""

from collections.abc import Generator
from pathlib import Path
import sqlite3
from typing import Any

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import obtener_configuracion


class Base(DeclarativeBase):
    """Clase base declarativa de todos los modelos ORM."""


def _configurar_pragmas_sqlite(dbapi_connection: Any, _connection_record: Any) -> None:
    """Fuerza modo WAL, integridad referencial y timeout en cada conexión SQLite."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL;")
    cursor.execute("PRAGMA synchronous=NORMAL;")
    cursor.execute("PRAGMA foreign_keys=ON;")
    cursor.execute("PRAGMA busy_timeout=10000;")
    cursor.close()


def crear_motor(database_url: str | None = None) -> Engine:
    """Construye un Engine SQLAlchemy para SQLite con configuración WAL segura."""
    url = database_url or obtener_configuracion().DATABASE_URL
    if url.startswith("sqlite:///"):
        ruta_archivo = url.removeprefix("sqlite:///")
        if ruta_archivo != ":memory:":
            Path(ruta_archivo).parent.mkdir(parents=True, exist_ok=True)

    motor = create_engine(
        url,
        connect_args={"check_same_thread": False, "timeout": 10},
        future=True,
    )
    event.listen(motor, "connect", _configurar_pragmas_sqlite)
    return motor


engine: Engine = crear_motor()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def inicializar_bd(motor: Engine | None = None) -> None:
    """Crea todas las tablas registradas si no existen todavía."""
    import app.models  # noqa: F401

    objetivo = motor or engine
    Base.metadata.create_all(bind=objetivo)


def get_db() -> Generator[Session, None, None]:
    """Dependencia FastAPI síncrona para inyectar sesiones SQLite en threadpool."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def verificar_integridad_sqlite(db: Session) -> dict[str, Any]:
    """Ejecuta PRAGMA integrity_check y PRAGMA foreign_key_check sobre la base activa."""
    integridad = db.execute(text("PRAGMA integrity_check;")).scalar_one()
    errores_fk = db.execute(text("PRAGMA foreign_key_check;")).fetchall()
    modo_journal = db.execute(text("PRAGMA journal_mode;")).scalar_one()
    return {
        "integrity_check": str(integridad),
        "foreign_key_errors": len(errores_fk),
        "journal_mode": str(modo_journal),
        "ok": str(integridad).lower() == "ok" and len(errores_fk) == 0,
    }


def respaldo_en_caliente(ruta_origen: Path, ruta_destino: Path) -> Path:
    """Realiza un volcado atómico en caliente de SQLite usando la API nativa .backup()."""
    ruta_destino.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(ruta_origen), timeout=10) as origen:
        with sqlite3.connect(str(ruta_destino)) as destino:
            origen.backup(destino)
    return ruta_destino
