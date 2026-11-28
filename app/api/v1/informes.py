"""Endpoints de resumen fiscal AEAT y descarga de los 10 informes en XLSX/CSV/HTML."""

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.schemas.fiscal import ResumenFiscalAnual
from app.services.exportador_informes import (
    generar_csv_zip_bytes,
    generar_excel_bytes,
    generar_html_imprimible,
)
from app.services.motor_fiscal_fifo import obtener_resumen_fiscal_anual

router = APIRouter(prefix="/api/v1/informes", tags=["Informes"])


@router.get("/resumen", response_model=ResumenFiscalAnual)
def obtener_resumen_fiscal(
    anio: int | None = Query(default=None),
    db: Session = Depends(get_db),
) -> ResumenFiscalAnual:
    """Devuelve las métricas fiscales AEAT consolidadas para el año indicado o histórico."""
    datos = obtener_resumen_fiscal_anual(db, anio=anio)
    return ResumenFiscalAnual(**datos)


@router.get("/descargar/{formato}")
def descargar_informes(
    formato: str,
    anio: int | None = Query(default=None),
    db: Session = Depends(get_db),
) -> Response:
    """Descarga la suite completa de 10 informes en XLSX, CSV-ZIP o HTML imprimible."""
    sufijo = str(anio) if anio else "completo"
    fmt = formato.lower().strip()

    if fmt == "xlsx":
        contenido = generar_excel_bytes(db, anio=anio)
        return Response(
            content=contenido,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="binancex_informes_{sufijo}.xlsx"'},
        )

    if fmt == "csv-zip":
        contenido = generar_csv_zip_bytes(db, anio=anio)
        return Response(
            content=contenido,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="binancex_csv_{sufijo}.zip"'},
        )

    if fmt == "html":
        html_str = generar_html_imprimible(db, anio=anio)
        return HTMLResponse(
            content=html_str,
            headers={"Content-Disposition": f'inline; filename="binancex_resumen_{sufijo}.html"'},
        )

    raise HTTPException(status_code=400, detail="Formato no válido. Usa xlsx, csv-zip o html.")
