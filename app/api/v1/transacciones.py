"""Endpoints de consulta, filtrado y edición de clasificación en el Libro Maestro."""

from math import ceil

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import parsear_anio_opcional
from app.core.database import get_db
from app.core.logging_config import obtener_logger
from app.models.transacciones import TransaccionUnificada
from app.schemas.transacciones import PaginaTransacciones, TransaccionOut
from app.services.motor_fiscal_fifo import recalcular_fiscal_fifo

router = APIRouter(prefix="/api/v1/transacciones", tags=["Transacciones"])
templates = Jinja2Templates(directory="app/web/templates")
logger = obtener_logger("binancex")


def _consultar_transacciones_filtradas(
    db: Session,
    anio: int | None,
    tipo: str | None,
    moneda: str | None,
    origen: str | None,
    q: str | None,
    pagina: int,
    tamano: int,
) -> tuple[int, list[TransaccionUnificada]]:
    stmt = select(TransaccionUnificada)
    stmt_count = select(func.count(TransaccionUnificada.id))

    filtros = []
    if anio is not None:
        filtros.append(TransaccionUnificada.anio_fiscal == anio)
    if tipo:
        filtros.append(TransaccionUnificada.tipo_evento == tipo)
    if moneda:
        m_up = moneda.strip().upper()
        filtros.append(
            or_(
                TransaccionUnificada.moneda_entrada == m_up,
                TransaccionUnificada.moneda_salida == m_up,
                TransaccionUnificada.moneda_comision == m_up,
            )
        )
    if origen:
        filtros.append(TransaccionUnificada.origen_dato == origen)
    if q:
        patron = f"%{q.strip()}%"
        filtros.append(
            or_(
                TransaccionUnificada.categoria_origen.ilike(patron),
                TransaccionUnificada.order_id.ilike(patron),
                TransaccionUnificada.tx_id_blockchain.ilike(patron),
                TransaccionUnificada.notas.ilike(patron),
            )
        )

    for f in filtros:
        stmt = stmt.where(f)
        stmt_count = stmt_count.where(f)

    total = int(db.scalar(stmt_count) or 0)
    offset = (pagina - 1) * tamano
    items = db.scalars(
        stmt.order_by(TransaccionUnificada.fecha_utc.desc(), TransaccionUnificada.id.desc())
        .offset(offset)
        .limit(tamano)
    ).all()
    return total, list(items)


@router.get("", response_model=PaginaTransacciones)
def listar_transacciones(
    anio: str | None = Query(default=None),
    tipo: str | None = Query(default=None),
    moneda: str | None = Query(default=None),
    origen: str | None = Query(default=None),
    q: str | None = Query(default=None),
    pagina: int = Query(default=1, ge=1),
    tamano: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> PaginaTransacciones:
    """Devuelve transacciones paginadas en JSON."""
    anio_int = parsear_anio_opcional(anio)
    total, items = _consultar_transacciones_filtradas(db, anio_int, tipo, moneda, origen, q, pagina, tamano)
    total_paginas = max(ceil(total / tamano), 1)
    return PaginaTransacciones(
        total=total,
        pagina=pagina,
        tamano_pagina=tamano,
        total_paginas=total_paginas,
        items=[TransaccionOut.model_validate(i) for i in items],
    )


@router.get("/tabla", response_class=HTMLResponse)
def fragmento_tabla_transacciones(
    request: Request,
    anio: str | None = Query(default=None),
    tipo: str | None = Query(default=None),
    moneda: str | None = Query(default=None),
    origen: str | None = Query(default=None),
    q: str | None = Query(default=None),
    pagina: int = Query(default=1, ge=1),
    tamano: int = Query(default=25, ge=1, le=200),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Fragmento HTML HTMX de la tabla paginada de transacciones."""
    anio_int = parsear_anio_opcional(anio)
    total, items = _consultar_transacciones_filtradas(db, anio_int, tipo, moneda, origen, q, pagina, tamano)
    total_paginas = max(ceil(total / tamano), 1)
    return templates.TemplateResponse(
        request=request,
        name="fragments/tabla_transacciones.html",
        context={
            "items": items,
            "total": total,
            "pagina": pagina,
            "tamano": tamano,
            "total_paginas": total_paginas,
            "anio": anio_int,
            "tipo": tipo or "",
            "moneda": moneda or "",
            "origen": origen or "",
            "q": q or "",
        },
    )


@router.post("/{tx_id}/alternar-traspaso")
def alternar_traspaso_propio(
    tx_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    """Cambia un retiro entre Traspaso a Cartera Propia y Disposición Gravable y recalcula FIFO."""
    tx = db.get(TransaccionUnificada, tx_id)
    if tx is None:
        raise HTTPException(status_code=404, detail="Transacción no encontrada")

    tx.es_traspaso_propio = not tx.es_traspaso_propio
    logger.info(
        "[FIFO] Transacción #%d marcada como %s; recalculando colas FIFO...",
        tx.id,
        "traspaso a cartera propia" if tx.es_traspaso_propio else "disposición gravable",
    )
    db.commit()
    recalcular_fiscal_fifo(db)

    if "HX-Request" in request.headers:
        return templates.TemplateResponse(
            request=request,
            name="fragments/fila_transaccion.html",
            context={"tx": tx},
        )
    return JSONResponse({"id": tx.id, "es_traspaso_propio": tx.es_traspaso_propio})
