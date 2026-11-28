"""Controlador de vistas HTML Jinja2 en modo oscuro mate QHD 32"."""

from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.ingesta import construir_contexto_estado_sync
from app.core.config import obtener_configuracion
from app.core.database import get_db, verificar_integridad_sqlite
from app.models.boveda import ArchivoBoveda
from app.models.fiscal import LoteFifo, ResumenCuadreActivo
from app.models.transacciones import TransaccionUnificada
from app.services.boveda_documental import verificar_integridad_boveda
from app.services.motor_fiscal_fifo import obtener_resumen_fiscal_anual

router = APIRouter(tags=["Web UI"])
templates = Jinja2Templates(directory="app/web/templates")


def _anios_disponibles(db: Session) -> list[int]:
    filas = db.scalars(
        select(TransaccionUnificada.anio_fiscal)
        .distinct()
        .order_by(TransaccionUnificada.anio_fiscal.desc())
    ).all()
    return list(filas)


@router.get("/", response_class=HTMLResponse)
def vista_dashboard(
    request: Request,
    anio: int | None = Query(default=None),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    cfg = obtener_configuracion()
    anios = _anios_disponibles(db)
    resumen = obtener_resumen_fiscal_anual(db, anio=anio)
    total_archivos = int(db.scalar(select(func.count(ArchivoBoveda.id))) or 0)
    descuadres = int(
        db.scalar(
            select(func.count(ResumenCuadreActivo.id)).where(ResumenCuadreActivo.estado == "DESCUADRE")
        )
        or 0
    )
    ultimas_tx = db.scalars(
        select(TransaccionUnificada)
        .order_by(TransaccionUnificada.fecha_utc.desc(), TransaccionUnificada.id.desc())
        .limit(8)
    ).all()
    return templates.TemplateResponse(
        request=request,
        name="pages/dashboard.html",
        context={
            "pagina_activa": "dashboard",
            "version": cfg.VERSION,
            "anios": anios,
            "anio_seleccionado": anio,
            "resumen": resumen,
            "total_archivos_boveda": total_archivos,
            "descuadres": descuadres,
            "ultimas_tx": ultimas_tx,
        },
    )


@router.get("/ingesta", response_class=HTMLResponse)
def vista_ingesta(request: Request, db: Session = Depends(get_db)) -> HTMLResponse:
    cfg = obtener_configuracion()
    archivos = db.scalars(select(ArchivoBoveda).order_by(ArchivoBoveda.id.desc()).limit(50)).all()
    contexto_sync = construir_contexto_estado_sync(db)
    return templates.TemplateResponse(
        request=request,
        name="pages/ingesta.html",
        context={
            "pagina_activa": "ingesta",
            "version": cfg.VERSION,
            "api_configurada": bool(cfg.BINANCE_API_KEY and cfg.BINANCE_API_SECRET),
            "fecha_inicio_defecto": cfg.FECHA_INICIO_HISTORIAL,
            "archivos": archivos,
            **contexto_sync,
        },
    )


@router.get("/transacciones", response_class=HTMLResponse)
def vista_transacciones(
    request: Request,
    anio: int | None = Query(default=None),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    cfg = obtener_configuracion()
    anios = _anios_disponibles(db)
    tipos = [
        "COMPRA",
        "VENTA",
        "PERMUTA",
        "INGRESO_EARN",
        "INGRESO_AIRDROP",
        "REEMBOLSO_FEE",
        "CONVERSION_POLVO",
        "DEPOSITO_FIAT",
        "RETIRO_FIAT",
        "DEPOSITO_CRIPTO",
        "RETIRO_CRIPTO",
        "MOVIMIENTO_INTERNO",
    ]
    return templates.TemplateResponse(
        request=request,
        name="pages/transacciones.html",
        context={
            "pagina_activa": "transacciones",
            "version": cfg.VERSION,
            "anios": anios,
            "anio_seleccionado": anio,
            "tipos": tipos,
        },
    )


@router.get("/informes", response_class=HTMLResponse)
def vista_informes(
    request: Request,
    anio: int | None = Query(default=None),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    cfg = obtener_configuracion()
    anios = _anios_disponibles(db)
    resumen = obtener_resumen_fiscal_anual(db, anio=anio)
    catalogo_informes: list[dict[str, Any]] = [
        {"id": "01", "nombre": "Resumen Fiscal AEAT", "desc": "Casillas clave de Base del Ahorro, Earn, Airdrops y Comisiones."},
        {"id": "02", "nombre": "Ganancias de Capital (FIFO)", "desc": "Desglose lote a lote de cada venta, permuta y fee en cripto."},
        {"id": "03", "nombre": "Ingresos Earn, Staking y Airdrops", "desc": "Rendimientos pasivos valorados en EUR en la fecha de abono."},
        {"id": "04", "nombre": "Libro Maestro de Transacciones", "desc": "Registro completo unificado API + CSV con metadatos y contravalor EUR."},
        {"id": "05", "nombre": "Comisiones y Fees Pagadas", "desc": "Todas las comisiones de trading, red blockchain y Fiat."},
        {"id": "06", "nombre": "Trazabilidad Fiat y Blockchain", "desc": "Depósitos y retiros SEPA/tarjeta y transferencias on-chain con TxID."},
        {"id": "07", "nombre": "Inventario y Lotes FIFO Vivos", "desc": "Coste y fecha original de tus activos restantes al salir de Binance."},
        {"id": "08", "nombre": "Tenencias Anuales (Ref. Modelo 721)", "desc": "Unidades en cartera al cierre del 31 de diciembre de cada ejercicio."},
        {"id": "09", "nombre": "Disposiciones No Gravables", "desc": "Movimientos internos entre wallets y retiros a autocustodia propia."},
        {"id": "10", "nombre": "Auditoría de Cuadre y Bóveda SHA-256", "desc": "Verificación matemática de saldos y huella criptográfica de archivos."},
    ]
    return templates.TemplateResponse(
        request=request,
        name="pages/informes.html",
        context={
            "pagina_activa": "informes",
            "version": cfg.VERSION,
            "anios": anios,
            "anio_seleccionado": anio,
            "resumen": resumen,
            "catalogo_informes": catalogo_informes,
        },
    )


@router.get("/auditoria", response_class=HTMLResponse)
def vista_auditoria(request: Request, db: Session = Depends(get_db)) -> HTMLResponse:
    cfg = obtener_configuracion()
    cuadres = db.scalars(select(ResumenCuadreActivo).order_by(ResumenCuadreActivo.moneda.asc())).all()
    lotes = db.scalars(
        select(LoteFifo)
        .where(LoteFifo.cantidad_disponible > 0)
        .order_by(LoteFifo.moneda.asc(), LoteFifo.fecha_adquisicion_utc.asc())
    ).all()
    estado_sqlite = verificar_integridad_sqlite(db)
    estado_boveda = verificar_integridad_boveda(db)
    coste_total_vivo = sum(
        ((l.cantidad_disponible * l.coste_unitario_eur) for l in lotes),
        Decimal("0"),
    ).quantize(Decimal("0.01"))
    return templates.TemplateResponse(
        request=request,
        name="pages/auditoria.html",
        context={
            "pagina_activa": "auditoria",
            "version": cfg.VERSION,
            "cuadres": cuadres,
            "lotes_vivos": lotes,
            "coste_total_vivo": coste_total_vivo,
            "estado_sqlite": estado_sqlite,
            "estado_boveda": estado_boveda,
        },
    )
