"""Lector, custodia SHA-256 e informe simplificado para el Excel multi-pestaña de Datos Personales de Binance."""

from datetime import date, datetime
from decimal import Decimal
import html
import io
from math import ceil
from pathlib import Path
import re
from typing import Any
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import ahora_madrid, obtener_configuracion
from app.models.boveda import ArchivoBoveda
from app.models.tipos import normalizar_decimal_str
from app.services.boveda_documental import archivar_bytes_en_boveda

_PATRON_FECHA_STR = re.compile(r"\b(20(?:1[7-9]|2[0-9]|3[0-5])-\d{2}-\d{2})\b")


def _formatear_celda(valor: Any) -> str:
    """Convierte el valor de una celda Excel a cadena legible sin notación científica."""
    if valor is None:
        return ""
    if isinstance(valor, bool):
        return "Sí" if valor else "No"
    if isinstance(valor, datetime):
        return valor.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(valor, date):
        return valor.strftime("%Y-%m-%d")
    if isinstance(valor, int):
        return str(valor)
    if isinstance(valor, Decimal):
        return normalizar_decimal_str(valor)
    if isinstance(valor, float):
        try:
            return normalizar_decimal_str(Decimal(str(valor)))
        except Exception:
            return str(valor)
    return str(valor).strip()


def _extraer_fechas_fila(celdas: list[str]) -> list[str]:
    fechas: list[str] = []
    for txt in celdas:
        if not txt:
            continue
        m = _PATRON_FECHA_STR.search(txt)
        if m:
            fechas.append(m.group(1))
    return fechas


def analizar_excel_datos_personales(contenido: bytes, nombre_archivo: str) -> dict[str, Any]:
    """Analiza todas las pestañas de un Excel (.xlsx) devolviendo estructura y filas normalizadas."""
    if not contenido:
        raise ValueError("El archivo Excel recibido está vacío.")

    try:
        wb = load_workbook(io.BytesIO(contenido), read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, OSError, KeyError) as exc:
        raise ValueError(
            f"No se pudo abrir '{nombre_archivo}' como Excel (.xlsx) válido: {exc}"
        ) from exc

    hojas: list[dict[str, Any]] = []
    fechas_globales: list[str] = []
    total_registros_global = 0

    try:
        for nombre_hoja in wb.sheetnames:
            ws = wb[nombre_hoja]
            filas_crudas: list[list[str]] = []
            for row in ws.iter_rows(values_only=True):
                convertida = [_formatear_celda(c) for c in row]
                # Recortar celdas vacías al final para evitar columnas fantasma
                while convertida and convertida[-1] == "":
                    convertida.pop()
                if any(celda != "" for celda in convertida):
                    filas_crudas.append(convertida)

            if not filas_crudas:
                hojas.append(
                    {
                        "nombre": nombre_hoja,
                        "cabeceras": [],
                        "filas": [],
                        "total_registros": 0,
                        "total_columnas": 0,
                        "fecha_desde": None,
                        "fecha_hasta": None,
                    }
                )
                continue

            max_cols = max(len(f) for f in filas_crudas)
            primera = filas_crudas[0]
            cabeceras = [
                (primera[i] if i < len(primera) and primera[i] else f"Columna {i + 1}")
                for i in range(max_cols)
            ]

            datos = filas_crudas[1:] if len(filas_crudas) > 1 else []
            filas_norm: list[list[str]] = []
            fechas_hoja: list[str] = []
            for fila in datos:
                ajustada = [(fila[i] if i < len(fila) else "") for i in range(max_cols)]
                filas_norm.append(ajustada)
                fechas_fila = _extraer_fechas_fila(ajustada)
                if fechas_fila:
                    fechas_hoja.extend(fechas_fila)
                    fechas_globales.extend(fechas_fila)

            f_desde = min(fechas_hoja) if fechas_hoja else None
            f_hasta = max(fechas_hoja) if fechas_hoja else None
            total_reg = len(filas_norm)
            total_registros_global += total_reg

            hojas.append(
                {
                    "nombre": nombre_hoja,
                    "cabeceras": cabeceras,
                    "filas": filas_norm,
                    "total_registros": total_reg,
                    "total_columnas": max_cols,
                    "fecha_desde": f_desde,
                    "fecha_hasta": f_hasta,
                }
            )
    finally:
        wb.close()

    return {
        "nombre_archivo": nombre_archivo,
        "total_hojas": len(hojas),
        "total_registros": total_registros_global,
        "rango_desde": min(fechas_globales) if fechas_globales else None,
        "rango_hasta": max(fechas_globales) if fechas_globales else None,
        "hojas": hojas,
    }


def importar_excel_datos_personales(
    db: Session,
    contenido: bytes,
    nombre_archivo: str,
) -> tuple[ArchivoBoveda, bool, dict[str, Any]]:
    """Valida, analiza y custodia el Excel de Datos Personales con SHA-256."""
    analisis = analizar_excel_datos_personales(contenido, nombre_archivo)
    archivo, es_nuevo = archivar_bytes_en_boveda(
        db=db,
        contenido=contenido,
        nombre_archivo=nombre_archivo,
        tipo_origen="EXCEL_DATOS_PERSONALES",
        subcarpeta="datos_personales",
        rango_desde_utc=analisis["rango_desde"],
        rango_hasta_utc=analisis["rango_hasta"],
        registros_detectados=int(analisis["total_registros"]),
    )
    db.commit()
    db.refresh(archivo)
    return archivo, es_nuevo, analisis


def _obtener_archivos_datos_personales(db: Session) -> list[ArchivoBoveda]:
    return list(
        db.scalars(
            select(ArchivoBoveda)
            .where(ArchivoBoveda.tipo_origen == "EXCEL_DATOS_PERSONALES")
            .order_by(ArchivoBoveda.id.desc())
        ).all()
    )


def construir_contexto_datos_personales(
    db: Session,
    archivo_id: int | None = None,
    hoja: str | None = None,
    q: str | None = None,
    pagina: int = 1,
    tamano: int = 10,
) -> dict[str, Any]:
    """Prepara contexto completo y paginado para la vista y fragmento HTMX de Datos Personales."""
    archivos = _obtener_archivos_datos_personales(db)
    if not archivos:
        return {
            "tiene_archivo": False,
            "archivos_dp": [],
            "archivo_activo": None,
            "analisis": None,
            "hoja_seleccionada": "_resumen",
            "hoja_activa": None,
            "q": "",
            "filas_pagina": [],
            "total_filas_filtradas": 0,
            "pagina": 1,
            "total_paginas": 1,
            "tamano": tamano,
        }

    cfg = obtener_configuracion()
    archivo_activo = next((a for a in archivos if archivo_id is not None and a.id == archivo_id), archivos[0])
    ruta_excel: Path = cfg.RUTA_BOVEDA / archivo_activo.ruta_relativa
    if not ruta_excel.exists():
        return {
            "tiene_archivo": False,
            "archivos_dp": archivos,
            "archivo_activo": archivo_activo,
            "error_carga": f"No se encontró en bóveda el archivo '{archivo_activo.nombre_archivo}'.",
            "analisis": None,
            "hoja_seleccionada": "_resumen",
            "hoja_activa": None,
            "q": "",
            "filas_pagina": [],
            "total_filas_filtradas": 0,
            "pagina": 1,
            "total_paginas": 1,
            "tamano": tamano,
        }

    analisis = analizar_excel_datos_personales(ruta_excel.read_bytes(), archivo_activo.nombre_archivo)
    nombres_hojas = [h["nombre"] for h in analisis["hojas"]]
    hoja_sel = hoja if (hoja == "_resumen" or hoja in nombres_hojas) else "_resumen"

    q_limpia = (q or "").strip()
    hoja_activa: dict[str, Any] | None = None
    filas_pagina: list[list[str]] = []
    total_filtradas = 0
    pagina_ok = 1
    total_paginas = 1

    if hoja_sel != "_resumen":
        hoja_activa = next((h for h in analisis["hojas"] if h["nombre"] == hoja_sel), None)
        if hoja_activa is not None:
            filas_src = hoja_activa["filas"]
            if q_limpia:
                patron = q_limpia.lower()
                filas_src = [f for f in filas_src if any(patron in c.lower() for c in f)]
            total_filtradas = len(filas_src)
            total_paginas = max(ceil(total_filtradas / tamano), 1)
            pagina_ok = min(max(pagina, 1), total_paginas)
            inicio = (pagina_ok - 1) * tamano
            filas_pagina = filas_src[inicio : inicio + tamano]

    return {
        "tiene_archivo": True,
        "archivos_dp": archivos,
        "archivo_activo": archivo_activo,
        "analisis": analisis,
        "hoja_seleccionada": hoja_sel,
        "hoja_activa": hoja_activa,
        "q": q_limpia,
        "filas_pagina": filas_pagina,
        "total_filas_filtradas": total_filtradas,
        "pagina": pagina_ok,
        "total_paginas": total_paginas,
        "tamano": tamano,
    }


def generar_html_informe_datos_personales(
    db: Session,
    archivo_id: int | None = None,
    max_filas_por_hoja: int = 100,
) -> tuple[str, str]:
    """Genera un informe HTML simplificado e imprimible del Excel de Datos Personales."""
    ctx = construir_contexto_datos_personales(db, archivo_id=archivo_id, hoja="_resumen")
    if not ctx["tiene_archivo"] or ctx["analisis"] is None or ctx["archivo_activo"] is None:
        raise ValueError("No hay ningún Excel de Datos Personales cargado en la bóveda.")

    analisis = ctx["analisis"]
    arq: ArchivoBoveda = ctx["archivo_activo"]
    fecha_gen = ahora_madrid().strftime("%d/%m/%Y %H:%M")

    filas_resumen = "\n".join(
        f"<tr>"
        f"<td><strong>{html.escape(h['nombre'])}</strong></td>"
        f"<td style='text-align:right'>{h['total_registros']}</td>"
        f"<td style='text-align:right'>{h['total_columnas']}</td>"
        f"<td>{html.escape((h['fecha_desde'] or '—') + (' → ' + h['fecha_hasta'] if h['fecha_hasta'] and h['fecha_hasta'] != h['fecha_desde'] else ''))}</td>"
        f"<td>{html.escape(', '.join(h['cabeceras'][:6]))}{'…' if len(h['cabeceras']) > 6 else ''}</td>"
        f"</tr>"
        for h in analisis["hojas"]
    )

    bloques_hojas: list[str] = []
    for h in analisis["hojas"]:
        ths = "".join(f"<th>{html.escape(col)}</th>" for col in h["cabeceras"][:10])
        muestra = h["filas"][:max_filas_por_hoja]
        trs = "\n".join(
            "<tr>" + "".join(f"<td>{html.escape(val)}</td>" for val in fila[:10]) + "</tr>"
            for fila in muestra
        )
        nota_recorte = (
            f"<p class='nota'>Mostrando {len(muestra)} de {h['total_registros']} registros.</p>"
            if h["total_registros"] > max_filas_por_hoja
            else ""
        )
        tabla_html = (
            f"<table><thead><tr>{ths}</tr></thead><tbody>{trs}</tbody></table>"
            if h["cabeceras"] and h["filas"]
            else "<p class='nota'>Pestaña sin filas de datos.</p>"
        )
        bloques_hojas.append(
            f"<section class='bloque'>"
            f"<h2>{html.escape(h['nombre'])} <span>({h['total_registros']} registros)</span></h2>"
            f"{tabla_html}{nota_recorte}"
            f"</section>"
        )

    html_doc = f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8" />
<title>Informe Simplificado Datos Personales — {html.escape(arq.nombre_archivo)}</title>
<style>
  body {{ font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; background:#171A1F; color:#F0F2F5; margin:0; padding:32px; line-height:1.5; }}
  .wrap {{ max-width:1280px; margin:0 auto; }}
  h1 {{ margin:0 0 6px; font-size:26px; }}
  h2 {{ margin:0 0 12px; font-size:18px; color:#F2CC7D; }}
  h2 span {{ color:#ADB6C2; font-weight:500; font-size:15px; }}
  .meta {{ color:#ADB6C2; font-size:14px; margin-bottom:24px; }}
  .bloque {{ background:#20252C; border:1px solid rgba(255,255,255,.12); border-radius:12px; padding:18px 20px; margin-bottom:20px; }}
  table {{ width:100%; border-collapse:collapse; font-size:14px; background:#1A1D23; border-radius:8px; overflow:hidden; }}
  th, td {{ padding:8px 10px; border-bottom:1px solid rgba(255,255,255,.08); text-align:left; }}
  th {{ color:#ADB6C2; font-weight:600; background:#252B34; }}
  .nota {{ color:#ADB6C2; font-size:13px; margin:10px 0 0; }}
  @media print {{ body {{ background:#fff; color:#111; }} .bloque {{ background:#fff; border-color:#ccc; }} table {{ background:#fff; }} th {{ background:#f3f4f6; color:#111; }} td {{ border-color:#e5e7eb; }} h2 {{ color:#111; }} }}
</style>
</head>
<body>
<div class="wrap">
  <h1>Informe Simplificado · Datos Personales Binance</h1>
  <div class="meta">
    Archivo: <strong>{html.escape(arq.nombre_archivo)}</strong> · SHA-256: <code>{arq.sha256[:16]}…</code> ·
    Pestañas: <strong>{analisis['total_hojas']}</strong> · Registros totales: <strong>{analisis['total_registros']}</strong> ·
    Generado: {fecha_gen}
  </div>
  <section class="bloque">
    <h2>Resumen por Pestañas</h2>
    <table>
      <thead><tr><th>Pestaña</th><th style="text-align:right">Registros</th><th style="text-align:right">Columnas</th><th>Rango Fechas</th><th>Campos Principales</th></tr></thead>
      <tbody>{filas_resumen}</tbody>
    </table>
  </section>
  {"".join(bloques_hojas)}
</div>
</body>
</html>"""
    nombre_limpio = Path(arq.nombre_archivo).stem.replace(" ", "_")
    return nombre_limpio, html_doc
