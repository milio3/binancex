"""Endpoints REST v1, fragmentos HTMX y exportación para Entradas y Salidas."""

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.core.config import parsear_anio_opcional
from app.core.database import get_db
from app.core.logging_config import obtener_logger
from app.models.transacciones import TransaccionUnificada
from app.schemas.flujos import PaginaFlujos
from app.services.flujos_cuenta import (
    consultar_flujos_cuenta,
    generar_csv_flujos_bytes,
    generar_excel_flujos_bytes,
    obtener_flujo_por_id,
)
from app.services.motor_fiscal_fifo import recalcular_fiscal_fifo

router = APIRouter(prefix="/api/v1/flujos", tags=["Entradas y Salidas"])
templates = Jinja2Templates(directory="app/web/templates")
logger = obtener_logger("binancex")


@router.get("", response_model=PaginaFlujos)
def listar_flujos_cuenta(
    sentido: str = Query(default="TODAS"),
    anio: str | None = Query(default=None),
    alcance: str = Query(default="EXTERNO"),
    canal: str = Query(default=""),
    moneda: str = Query(default=""),
    red: str = Query(default=""),
    q: str = Query(default=""),
    pagina: int = Query(default=1, ge=1),
    tamano: int = Query(default=25, ge=1, le=200),
    db: Session = Depends(get_db),
) -> PaginaFlujos:
    """Devuelve las entradas y salidas filtradas y paginadas junto con sus KPIs."""
    anio_int = parsear_anio_opcional(anio)
    res = consultar_flujos_cuenta(
        db=db,
        sentido=sentido,
        anio=anio_int,
        alcance=alcance,
        canal=canal,
        moneda=moneda,
        red=red,
        q=q,
        pagina=pagina,
        tamano=tamano,
    )
    return PaginaFlujos(
        total=res["total"],
        pagina=res["pagina"],
        tamano_pagina=res["tamano"],
        total_paginas=res["total_paginas"],
        kpis=res["kpis"],
        redes_disponibles=res["redes_disponibles"],
        items=res["items"],
    )


@router.get("/tabla", response_class=HTMLResponse)
def fragmento_panel_flujos(
    request: Request,
    sentido: str = Query(default="TODAS"),
    anio: str | None = Query(default=None),
    alcance: str = Query(default="EXTERNO"),
    canal: str = Query(default=""),
    moneda: str = Query(default=""),
    red: str = Query(default=""),
    q: str = Query(default=""),
    pagina: int = Query(default=1, ge=1),
    tamano: int = Query(default=25, ge=1, le=200),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Fragmento HTMX con KPIs comparativos, contadores de sub-pestaña y tabla paginada."""
    anio_int = parsear_anio_opcional(anio)
    ctx = consultar_flujos_cuenta(
        db=db,
        sentido=sentido,
        anio=anio_int,
        alcance=alcance,
        canal=canal,
        moneda=moneda,
        red=red,
        q=q,
        pagina=pagina,
        tamano=tamano,
    )
    return templates.TemplateResponse(
        request=request,
        name="fragments/panel_flujos.html",
        context=ctx,
    )


@router.get("/exportar/{formato}")
def exportar_flujos(
    formato: str,
    sentido: str = Query(default="TODAS"),
    anio: str | None = Query(default=None),
    alcance: str = Query(default="EXTERNO"),
    canal: str = Query(default=""),
    moneda: str = Query(default=""),
    red: str = Query(default=""),
    q: str = Query(default=""),
    db: Session = Depends(get_db),
) -> Response:
    """Descarga en CSV o Excel (.xlsx) el conjunto filtrado de Entradas y Salidas."""
    anio_int = parsear_anio_opcional(anio)
    res = consultar_flujos_cuenta(
        db=db,
        sentido=sentido,
        anio=anio_int,
        alcance=alcance,
        canal=canal,
        moneda=moneda,
        red=red,
        q=q,
        pagina=1,
        tamano=50_000,
    )
    items = res["todos_filtrados"]
    fmt = formato.lower().strip()
    sufijo_sentido = res["sentido"].lower()
    sufijo_anio = str(anio_int) if anio_int else "completo"

    if fmt == "csv":
        contenido = generar_csv_flujos_bytes(items)
        return Response(
            content=contenido,
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="binancex_flujos_{sufijo_sentido}_{sufijo_anio}.csv"'
            },
        )
    if fmt == "xlsx":
        contenido = generar_excel_flujos_bytes(items)
        return Response(
            content=contenido,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": f'attachment; filename="binancex_flujos_{sufijo_sentido}_{sufijo_anio}.xlsx"'
            },
        )
    raise HTTPException(status_code=400, detail="Formato no válido. Usa csv o xlsx.")


@router.post("/{tx_id}/alternar-traspaso")
def alternar_traspaso_desde_flujos(
    tx_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    """Alterna un retiro cripto entre Traspaso Propio y Pago a Tercero desde Entradas y Salidas."""
    tx = db.get(TransaccionUnificada, tx_id)
    if tx is None:
        raise HTTPException(status_code=404, detail="Transacción no encontrada")

    tx.es_traspaso_propio = not tx.es_traspaso_propio
    logger.info(
        "[FLUJOS] Transacción #%d marcada como %s; recalculando colas FIFO...",
        tx.id,
        "traspaso a cartera propia" if tx.es_traspaso_propio else "disposición gravable",
    )
    db.commit()
    recalcular_fiscal_fifo(db)

    if "HX-Request" in request.headers:
        flujo = obtener_flujo_por_id(db, tx_id)
        if flujo is None:
            raise HTTPException(status_code=404, detail="Flujo no encontrado")
        return templates.TemplateResponse(
            request=request,
            name="fragments/fila_flujo.html",
            context={"it": flujo},
        )
    return JSONResponse({"id": tx.id, "es_traspaso_propio": tx.es_traspaso_propio})


@router.post("/{tx_id}/nota")
def guardar_nota_flujo(
    tx_id: int,
    request: Request,
    nota: str = Form(default=""),
    db: Session = Depends(get_db),
):
    """Guarda o elimina una nota manual sobre una operación de entrada/salida."""
    tx = db.get(TransaccionUnificada, tx_id)
    if tx is None:
        raise HTTPException(status_code=404, detail="Transacción no encontrada")

    nota_limpia = nota.strip()
    tx.notas = nota_limpia or None
    logger.info("[FLUJOS] Nota %s en transacción #%d", "actualizada" if tx.notas else "eliminada", tx.id)
    db.commit()

    if "HX-Request" in request.headers:
        flujo = obtener_flujo_por_id(db, tx_id)
        if flujo is None:
            raise HTTPException(status_code=404, detail="Flujo no encontrado")
        return templates.TemplateResponse(
            request=request,
            name="fragments/fila_flujo.html",
            context={"it": flujo},
        )
    return JSONResponse({"id": tx.id, "notas": tx.notas})
