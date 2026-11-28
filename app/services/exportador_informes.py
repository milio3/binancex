"""Generador de la suite de 10 informes equivalentes a Summ en XLSX, CSV-ZIP y HTML."""

from collections import defaultdict
import csv
from datetime import datetime
from decimal import Decimal
import html
import io
from pathlib import Path
from typing import Any
import zipfile

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import ahora_madrid, obtener_configuracion
from app.models.boveda import ArchivoBoveda
from app.models.fiscal import LoteFifo, ResumenCuadreActivo, TransmisionFifo
from app.models.transacciones import TransaccionUnificada
from app.services.motor_fiscal_fifo import obtener_resumen_fiscal_anual


def _str_num(valor: Decimal | None) -> str:
    if valor is None:
        return ""
    return format(valor, "f").rstrip("0").rstrip(".") or "0"


def _float_o_str(valor: Decimal | None) -> float | str:
    if valor is None:
        return ""
    return float(valor)


def calcular_tenencias_fin_anio(db: Session) -> list[dict[str, Any]]:
    """Calcula unidades disponibles al cierre de cada año presente en el Libro Maestro."""
    txs = db.scalars(
        select(TransaccionUnificada).order_by(TransaccionUnificada.fecha_utc.asc(), TransaccionUnificada.id.asc())
    ).all()
    if not txs:
        return []

    anios = sorted({tx.anio_fiscal for tx in txs})
    saldos_acumulados: dict[str, Decimal] = defaultdict(Decimal)
    filas: list[dict[str, Any]] = []

    idx = 0
    for anio in anios:
        while idx < len(txs) and txs[idx].anio_fiscal <= anio:
            tx = txs[idx]
            if tx.tipo_evento != "MOVIMIENTO_INTERNO":
                if tx.moneda_entrada and tx.cantidad_entrada:
                    saldos_acumulados[tx.moneda_entrada] += tx.cantidad_entrada
                if tx.moneda_salida and tx.cantidad_salida:
                    saldos_acumulados[tx.moneda_salida] -= tx.cantidad_salida
                if tx.moneda_comision and tx.cantidad_comision:
                    saldos_acumulados[tx.moneda_comision] -= tx.cantidad_comision
            idx += 1

        for moneda in sorted(saldos_acumulados):
            cantidad = saldos_acumulados[moneda]
            if cantidad != Decimal("0"):
                filas.append(
                    {
                        "anio": anio,
                        "moneda": moneda,
                        "saldo_31_diciembre": cantidad,
                    }
                )
    return filas


def construir_tablas_informes(db: Session, anio: int | None = None) -> dict[str, tuple[list[str], list[list[Any]]]]:
    """Construye los 10 conjuntos tabulares de datos listos para XLSX, CSV o HTML."""
    resumen = obtener_resumen_fiscal_anual(db, anio=anio)

    q_tx = select(TransaccionUnificada).order_by(TransaccionUnificada.fecha_utc.asc(), TransaccionUnificada.id.asc())
    q_tr = select(TransmisionFifo).order_by(TransmisionFifo.fecha_transmision_utc.asc(), TransmisionFifo.id.asc())
    if anio is not None:
        q_tx = q_tx.where(TransaccionUnificada.anio_fiscal == anio)
        q_tr = q_tr.where(TransmisionFifo.anio_fiscal == anio)

    txs = db.scalars(q_tx).all()
    trs = db.scalars(q_tr).all()
    lotes_vivos = db.scalars(
        select(LoteFifo).where(LoteFifo.cantidad_disponible > 0).order_by(LoteFifo.moneda.asc(), LoteFifo.fecha_adquisicion_utc.asc())
    ).all()
    cuadres = db.scalars(select(ResumenCuadreActivo).order_by(ResumenCuadreActivo.moneda.asc())).all()
    archivos_boveda = db.scalars(select(ArchivoBoveda).order_by(ArchivoBoveda.id.asc())).all()

    # 1. Resumen Fiscal AEAT
    hoja_1 = (
        ["Concepto Fiscal / Operativo", "Valor", "Observaciones AEAT"],
        [
            ["Periodo Analizado", str(anio) if anio else "Histórico Completo", "Zona horaria Europe/Madrid"],
            ["Fecha Generación", ahora_madrid().strftime("%Y-%m-%d %H:%M:%S"), "Hora oficial España"],
            ["Total Transacciones Unificadas", resumen["total_transacciones"], "Libro Maestro consolidado"],
            ["Transmisiones FIFO (lotes consumidos)", resumen["total_transmisiones_fifo"], "Base del Ahorro"],
            ["Valor Total de Transmisión (EUR)", _float_o_str(resumen["valor_transmision_total_eur"]), "Casillas IRPF ganancias/pérdidas"],
            ["Coste Total de Adquisición (EUR)", _float_o_str(resumen["coste_adquisicion_total_eur"]), "Incluye comisiones inherentes"],
            ["Ganancia / Pérdida Patrimonial Neta (EUR)", _float_o_str(resumen["ganancia_patrimonial_neta_eur"]), "Neto Base del Ahorro"],
            ["Ganancias Brutas (EUR)", _float_o_str(resumen["ganancias_brutas_eur"]), "Suma transmisiones positivas"],
            ["Pérdidas Brutas (EUR)", _float_o_str(resumen["perdidas_brutas_eur"]), "Suma transmisiones negativas"],
            ["Ingresos Simple Earn / Staking (EUR)", _float_o_str(resumen["ingresos_earn_eur"]), "Rendimientos Capital Mobiliario"],
            ["Ingresos Airdrops / Distribuciones (EUR)", _float_o_str(resumen["ingresos_airdrops_otros_eur"]), "Base General"],
            ["Reembolsos de Comisiones (EUR)", _float_o_str(resumen["reembolsos_fee_eur"]), "Rebates / Cashbacks"],
            ["Total Comisiones Pagadas (EUR)", _float_o_str(resumen["comisiones_totales_eur"]), "Trading + Red + Fiat"],
            ["Huecos FIFO Detectados", resumen["huecos_fifo_detectados"], "Debe ser 0 tras cargar historial completo"],
        ],
    )

    # 2. Ganancias de Capital FIFO
    hoja_2 = (
        [
            "ID Tx", "Año", "Moneda", "Rol", "Fecha Adquisición UTC", "Fecha Transmisión UTC",
            "Días Tenencia", "Cantidad Consumida", "Valor Transmisión (EUR)",
            "Coste Adquisición (EUR)", "Ganancia / Pérdida (EUR)", "Hueco FIFO",
        ],
        [
            [
                tr.transaccion_id, tr.anio_fiscal, tr.moneda, tr.rol,
                tr.fecha_adquisicion_utc.strftime("%Y-%m-%d %H:%M:%S"),
                tr.fecha_transmision_utc.strftime("%Y-%m-%d %H:%M:%S"),
                tr.dias_tenencia, _float_o_str(tr.cantidad_consumida),
                _float_o_str(tr.valor_transmision_eur), _float_o_str(tr.coste_adquisicion_eur),
                _float_o_str(tr.ganancia_perdida_eur), "SÍ" if tr.es_hueco_fifo else "NO",
            ]
            for tr in trs
        ],
    )

    # 3. Ingresos Earn, Staking y Airdrops
    hoja_3 = (
        ["ID", "Fecha Madrid", "Año", "Tipo", "Concepto Binance", "Moneda", "Cantidad", "Valor EUR", "Origen", "Fuente Cotización"],
        [
            [
                tx.id, tx.fecha_madrid, tx.anio_fiscal, tx.tipo_evento, tx.categoria_origen,
                tx.moneda_entrada or "", _float_o_str(tx.cantidad_entrada),
                _float_o_str(tx.valor_eur_operacion), tx.origen_dato, tx.fuente_cotizacion_eur or "",
            ]
            for tx in txs
            if tx.tipo_evento in {"INGRESO_EARN", "INGRESO_AIRDROP", "REEMBOLSO_FEE"}
        ],
    )

    # 4. Libro Maestro Completo de Transacciones
    hoja_4 = (
        [
            "ID", "Fecha UTC", "Fecha Madrid", "Año", "Tipo Evento", "Categoría Binance",
            "Moneda Entrada", "Cantidad Entrada", "Moneda Salida", "Cantidad Salida",
            "Moneda Fee", "Cantidad Fee", "Valor Operación (EUR)", "Valor Fee (EUR)",
            "Origen Dato", "Order ID", "Trade ID", "TxID Blockchain", "Notas",
        ],
        [
            [
                tx.id, tx.fecha_utc.strftime("%Y-%m-%d %H:%M:%S"), tx.fecha_madrid, tx.anio_fiscal,
                tx.tipo_evento, tx.categoria_origen,
                tx.moneda_entrada or "", _float_o_str(tx.cantidad_entrada),
                tx.moneda_salida or "", _float_o_str(tx.cantidad_salida),
                tx.moneda_comision or "", _float_o_str(tx.cantidad_comision),
                _float_o_str(tx.valor_eur_operacion), _float_o_str(tx.valor_eur_comision),
                tx.origen_dato, tx.order_id or "", tx.trade_id or "",
                tx.tx_id_blockchain or "", tx.notas or "",
            ]
            for tx in txs
        ],
    )

    # 5. Comisiones / Fees Pagadas
    hoja_5 = (
        ["ID Tx", "Fecha Madrid", "Año", "Tipo Evento", "Categoría", "Moneda Fee", "Cantidad Fee", "Valor Fee (EUR)"],
        [
            [
                tx.id, tx.fecha_madrid, tx.anio_fiscal, tx.tipo_evento, tx.categoria_origen,
                tx.moneda_comision or "", _float_o_str(tx.cantidad_comision), _float_o_str(tx.valor_eur_comision),
            ]
            for tx in txs
            if tx.cantidad_comision and tx.cantidad_comision > 0
        ],
    )

    # 6. Trazabilidad Fiat y Blockchain
    hoja_6 = (
        [
            "ID", "Fecha Madrid", "Año", "Tipo", "Moneda", "Cantidad", "Fee", "Valor EUR",
            "Red Blockchain", "Dirección", "TxID Blockchain", "Order ID", "Traspaso Propio",
        ],
        [
            [
                tx.id, tx.fecha_madrid, tx.anio_fiscal, tx.tipo_evento,
                tx.moneda_entrada or tx.moneda_salida or "",
                _float_o_str(tx.cantidad_entrada or tx.cantidad_salida),
                _float_o_str(tx.cantidad_comision),
                _float_o_str(tx.valor_eur_operacion),
                tx.red_blockchain or "", tx.direccion_destino or "",
                tx.tx_id_blockchain or "", tx.order_id or "",
                "SÍ" if tx.es_traspaso_propio else "NO",
            ]
            for tx in txs
            if tx.tipo_evento in {"DEPOSITO_FIAT", "RETIRO_FIAT", "DEPOSITO_CRIPTO", "RETIRO_CRIPTO"}
        ],
    )

    # 7. Inventario y Lotes FIFO Vivos (Post-Binance)
    hoja_7 = (
        [
            "ID Lote", "Moneda", "Fecha Adquisición UTC", "Cantidad Inicial",
            "Cantidad Viva Disponible", "Coste Unitario (EUR)", "Coste Vivo Proporcional (EUR)", "Origen",
        ],
        [
            [
                l.id, l.moneda, l.fecha_adquisicion_utc.strftime("%Y-%m-%d %H:%M:%S"),
                _float_o_str(l.cantidad_inicial), _float_o_str(l.cantidad_disponible),
                _float_o_str(l.coste_unitario_eur),
                _float_o_str((l.cantidad_disponible * l.coste_unitario_eur).quantize(Decimal("0.01"))),
                l.origen_tipo,
            ]
            for l in lotes_vivos
        ],
    )

    # 8. Tenencias Anuales y Referencia Modelo 721
    tenencias = calcular_tenencias_fin_anio(db)
    if anio is not None:
        tenencias = [t for t in tenencias if t["anio"] == anio]
    hoja_8 = (
        ["Año (31 Dic)", "Moneda", "Saldo al 31 de Diciembre (Unidades)"],
        [[t["anio"], t["moneda"], _float_o_str(t["saldo_31_diciembre"])] for t in tenencias],
    )

    # 9. Disposiciones No Gravables (Movimientos Internos y Traspasos Propios)
    hoja_9 = (
        ["ID", "Fecha Madrid", "Año", "Tipo", "Categoría", "Moneda", "Cantidad", "TxID / Notas"],
        [
            [
                tx.id, tx.fecha_madrid, tx.anio_fiscal, tx.tipo_evento, tx.categoria_origen,
                tx.moneda_entrada or tx.moneda_salida or "",
                _float_o_str(tx.cantidad_entrada or tx.cantidad_salida),
                tx.tx_id_blockchain or tx.notas or "",
            ]
            for tx in txs
            if tx.tipo_evento == "MOVIMIENTO_INTERNO" or (tx.tipo_evento == "RETIRO_CRIPTO" and tx.es_traspaso_propio)
        ],
    )

    # 10. Auditoría de Cuadre y Bóveda SHA-256
    filas_10: list[list[Any]] = [
        [
            "CUADRE", c.moneda, _float_o_str(c.saldo_api), _float_o_str(c.saldo_csv_neto),
            _float_o_str(c.saldo_libro_maestro), _float_o_str(c.diferencia), c.estado,
        ]
        for c in cuadres
    ]
    for arq in archivos_boveda:
        filas_10.append(
            [
                "BOVEDA_SHA256", arq.tipo_origen, arq.nombre_archivo, arq.sha256,
                arq.registros_detectados, arq.rango_desde_utc or "", arq.creado_en_madrid,
            ]
        )
    hoja_10 = (
        ["Sección", "Moneda / Origen", "API / Archivo", "CSV Neto / SHA-256", "Libro Maestro / Filas", "Diferencia / Desde", "Estado / Fecha"],
        filas_10,
    )

    return {
        "01_Resumen_Fiscal_AEAT": hoja_1,
        "02_Ganancias_Capital_FIFO": hoja_2,
        "03_Ingresos_Earn_Airdrops": hoja_3,
        "04_Libro_Maestro": hoja_4,
        "05_Comisiones_Pagadas": hoja_5,
        "06_Trazabilidad_Fiat_Chain": hoja_6,
        "07_Lotes_FIFO_Vivos": hoja_7,
        "08_Tenencias_Anuales_M721": hoja_8,
        "09_No_Gravables": hoja_9,
        "10_Auditoria_Cuadre_Boveda": hoja_10,
    }


def generar_excel_bytes(db: Session, anio: int | None = None) -> bytes:
    """Genera el libro Excel multi-pestaña completo formateado listo para descargar."""
    tablas = construir_tablas_informes(db, anio=anio)
    wb = Workbook()
    # Eliminar hoja inicial vacía
    wb.remove(wb.active)

    relleno_cab = PatternFill(start_color="1F2937", end_color="1F2937", fill_type="solid")
    fuente_cab = Font(color="F9FAFB", bold=True, size=11)
    alineacion_cab = Alignment(horizontal="left", vertical="center")

    for nombre_hoja, (cabeceras, filas) in tablas.items():
        ws = wb.create_sheet(title=nombre_hoja[:31])
        ws.append(cabeceras)
        ws.freeze_panes = "A2"

        for celda in ws[1]:
            celda.fill = relleno_cab
            celda.font = fuente_cab
            celda.alignment = alineacion_cab

        for fila in filas:
            ws.append(fila)

        for col in ws.columns:
            letra = col[0].column_letter
            max_len = max((len(str(c.value or "")) for c in col[:200]), default=10)
            ws.column_dimensions[letra].width = min(max(max_len + 4, 12), 42)

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def generar_csv_zip_bytes(db: Session, anio: int | None = None) -> bytes:
    """Genera un archivo .zip con los 10 informes en formato CSV UTF-8 con BOM."""
    tablas = construir_tablas_informes(db, anio=anio)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for nombre, (cabeceras, filas) in tablas.items():
            sio = io.StringIO()
            escritor = csv.writer(sio)
            escritor.writerow(cabeceras)
            escritor.writerows(filas)
            zf.writestr(f"{nombre}.csv", sio.getvalue().encode("utf-8-sig"))
    return buffer.getvalue()


def generar_html_imprimible(db: Session, anio: int | None = None) -> str:
    """Genera un informe HTML limpio y autocontenido optimizado para imprimir a PDF."""
    tablas = construir_tablas_informes(db, anio=anio)
    titulo_anio = f"Ejercicio {anio}" if anio else "Histórico Completo"
    secciones: list[str] = []

    for nombre, (cabeceras, filas) in tablas.items():
        ths = "".join(f"<th>{html.escape(str(c))}</th>" for c in cabeceras)
        trs = []
        for fila in filas[:500]:
            tds = "".join(f"<td>{html.escape(str(celda))}</td>" for celda in fila)
            trs.append(f"<tr>{tds}</tr>")
        nota_truncado = (
            f"<p class='nota'>Mostrando 500 de {len(filas)} filas. Consulta el Excel o CSV para el listado íntegro.</p>"
            if len(filas) > 500
            else ""
        )
        secciones.append(
            f"<section><h2>{html.escape(nombre.replace('_', ' '))}</h2>"
            f"<table><thead><tr>{ths}</tr></thead><tbody>{''.join(trs)}</tbody></table>{nota_truncado}</section>"
        )

    return f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8" />
<title>BinanceX — Informe Fiscal AEAT ({html.escape(titulo_anio)})</title>
<style>
body {{ font-family: system-ui, -apple-system, sans-serif; color: #111827; margin: 28px; line-height: 1.5; }}
h1 {{ font-size: 24px; margin-bottom: 4px; }}
.sub {{ color: #4B5563; margin-bottom: 24px; }}
h2 {{ font-size: 18px; margin-top: 28px; border-bottom: 2px solid #E5E7EB; padding-bottom: 6px; }}
table {{ width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 12px; }}
th, td {{ border: 1px solid #D1D5DB; padding: 6px 8px; text-align: left; }}
th {{ background: #F3F4F6; font-weight: 600; }}
.nota {{ font-size: 12px; color: #6B7280; margin-top: 6px; }}
@media print {{ section {{ page-break-inside: avoid; }} }}
</style>
</head>
<body>
<h1>Informe Fiscal y Documental BinanceX — {html.escape(titulo_anio)}</h1>
<p class="sub">Generado el {ahora_madrid().strftime("%d/%m/%Y %H:%M:%S")} (Europe/Madrid) · Método FIFO estricto AEAT</p>
{''.join(secciones)}
</body>
</html>"""


def exportar_paquete_completo_en_disco(
    db: Session,
    destino: Path | None = None,
    anio: int | None = None,
) -> dict[str, Path]:
    """Escribe en disco el libro Excel, el ZIP de CSVs y el HTML imprimible."""
    cfg = obtener_configuracion()
    carpeta = destino or cfg.RUTA_EXPORTACIONES
    carpeta.mkdir(parents=True, exist_ok=True)
    sufijo = str(anio) if anio else "completo"
    sello = datetime.now().strftime("%Y%m%d_%H%M%S")

    ruta_xlsx = carpeta / f"binancex_informes_{sufijo}_{sello}.xlsx"
    ruta_zip = carpeta / f"binancex_csv_{sufijo}_{sello}.zip"
    ruta_html = carpeta / f"binancex_resumen_{sufijo}_{sello}.html"

    ruta_xlsx.write_bytes(generar_excel_bytes(db, anio=anio))
    ruta_zip.write_bytes(generar_csv_zip_bytes(db, anio=anio))
    ruta_html.write_text(generar_html_imprimible(db, anio=anio), encoding="utf-8")

    return {"xlsx": ruta_xlsx, "csv_zip": ruta_zip, "html": ruta_html}
