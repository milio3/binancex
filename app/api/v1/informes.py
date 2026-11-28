"""Endpoints de resumen fiscal AEAT, gráficas analíticas y descarga de informes."""

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.core.config import parsear_anio_opcional
from app.core.database import get_db
from app.core.logging_config import obtener_logger
from app.schemas.fiscal import ResumenFiscalAnual
from app.services.cotizador_eur import sincronizar_cierres_mensuales_eur
from app.services.exportador_informes import (
    generar_csv_zip_bytes,
    generar_excel_bytes,
    generar_html_imprimible,
)
from app.services.motor_fiscal_fifo import (
    obtener_balance_mensual,
    obtener_datos_analiticos,
    obtener_resumen_fiscal_anual,
)

router = APIRouter(prefix="/api/v1/informes", tags=["Informes"])
templates = Jinja2Templates(directory="app/web/templates")
logger = obtener_logger("binancex")


@router.get("/resumen", response_model=ResumenFiscalAnual)
def obtener_resumen_fiscal(
    anio: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> ResumenFiscalAnual:
    """Devuelve las métricas fiscales AEAT consolidadas para el año indicado o histórico."""
    anio_int = parsear_anio_opcional(anio)
    datos = obtener_resumen_fiscal_anual(db, anio=anio_int)
    return ResumenFiscalAnual(**datos)


@router.get("/graficas", response_class=HTMLResponse)
def fragmento_panel_graficas(
    request: Request,
    anio: str | None = Query(default=None),
    moneda: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Devuelve el fragmento HTMX con KPIs y gráficas SVG filtradas por año y moneda."""
    anio_int = parsear_anio_opcional(anio)
    analitica = obtener_datos_analiticos(db, anio=anio_int, moneda=moneda)
    return templates.TemplateResponse(
        request=request,
        name="fragments/panel_graficas.html",
        context={
            "analitica": analitica,
            "anio_seleccionado": anio_int,
            "moneda_seleccionada": (moneda or "").strip().upper(),
        },
    )


@router.get("/balance-mensual", response_class=HTMLResponse)
def fragmento_panel_balance(
    request: Request,
    anio: str | None = Query(default=None),
    divisa: str = Query(default="EUR"),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Devuelve el fragmento HTMX con el balance acumulado mensual/anual en EUR o USD."""
    anio_int = parsear_anio_opcional(anio)
    div = "USD" if (divisa or "").strip().upper() == "USD" else "EUR"
    balance = obtener_balance_mensual(db, anio=anio_int, divisa=div)
    return templates.TemplateResponse(
        request=request,
        name="fragments/panel_balance.html",
        context={
            "balance": balance,
            "anio_seleccionado": anio_int,
            "divisa_seleccionada": div,
        },
    )


@router.post("/actualizar-cierres", response_class=HTMLResponse)
def actualizar_cierres_mensuales(
    request: Request,
    anio: str | None = Form(default=None),
    divisa: str = Form(default="EUR"),
    sin_red: bool = Form(default=False),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Descarga velas mensuales 1M y tipos BCE para valorar cada mes al precio de cierre."""
    sincronizar_cierres_mensuales_eur(db, permitir_red=not sin_red)
    anio_int = parsear_anio_opcional(anio)
    div = "USD" if (divisa or "").strip().upper() == "USD" else "EUR"
    balance = obtener_balance_mensual(db, anio=anio_int, divisa=div)
    return templates.TemplateResponse(
        request=request,
        name="fragments/panel_balance.html",
        context={
            "balance": balance,
            "anio_seleccionado": anio_int,
            "divisa_seleccionada": div,
        },
    )


@router.get("/descargar/{formato}")
def descargar_informes(
    formato: str,
    anio: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> Response:
    """Descarga la suite completa de 10 informes en XLSX, CSV-ZIP o HTML imprimible."""
    anio_int = parsear_anio_opcional(anio)
    sufijo = str(anio_int) if anio_int else "completo"
    fmt = formato.lower().strip()
    if fmt in {"xlsx", "csv-zip", "html"}:
        logger.info("[INFORMES] Generando informe %s (ejercicio: %s)...", fmt.upper(), sufijo)

    if fmt == "xlsx":
        contenido = generar_excel_bytes(db, anio=anio_int)
        return Response(
            content=contenido,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="binancex_informes_{sufijo}.xlsx"'},
        )

    if fmt == "csv-zip":
        contenido = generar_csv_zip_bytes(db, anio=anio_int)
        return Response(
            content=contenido,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="binancex_csv_{sufijo}.zip"'},
        )

    if fmt == "html":
        html_str = generar_html_imprimible(db, anio=anio_int)
        return HTMLResponse(
            content=html_str,
            headers={"Content-Disposition": f'inline; filename="binancex_resumen_{sufijo}.html"'},
        )

    raise HTTPException(status_code=400, detail="Formato no válido. Usa xlsx, csv-zip o html.")
