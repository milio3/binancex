"""Endpoints de auditoría de saldos, lotes vivos FIFO y verificación SHA-256."""

from math import ceil
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db, verificar_integridad_sqlite
from app.models.fiscal import LoteFifo, ResumenCuadreActivo, TransmisionFifo
from app.models.transacciones import ApunteCsvMayor, TransaccionUnificada
from app.schemas.fiscal import CuadreActivoOut, LoteFifoOut
from app.services.boveda_documental import verificar_integridad_boveda
from app.services.reconciliador import diagnosticar_descuadre

router = APIRouter(prefix="/api/v1/auditoria", tags=["Auditoría"])
templates = Jinja2Templates(directory="app/web/templates")


def consultar_cuadres_paginados(
    db: Session,
    estado: str | None = None,
    moneda: str | None = None,
    pagina: int = 1,
    tamano: int = 8,
) -> dict[str, Any]:
    stmt = select(ResumenCuadreActivo)
    stmt_cnt = select(func.count(ResumenCuadreActivo.id))
    if estado and estado.strip():
        stmt = stmt.where(ResumenCuadreActivo.estado == estado.strip().upper())
        stmt_cnt = stmt_cnt.where(ResumenCuadreActivo.estado == estado.strip().upper())
    if moneda and moneda.strip():
        m = f"%{moneda.strip().upper()}%"
        stmt = stmt.where(ResumenCuadreActivo.moneda.ilike(m))
        stmt_cnt = stmt_cnt.where(ResumenCuadreActivo.moneda.ilike(m))

    total = int(db.scalar(stmt_cnt) or 0)
    total_paginas = max(ceil(total / tamano), 1)
    pagina_ok = min(pagina, total_paginas)
    items = db.scalars(
        stmt.order_by(ResumenCuadreActivo.estado.asc(), ResumenCuadreActivo.moneda.asc())
        .offset((pagina_ok - 1) * tamano)
        .limit(tamano)
    ).all()
    tiene_csv = int(db.scalar(select(func.count(ApunteCsvMayor.id))) or 0) > 0
    cuadres_enriquecidos = [
        {
            "moneda": item.moneda,
            "saldo_api": item.saldo_api,
            "saldo_csv_neto": item.saldo_csv_neto,
            "saldo_libro_maestro": item.saldo_libro_maestro,
            "diferencia": item.diferencia,
            "estado": item.estado,
            "motivo": diagnosticar_descuadre(item, tiene_csv=tiene_csv)["motivo"],
        }
        for item in items
    ]
    return {
        "cuadres": cuadres_enriquecidos,
        "total": total,
        "pagina": pagina_ok,
        "tamano": tamano,
        "total_paginas": total_paginas,
        "estado": (estado or "").strip().upper(),
        "moneda": (moneda or "").strip().upper(),
    }


def consultar_lotes_paginados(
    db: Session,
    moneda: str | None = None,
    pagina: int = 1,
    tamano: int = 8,
) -> dict[str, Any]:
    stmt = select(LoteFifo).where(LoteFifo.cantidad_disponible > 0)
    stmt_cnt = select(func.count(LoteFifo.id)).where(LoteFifo.cantidad_disponible > 0)
    if moneda and moneda.strip():
        m = f"%{moneda.strip().upper()}%"
        stmt = stmt.where(LoteFifo.moneda.ilike(m))
        stmt_cnt = stmt_cnt.where(LoteFifo.moneda.ilike(m))

    total = int(db.scalar(stmt_cnt) or 0)
    total_paginas = max(ceil(total / tamano), 1)
    pagina_ok = min(pagina, total_paginas)
    items = db.scalars(
        stmt.order_by(LoteFifo.moneda.asc(), LoteFifo.fecha_adquisicion_utc.asc())
        .offset((pagina_ok - 1) * tamano)
        .limit(tamano)
    ).all()
    return {
        "lotes": list(items),
        "total": total,
        "pagina": pagina_ok,
        "tamano": tamano,
        "total_paginas": total_paginas,
        "moneda": (moneda or "").strip().upper(),
    }


def consultar_huecos_paginados(
    db: Session,
    moneda: str | None = None,
    pagina: int = 1,
    tamano: int = 10,
) -> dict[str, Any]:
    """Lista paginada de transmisiones que registraron hueco FIFO por falta de lote previo."""
    base = (
        select(TransmisionFifo, TransaccionUnificada)
        .join(TransaccionUnificada, TransmisionFifo.transaccion_id == TransaccionUnificada.id)
        .where(TransmisionFifo.es_hueco_fifo.is_(True))
    )
    cnt = select(func.count(TransmisionFifo.id)).where(TransmisionFifo.es_hueco_fifo.is_(True))
    if moneda and moneda.strip():
        m = f"%{moneda.strip().upper()}%"
        base = base.where(TransmisionFifo.moneda.ilike(m))
        cnt = cnt.where(TransmisionFifo.moneda.ilike(m))

    total = int(db.scalar(cnt) or 0)
    total_paginas = max(ceil(total / tamano), 1)
    pagina_ok = min(max(pagina, 1), total_paginas)
    filas = db.execute(
        base.order_by(TransmisionFifo.fecha_transmision_utc.desc(), TransmisionFifo.id.desc())
        .offset((pagina_ok - 1) * tamano)
        .limit(tamano)
    ).all()

    huecos = [
        {
            "id": tr.id,
            "tx_id": tx.id,
            "anio": tr.anio_fiscal,
            "fecha": tx.fecha_madrid[:16].replace("T", " "),
            "moneda": tr.moneda,
            "tipo_evento": tx.tipo_evento,
            "categoria": tx.categoria_origen,
            "rol": tr.rol,
            "cantidad": tr.cantidad_consumida,
            "valor_eur": tr.valor_transmision_eur,
        }
        for tr, tx in filas
    ]
    return {
        "huecos": huecos,
        "total": total,
        "pagina": pagina_ok,
        "tamano": tamano,
        "total_paginas": total_paginas,
        "moneda": (moneda or "").strip().upper(),
    }


@router.get("/cuadres-tabla", response_class=HTMLResponse)
def fragmento_cuadres_tabla(
    request: Request,
    estado: str | None = Query(default=None),
    moneda: str | None = Query(default=None),
    pagina: int = Query(default=1, ge=1),
    tamano: int = Query(default=8, ge=1, le=100),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    ctx = consultar_cuadres_paginados(db, estado=estado, moneda=moneda, pagina=pagina, tamano=tamano)
    return templates.TemplateResponse(
        request=request,
        name="fragments/tabla_cuadres.html",
        context=ctx,
    )


@router.get("/lotes-tabla", response_class=HTMLResponse)
def fragmento_lotes_tabla(
    request: Request,
    moneda: str | None = Query(default=None),
    pagina: int = Query(default=1, ge=1),
    tamano: int = Query(default=8, ge=1, le=100),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    ctx = consultar_lotes_paginados(db, moneda=moneda, pagina=pagina, tamano=tamano)
    return templates.TemplateResponse(
        request=request,
        name="fragments/tabla_lotes.html",
        context=ctx,
    )


@router.get("/huecos-tabla", response_class=HTMLResponse)
def fragmento_huecos_tabla(
    request: Request,
    moneda: str | None = Query(default=None),
    pagina: int = Query(default=1, ge=1),
    tamano: int = Query(default=10, ge=1, le=100),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    ctx = consultar_huecos_paginados(db, moneda=moneda, pagina=pagina, tamano=tamano)
    return templates.TemplateResponse(
        request=request,
        name="fragments/tabla_huecos.html",
        context=ctx,
    )


@router.get("/cuadre")
def obtener_cuadre_y_lotes_vivos(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Retorna la comparativa matemática de saldos y los lotes FIFO vivos post-Binance."""
    cuadres = db.scalars(
        select(ResumenCuadreActivo).order_by(ResumenCuadreActivo.moneda.asc())
    ).all()
    lotes = db.scalars(
        select(LoteFifo)
        .where(LoteFifo.cantidad_disponible > 0)
        .order_by(LoteFifo.moneda.asc(), LoteFifo.fecha_adquisicion_utc.asc())
    ).all()
    return {
        "cuadres": [CuadreActivoOut.model_validate(c) for c in cuadres],
        "lotes_vivos": [LoteFifoOut.model_validate(l) for l in lotes],
    }


@router.get("/boveda")
def verificar_boveda_y_bd(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Ejecuta verificación criptográfica SHA-256 de archivos crudos y PRAGMA integrity_check."""
    return {
        "sqlite": verificar_integridad_sqlite(db),
        "boveda": verificar_integridad_boveda(db),
    }
