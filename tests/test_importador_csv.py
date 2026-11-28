"""Pruebas de bóveda documental SHA-256 e importador de CSV / TAR.GZ / ZIP."""

from decimal import Decimal
import io
import tarfile

from sqlalchemy import select

from app.models.transacciones import ApunteCsvMayor
from app.services.boveda_documental import verificar_integridad_boveda
from app.services.importador_csv import importar_archivo_extracto

CSV_MUESTRA = """User_ID,UTC_Time,Account,Operation,Coin,Change,Remark
123456,2024-03-10 10:15:00,Spot,Deposit,EUR,1000.00000000,SEPA
123456,2024-03-10 11:00:00,Spot,Transaction Spend,EUR,-500.00000000,
123456,2024-03-10 11:00:00,Spot,Transaction Buy,BTC,0.00800000,
123456,2024-03-10 11:00:00,Spot,Transaction Fee,BNB,-0.00100000,
123456,2024-03-11 02:00:00,Earn,Simple Earn Flexible Interest,BTC,0.00001234,Flexible
123456,2024-03-12 18:00:00,Spot,Small Assets Exchange BNB,ADA,-1.50000000,Dust
123456,2024-03-12 18:00:00,Spot,Small Assets Exchange BNB,XRP,-2.00000000,Dust
123456,2024-03-12 18:00:00,Spot,Small Assets Exchange BNB,BNB,0.00450000,Dust
"""


def _crear_tar_gz_en_memoria(nombre_csv: str, texto_csv: str) -> bytes:
    buffer = io.BytesIO()
    datos = texto_csv.encode("utf-8")
    with tarfile.open(fileobj=buffer, mode="w:gz") as tf:
        info = tarfile.TarInfo(name=nombre_csv)
        info.size = len(datos)
        tf.addfile(info, io.BytesIO(datos))
    return buffer.getvalue()


def test_importar_tar_gz_y_boveda_sha256(db_session, entorno_aislado: dict[str, object]) -> None:
    archivo_targz = _crear_tar_gz_en_memoria("extracto_2024.csv", CSV_MUESTRA)

    res1 = importar_archivo_extracto(db_session, "binance_2024.tar.gz", archivo_targz)
    assert res1["archivos_procesados"] == 1
    assert res1["filas_nuevas"] == 8
    assert res1["filas_duplicadas_omitidas"] == 0

    # Re-subir exactamente el mismo archivo no debe duplicar ni reescribir filas
    res2 = importar_archivo_extracto(db_session, "binance_2024.tar.gz", archivo_targz)
    assert res2["archivos_procesados"] == 0
    assert res2["filas_nuevas"] == 0

    apuntes = db_session.scalars(select(ApunteCsvMayor).order_by(ApunteCsvMayor.id.asc())).all()
    assert len(apuntes) == 8

    # Las 3 filas del trade Spot de las 11:00:00 comparten grupo
    grupos_spot = {a.id_grupo_mayor for a in apuntes if "Transaction" in a.operacion}
    assert len(grupos_spot) == 1

    # Las 3 filas de conversión de polvo comparten grupo
    grupos_dust = {a.id_grupo_mayor for a in apuntes if "Small Assets" in a.operacion}
    assert len(grupos_dust) == 1

    # La precisión decimal de Satoshi se mantiene intacta
    interes = next(a for a in apuntes if "Flexible Interest" in a.operacion)
    assert interes.variacion == Decimal("0.00001234")

    # Verificar integridad de la bóveda en disco
    estado_boveda = verificar_integridad_boveda(db_session)
    assert estado_boveda["ok"] is True
    assert estado_boveda["verificados_ok"] == 1


def test_importar_csv_cabeceras_espanol_y_offset_utc2(db_session, entorno_aislado: dict[str, object]) -> None:
    """Soporta extractos exportados en español con fecha YY-MM-DD y sufijo (UTC+2)."""
    from datetime import datetime
    from app.services.reconciliador import ejecutar_reconciliacion

    csv_es = (
        "ID de usuario,Tiempo,Cuenta,Operación,Moneda,Cambio,Observación\n"
        "12069232,25-01-03 12:13:38,Spot,Transaction Revenue,USDT,5.214,\n"
        "12069232,25-01-03 12:13:38,Spot,Transaction Sold,BIO,-6.6,\n"
        "12069232,25-01-03 12:13:38,Spot,Transaction Fee,USDT,-0.005214,\n"
        "12069232,25-01-14 21:55:33,Spot,Transfer Between Spot and Strategy Account,USDT,100,\n"
        "12069232,25-02-26 14:52:43,Funding,Crypto Box,CGPT,0.05,Binance Pay\n"
    ).encode("utf-8")

    res = importar_archivo_extracto(
        db_session,
        "Binance-Historial-de-transacciones-202604261737(UTC+2).csv",
        csv_es,
    )
    assert res["archivos_procesados"] == 1
    assert res["filas_nuevas"] == 5

    apuntes = db_session.scalars(select(ApunteCsvMayor).order_by(ApunteCsvMayor.id.asc())).all()
    assert apuntes[0].fecha_utc == datetime(2025, 1, 3, 10, 13, 38)
    assert apuntes[0].moneda == "USDT"

    ejecutar_reconciliacion(db_session)
    from app.models.transacciones import TransaccionUnificada

    txs = db_session.scalars(select(TransaccionUnificada).order_by(TransaccionUnificada.id.asc())).all()
    tipos = {tx.tipo_evento for tx in txs}
    assert "PERMUTA" in tipos
    assert "MOVIMIENTO_INTERNO" in tipos
    assert "INGRESO_AIRDROP" in tipos
