"""Pruebas de salud, preparación, pragmas SQLite WAL y precisión decimal."""

from decimal import Decimal

from sqlalchemy import text

from app.core.database import respaldo_en_caliente, verificar_integridad_sqlite
from app.models.tipos import normalizar_decimal_str


def test_endpoints_health_y_ready(entorno_aislado: dict[str, object]) -> None:
    client = entorno_aislado["client"]
    resp_health = client.get("/health")
    assert resp_health.status_code == 200
    datos = resp_health.json()
    assert datos["status"] == "ok"
    assert datos["version"] == entorno_aislado["config"].VERSION

    resp_ready = client.get("/ready")
    assert resp_ready.status_code == 200
    assert resp_ready.json() == {"status": "ready", "db": "ok"}


def test_pragmas_wal_y_integridad_sqlite(db_session, entorno_aislado: dict[str, object]) -> None:
    estado = verificar_integridad_sqlite(db_session)
    assert estado["ok"] is True
    assert estado["journal_mode"].lower() == "wal"
    fk_activo = db_session.execute(text("PRAGMA foreign_keys;")).scalar_one()
    assert fk_activo == 1

    tmp_path = entorno_aislado["tmp_path"]
    destino_backup = tmp_path / "backup_caliente.db"
    respaldo_en_caliente(tmp_path / "test_binancex.db", destino_backup)
    assert destino_backup.exists()
    assert destino_backup.stat().st_size > 0


def test_normalizacion_decimal_exacto() -> None:
    assert normalizar_decimal_str(Decimal("0.00000000")) == "0"
    assert normalizar_decimal_str(Decimal("1.23000000")) == "1.23"
    assert normalizar_decimal_str(Decimal("0.000000010000")) == "0.00000001"
    assert normalizar_decimal_str(Decimal("-1250.5000")) == "-1250.5"
