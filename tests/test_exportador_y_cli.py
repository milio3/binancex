"""Pruebas del exportador de 10 informes (.xlsx/.csv/.html) y comandos CLI."""

from datetime import datetime
from decimal import Decimal
import io
import zipfile

from openpyxl import load_workbook
from typer.testing import CliRunner

from app.cli import cli
from app.models.transacciones import TransaccionUnificada
from app.services.exportador_informes import (
    exportar_paquete_completo_en_disco,
    generar_csv_individual_bytes,
    generar_csv_zip_bytes,
    generar_excel_bytes,
    generar_html_imprimible,
    generar_html_individual,
)
from app.services.motor_fiscal_fifo import recalcular_fiscal_fifo


def test_generar_10_informes_xlsx_csv_html(db_session, entorno_aislado: dict[str, object]) -> None:
    tx1 = TransaccionUnificada(
        clave_idempotencia="EXP:1",
        fecha_utc=datetime(2025, 1, 15, 10, 0, 0),
        fecha_madrid="2025-01-15T11:00:00+01:00",
        anio_fiscal=2025,
        tipo_evento="COMPRA",
        categoria_origen="Spot BTCEUR",
        moneda_entrada="BTC",
        cantidad_entrada=Decimal("0.1"),
        moneda_salida="EUR",
        cantidad_salida=Decimal("5000"),
        valor_eur_operacion=Decimal("5000"),
        valor_eur_comision=Decimal("5"),
        origen_dato="CONCILIADO_API_CSV",
        es_traspaso_propio=False,
    )
    tx2 = TransaccionUnificada(
        clave_idempotencia="EXP:2",
        fecha_utc=datetime(2025, 6, 1, 12, 0, 0),
        fecha_madrid="2025-06-01T14:00:00+02:00",
        anio_fiscal=2025,
        tipo_evento="VENTA",
        categoria_origen="Spot BTCEUR",
        moneda_entrada="EUR",
        cantidad_entrada=Decimal("3000"),
        moneda_salida="BTC",
        cantidad_salida=Decimal("0.05"),
        valor_eur_operacion=Decimal("3000"),
        valor_eur_comision=Decimal("3"),
        origen_dato="CONCILIADO_API_CSV",
        es_traspaso_propio=False,
    )
    db_session.add_all([tx1, tx2])
    db_session.commit()
    recalcular_fiscal_fifo(db_session)

    xlsx_bytes = generar_excel_bytes(db_session, anio=2025)
    wb = load_workbook(io.BytesIO(xlsx_bytes))
    assert len(wb.sheetnames) == 10
    assert "01_Resumen_Fiscal_AEAT" in wb.sheetnames
    assert "07_Lotes_FIFO_Vivos" in wb.sheetnames

    zip_bytes = generar_csv_zip_bytes(db_session, anio=2025)
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        assert len(zf.namelist()) == 10
        assert "04_Libro_Maestro.csv" in zf.namelist()

    html_str = generar_html_imprimible(db_session, anio=2025)
    assert "Informe Fiscal y Documental BinanceX" in html_str
    assert "02 Ganancias Capital FIFO" in html_str

    clave_ind, csv_ind = generar_csv_individual_bytes(db_session, "02", anio=2025)
    assert clave_ind == "02_Ganancias_Capital_FIFO"
    assert "Ganancia / Pérdida (EUR)" in csv_ind.decode("utf-8-sig")

    clave_html, html_ind = generar_html_individual(db_session, "02", anio=2025)
    assert clave_html == "02_Ganancias_Capital_FIFO"
    assert "Imprimir / Guardar PDF" in html_ind

    tmp_path = entorno_aislado["tmp_path"]
    rutas = exportar_paquete_completo_en_disco(db_session, destino=tmp_path / "out", anio=2025)
    assert rutas["xlsx"].exists()
    assert rutas["csv_zip"].exists()
    assert rutas["html"].exists()


def test_cli_importar_procesar_y_exportar(entorno_aislado: dict[str, object], monkeypatch) -> None:
    # Redirigir SessionLocal de la CLI a la sesión aislada del entorno de pruebas
    import app.cli as modulo_cli

    monkeypatch.setattr(modulo_cli, "SessionLocal", entorno_aislado["session_factory"])
    monkeypatch.setattr(modulo_cli, "inicializar_bd", lambda: None)

    tmp_path = entorno_aislado["tmp_path"]
    ruta_csv = tmp_path / "prueba_cli.csv"
    ruta_csv.write_text(
        "User_ID,UTC_Time,Account,Operation,Coin,Change,Remark\n"
        "1,2025-02-01 10:00:00,Spot,Deposit,EUR,1000,SEPA\n"
        "1,2025-02-01 10:05:00,Spot,Transaction Spend,EUR,-1000,\n"
        "1,2025-02-01 10:05:00,Spot,Transaction Buy,ETH,0.5,\n",
        encoding="utf-8",
    )

    runner = CliRunner()
    r1 = runner.invoke(cli, ["importar-csv", str(ruta_csv)])
    assert r1.exit_code == 0, r1.output
    assert "3 filas nuevas" in r1.output

    r2 = runner.invoke(cli, ["procesar-todo", "--sin-red"])
    assert r2.exit_code == 0, r2.output
    assert "Reconciliación: 2 unificadas" in r2.output

    r3 = runner.invoke(cli, ["exportar", "--destino", str(tmp_path / "cli_out")])
    assert r3.exit_code == 0, r3.output
    assert "Generado [xlsx]" in r3.output

    r4 = runner.invoke(cli, ["verificar-boveda"])
    assert r4.exit_code == 0, r4.output
