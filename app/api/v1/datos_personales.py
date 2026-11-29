"""Endpoints para subida, consulta por pestañas y exportación del Excel de Datos Personales."""

import html

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.logging_config import obtener_logger
from app.services.datos_personales import (
    construir_contexto_datos_personales,
    generar_html_informe_datos_personales,
    importar_excel_datos_personales,
)
from app.web.templating import templates

router = APIRouter(prefix="/api/v1/datos-personales", tags=["Datos Personales"])
logger = obtener_logger("binancex")


@router.post("/subir")
def subir_excel_datos_personales(
    request: Request,
    archivo: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    """Recibe el Excel multi-pestaña de Datos Personales, lo custodia con SHA-256 y devuelve el resumen."""
    nombre = archivo.filename or "datos_personales.xlsx"
    contenido = archivo.file.read()
    try:
        reg, es_nuevo, analisis = importar_excel_datos_personales(
            db=db,
            contenido=contenido,
            nombre_archivo=nombre,
        )
    except ValueError as exc:
        if "HX-Request" in request.headers:
            ctx = construir_contexto_datos_personales(db)
            ctx["mensaje_error"] = str(exc)
            return templates.TemplateResponse(
                request=request,
                name="fragments/panel_datos_personales.html",
                context=ctx,
            )
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    logger.info(
        "[DATOS_PERSONALES] Excel '%s' custodiado (%s): %d pestañas, %d registros.",
        nombre,
        "nuevo" if es_nuevo else "ya en bóveda",
        analisis["total_hojas"],
        analisis["total_registros"],
    )

    if "HX-Request" in request.headers:
        ctx = construir_contexto_datos_personales(db, archivo_id=reg.id, hoja="_resumen")
        ctx["mensaje_exito"] = (
            f"Archivo '{html.escape(reg.nombre_archivo)}' {'archivado en bóveda' if es_nuevo else 'ya custodiado'} "
            f"({analisis['total_hojas']} pestañas · {analisis['total_registros']} registros)."
        )
        return templates.TemplateResponse(
            request=request,
            name="fragments/panel_datos_personales.html",
            context=ctx,
            headers={"HX-Trigger": "bovedaActualizada"},
        )

    return JSONResponse(
        {
            "ok": True,
            "archivo_id": reg.id,
            "sha256": reg.sha256,
            "es_nuevo": es_nuevo,
            "total_hojas": analisis["total_hojas"],
            "total_registros": analisis["total_registros"],
        }
    )


@router.get("/panel", response_class=HTMLResponse)
def fragmento_panel_datos_personales(
    request: Request,
    archivo_id: int | None = Query(default=None),
    hoja: str | None = Query(default="_resumen"),
    q: str | None = Query(default=None),
    pagina: int = Query(default=1, ge=1),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Devuelve el fragmento HTMX paginado de Datos Personales para la pestaña seleccionada."""
    ctx = construir_contexto_datos_personales(
        db=db,
        archivo_id=archivo_id,
        hoja=hoja,
        q=q,
        pagina=pagina,
        tamano=10,
    )
    return templates.TemplateResponse(
        request=request,
        name="fragments/panel_datos_personales.html",
        context=ctx,
    )


@router.get("/descargar/html", response_class=HTMLResponse)
def descargar_informe_datos_personales_html(
    archivo_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Descarga el informe simplificado en formato HTML imprimible."""
    try:
        nombre, contenido_html = generar_html_informe_datos_personales(db, archivo_id=archivo_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return HTMLResponse(
        content=contenido_html,
        headers={"Content-Disposition": f'inline; filename="binancex_datos_personales_{nombre}.html"'},
    )
