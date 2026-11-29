"""Endpoints de resumen fiscal AEAT, gráficas analíticas y descarga de informes."""

from math import ceil
from typing import Any

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from app.core.config import parsear_anio_opcional
from app.core.database import get_db
from app.core.logging_config import obtener_logger
from app.schemas.fiscal import ResumenFiscalAnual
from app.services.cotizador_eur import sincronizar_cierres_mensuales_eur
from app.services.exportador_informes import (
    generar_csv_individual_bytes,
    generar_csv_zip_bytes,
    generar_excel_bytes,
    generar_html_imprimible,
    generar_html_individual,
)
from app.services.motor_fiscal_fifo import (
    obtener_balance_mensual,
    obtener_datos_analiticos,
    obtener_resumen_fiscal_anual,
)
from app.web.templating import templates

router = APIRouter(prefix="/api/v1/informes", tags=["Informes"])
logger = obtener_logger("binancex")


def paginar_coleccion(elementos: list[Any], pagina: int, tamano: int = 12) -> dict[str, Any]:
    """Recorta una colección en memoria devolviendo metadatos de paginación."""
    total = len(elementos)
    total_paginas = max(ceil(total / tamano), 1)
    pagina_ok = min(max(pagina, 1), total_paginas)
    inicio = (pagina_ok - 1) * tamano
    return {
        "registros": elementos[inicio : inicio + tamano],
        "total": total,
        "pagina": pagina_ok,
        "tamano": tamano,
        "total_paginas": total_paginas,
    }


def construir_contexto_balance_analitica(
    db: Session,
    anio: int | None = None,
    divisa: str = "EUR",
    moneda: str | None = None,
    tipo: str | None = None,
    solo_saldo: bool = False,
    pag_meses: int = 1,
    pag_activos: int = 1,
    pag_anual: int = 1,
    pag_fiat: int = 1,
) -> dict[str, Any]:
    """Prepara contexto unificado y paginado para Balance Mensual y Analítica Fiscal."""
    div = "USD" if (divisa or "").strip().upper() == "USD" else "EUR"
    mon_sel = (moneda or "").strip().upper()
    tipo_sel = (tipo or "").strip().upper()
    balance = obtener_balance_mensual(db, anio=anio, divisa=div)
    analitica = obtener_datos_analiticos(
        db,
        anio=anio,
        moneda=mon_sel,
        tipo=tipo_sel,
        solo_saldo=solo_saldo,
    )
    return {
        "balance": balance,
        "analitica": analitica,
        "anio_seleccionado": anio,
        "divisa_seleccionada": div,
        "moneda_seleccionada": mon_sel,
        "tipo_seleccionado": tipo_sel,
        "solo_saldo_seleccionado": solo_saldo,
        "p_meses": paginar_coleccion(balance["detalle_mensual"], pag_meses, tamano=12),
        "p_activos": paginar_coleccion(analitica["balances_activos"], pag_activos, tamano=9),
        "p_anual": paginar_coleccion(analitica["resumen_anual_monedas"], pag_anual, tamano=9),
        "p_fiat": paginar_coleccion(analitica["resumen_fiat"]["movimientos"], pag_fiat, tamano=8),
    }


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
    divisa: str = Query(default="EUR"),
    moneda: str | None = Query(default=None),
    tipo: str | None = Query(default=None),
    solo_saldo: bool = Query(default=False),
    pag_activos: int = Query(default=1, ge=1),
    pag_anual: int = Query(default=1, ge=1),
    pag_fiat: int = Query(default=1, ge=1),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Devuelve el fragmento HTMX con KPIs, gráficas SVG y tablas paginadas."""
    anio_int = parsear_anio_opcional(anio)
    ctx = construir_contexto_balance_analitica(
        db,
        anio=anio_int,
        divisa=divisa,
        moneda=moneda,
        tipo=tipo,
        solo_saldo=solo_saldo,
        pag_activos=pag_activos,
        pag_anual=pag_anual,
        pag_fiat=pag_fiat,
    )
    return templates.TemplateResponse(
        request=request,
        name="fragments/panel_graficas.html",
        context=ctx,
    )


@router.get("/balance-mensual", response_class=HTMLResponse)
def fragmento_panel_balance(
    request: Request,
    anio: str | None = Query(default=None),
    divisa: str = Query(default="EUR"),
    pag_meses: int = Query(default=1, ge=1),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Devuelve el fragmento HTMX con el balance acumulado mensual/anual paginado."""
    anio_int = parsear_anio_opcional(anio)
    ctx = construir_contexto_balance_analitica(
        db,
        anio=anio_int,
        divisa=divisa,
        pag_meses=pag_meses,
    )
    return templates.TemplateResponse(
        request=request,
        name="fragments/panel_balance.html",
        context=ctx,
    )


@router.get("/balance-analitica", response_class=HTMLResponse)
def fragmento_panel_balance_analitica(
    request: Request,
    anio: str | None = Query(default=None),
    divisa: str = Query(default="EUR"),
    moneda: str | None = Query(default=None),
    tipo: str | None = Query(default=None),
    solo_saldo: bool = Query(default=False),
    pag_meses: int = Query(default=1, ge=1),
    pag_activos: int = Query(default=1, ge=1),
    pag_anual: int = Query(default=1, ge=1),
    pag_fiat: int = Query(default=1, ge=1),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Devuelve el fragmento HTMX unificado con Balance Mensual + Informe Visual."""
    anio_int = parsear_anio_opcional(anio)
    ctx = construir_contexto_balance_analitica(
        db,
        anio=anio_int,
        divisa=divisa,
        moneda=moneda,
        tipo=tipo,
        solo_saldo=solo_saldo,
        pag_meses=pag_meses,
        pag_activos=pag_activos,
        pag_anual=pag_anual,
        pag_fiat=pag_fiat,
    )
    return templates.TemplateResponse(
        request=request,
        name="fragments/panel_balance_analitica.html",
        context=ctx,
    )


@router.get("/descargar/individual/{informe_id}/{formato}")
def descargar_informe_individual(
    informe_id: str,
    formato: str,
    anio: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> Response:
    """Descarga un único informe AEAT ('01'..'10') en HTML bonito o CSV UTF-8."""
    anio_int = parsear_anio_opcional(anio)
    sufijo = str(anio_int) if anio_int else "completo"
    fmt = formato.lower().strip()
    try:
        if fmt == "csv":
            clave, contenido = generar_csv_individual_bytes(db, informe_id=informe_id, anio=anio_int)
            return Response(
                content=contenido,
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="binancex_{clave}_{sufijo}.csv"'},
            )
        if fmt == "html":
            clave, html_str = generar_html_individual(db, informe_id=informe_id, anio=anio_int)
            return HTMLResponse(
                content=html_str,
                headers={"Content-Disposition": f'inline; filename="binancex_{clave}_{sufijo}.html"'},
            )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    raise HTTPException(status_code=400, detail="Formato no válido. Usa csv o html.")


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
    ctx = construir_contexto_balance_analitica(db, anio=anio_int, divisa=divisa)
    return templates.TemplateResponse(
        request=request,
        name="fragments/panel_balance.html",
        context=ctx,
    )


@router.get("/descargar/individual/{informe_id}/{formato}")
def descargar_informe_individual(
    informe_id: str,
    formato: str,
    anio: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> Response:
    """Descarga un único informe AEAT ('01'..'10') en HTML bonito o CSV UTF-8."""
    anio_int = parsear_anio_opcional(anio)
    sufijo = str(anio_int) if anio_int else "completo"
    fmt = formato.lower().strip()
    try:
        if fmt == "csv":
            clave, contenido = generar_csv_individual_bytes(db, informe_id=informe_id, anio=anio_int)
            return Response(
                content=contenido,
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="binancex_{clave}_{sufijo}.csv"'},
            )
        if fmt == "html":
            clave, html_str = generar_html_individual(db, informe_id=informe_id, anio=anio_int)
            return HTMLResponse(
                content=html_str,
                headers={"Content-Disposition": f'inline; filename="binancex_{clave}_{sufijo}.html"'},
            )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    raise HTTPException(status_code=400, detail="Formato no válido. Usa csv o html.")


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
