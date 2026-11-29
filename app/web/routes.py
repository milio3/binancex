"""Controlador de vistas HTML Jinja2 en modo oscuro mate QHD 32"."""

from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.auditoria import (
    consultar_cuadres_paginados,
    consultar_huecos_paginados,
    consultar_lotes_paginados,
)
from app.api.v1.informes import construir_contexto_balance_analitica
from app.api.v1.ingesta import (
    construir_contexto_boveda,
    construir_contexto_estado_recalculo,
    construir_contexto_estado_sync,
)
from app.core.config import obtener_configuracion, parsear_anio_opcional
from app.core.database import get_db, verificar_integridad_sqlite
from app.models.boveda import ArchivoBoveda
from app.models.fiscal import LoteFifo, ResumenCuadreActivo
from app.models.transacciones import TransaccionUnificada
from app.services.boveda_documental import verificar_integridad_boveda
from app.services.datos_personales import construir_contexto_datos_personales
from app.services.flujos_cuenta import consultar_flujos_cuenta
from app.services.motor_fiscal_fifo import (
    obtener_balance_mensual,
    obtener_datos_analiticos,
    obtener_resumen_fiscal_anual,
)
from app.services.reconciliador import obtener_diagnostico_global_cuadres
from app.web.templating import templates

router = APIRouter(tags=["Web UI"])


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
    anio: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    cfg = obtener_configuracion()
    anio_int = parsear_anio_opcional(anio)
    anios = _anios_disponibles(db)
    resumen = obtener_resumen_fiscal_anual(db, anio=anio_int)
    total_archivos = int(db.scalar(select(func.count(ArchivoBoveda.id))) or 0)
    descuadres = int(
        db.scalar(
            select(func.count(ResumenCuadreActivo.id)).where(ResumenCuadreActivo.estado == "DESCUADRE")
        )
        or 0
    )
    contexto_sync = construir_contexto_estado_sync(db)
    contexto_recalculo = construir_contexto_estado_recalculo()
    contexto_boveda = construir_contexto_boveda(db, pagina=1, tamano=5)
    return templates.TemplateResponse(
        request=request,
        name="pages/dashboard.html",
        context={
            "pagina_activa": "dashboard",
            "version": cfg.VERSION,
            "anios": anios,
            "anio_seleccionado": anio_int,
            "resumen": resumen,
            "total_archivos_boveda": total_archivos,
            "descuadres": descuadres,
            "mostrar_cursores_api": False,
            **contexto_sync,
            **contexto_recalculo,
            **contexto_boveda,
        },
    )


@router.get("/ingesta", response_class=HTMLResponse)
def vista_ingesta(request: Request, db: Session = Depends(get_db)) -> HTMLResponse:
    cfg = obtener_configuracion()
    contexto_sync = construir_contexto_estado_sync(db)
    contexto_recalculo = construir_contexto_estado_recalculo()
    contexto_boveda = construir_contexto_boveda(db, pagina=1, tamano=5)
    return templates.TemplateResponse(
        request=request,
        name="pages/ingesta.html",
        context={
            "pagina_activa": "ingesta",
            "version": cfg.VERSION,
            "mostrar_cursores_api": True,
            **contexto_sync,
            **contexto_recalculo,
            **contexto_boveda,
        },
    )


@router.get("/transacciones", response_class=HTMLResponse)
def vista_transacciones(
    request: Request,
    anio: str | None = Query(default=None),
    moneda: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    cfg = obtener_configuracion()
    anio_int = parsear_anio_opcional(anio)
    anios = _anios_disponibles(db)
    mon_sel = (moneda or "").strip().upper()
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
            "anio_seleccionado": anio_int,
            "moneda_seleccionada": mon_sel,
            "tipos": tipos,
        },
    )


@router.get("/flujos", response_class=HTMLResponse)
def vista_flujos_cuenta(
    request: Request,
    sentido: str = Query(default="TODAS"),
    anio: str | None = Query(default=None),
    alcance: str = Query(default="EXTERNO"),
    canal: str = Query(default=""),
    moneda: str = Query(default=""),
    red: str = Query(default=""),
    q: str = Query(default=""),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    cfg = obtener_configuracion()
    anio_int = parsear_anio_opcional(anio)
    anios = _anios_disponibles(db)
    ctx_flujos = consultar_flujos_cuenta(
        db=db,
        sentido=sentido,
        anio=anio_int,
        alcance=alcance,
        canal=canal,
        moneda=moneda,
        red=red,
        q=q,
        pagina=1,
        tamano=25,
    )
    return templates.TemplateResponse(
        request=request,
        name="pages/flujos.html",
        context={
            "pagina_activa": "flujos",
            "version": cfg.VERSION,
            "anios": anios,
            "anio_seleccionado": anio_int,
            **ctx_flujos,
        },
    )


@router.get("/graficas", response_class=HTMLResponse)
def vista_graficas(
    request: Request,
    anio: str | None = Query(default=None),
    moneda: str | None = Query(default=None),
    divisa: str = Query(default="EUR"),
    tipo: str | None = Query(default=None),
    solo_saldo: bool = Query(default=False),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    return vista_balance_mensual(
        request=request,
        anio=anio,
        divisa=divisa,
        moneda=moneda,
        tipo=tipo,
        solo_saldo=solo_saldo,
        db=db,
    )


@router.get("/balance", response_class=HTMLResponse)
def vista_balance_mensual(
    request: Request,
    anio: str | None = Query(default=None),
    divisa: str = Query(default="EUR"),
    moneda: str | None = Query(default=None),
    tipo: str | None = Query(default=None),
    solo_saldo: bool = Query(default=False),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    cfg = obtener_configuracion()
    anio_int = parsear_anio_opcional(anio)
    anios = _anios_disponibles(db)
    ctx = construir_contexto_balance_analitica(
        db,
        anio=anio_int,
        divisa=divisa,
        moneda=moneda,
        tipo=tipo,
        solo_saldo=solo_saldo,
    )
    return templates.TemplateResponse(
        request=request,
        name="pages/balance.html",
        context={
            "pagina_activa": "balance",
            "version": cfg.VERSION,
            "anios": anios,
            **ctx,
        },
    )


@router.get("/informes", response_class=HTMLResponse)
def vista_informes(
    request: Request,
    anio: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    cfg = obtener_configuracion()
    anio_int = parsear_anio_opcional(anio)
    anios = _anios_disponibles(db)
    resumen = obtener_resumen_fiscal_anual(db, anio=anio_int)
    analitica = obtener_datos_analiticos(db, anio=anio_int)
    catalogo_informes: list[dict[str, Any]] = [
        {"id": "01", "nombre": "Resumen Fiscal AEAT", "desc": "Casillas de Base del Ahorro, Earn, Airdrops y Comisiones."},
        {"id": "02", "nombre": "Ganancias de Capital (FIFO)", "desc": "Desglose lote a lote de cada venta, permuta y fee."},
        {"id": "03", "nombre": "Ingresos Earn y Airdrops", "desc": "Rendimientos pasivos valorados en EUR en su fecha."},
        {"id": "04", "nombre": "Libro Maestro Completo", "desc": "Registro unificado API + CSV con contravalor EUR."},
        {"id": "05", "nombre": "Comisiones y Fees Pagadas", "desc": "Comisiones de trading, red blockchain y Fiat."},
        {"id": "06", "nombre": "Trazabilidad Fiat y On-Chain", "desc": "Compras con tarjeta/SEPA, depósitos/retiros EUR y transferencias TxID."},
        {"id": "07", "nombre": "Inventario Lotes FIFO Vivos", "desc": "Balance y coste original de las criptomonedas que aún conservas."},
        {"id": "08", "nombre": "Tenencias Anuales (Mod. 721)", "desc": "Balance final de cada criptomoneda al 31 de diciembre por ejercicio."},
        {"id": "09", "nombre": "Disposiciones No Gravables", "desc": "Movimientos internos y retiros a autocustodia propia."},
        {"id": "10", "nombre": "Auditoría y Bóveda SHA-256", "desc": "Cuadre matemático de saldos, descuadres y huella criptográfica."},
    ]
    return templates.TemplateResponse(
        request=request,
        name="pages/informes.html",
        context={
            "pagina_activa": "informes",
            "version": cfg.VERSION,
            "anios": anios,
            "anio_seleccionado": anio_int,
            "resumen": resumen,
            "analitica": analitica,
            "catalogo_informes": catalogo_informes,
        },
    )


@router.get("/auditoria", response_class=HTMLResponse)
def vista_auditoria(
    request: Request,
    tab: str = Query(default="cuadres"),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    cfg = obtener_configuracion()
    lotes_todos = db.scalars(select(LoteFifo).where(LoteFifo.cantidad_disponible > 0)).all()
    estado_sqlite = verificar_integridad_sqlite(db)
    estado_boveda = verificar_integridad_boveda(db)
    coste_total_vivo = sum(
        ((l.cantidad_disponible * l.coste_unitario_eur) for l in lotes_todos),
        Decimal("0"),
    ).quantize(Decimal("0.01"))
    tab_ok = tab if tab in {"cuadres", "lotes", "huecos"} else "cuadres"
    ctx_cuadres = consultar_cuadres_paginados(db, pagina=1, tamano=9)
    ctx_lotes = consultar_lotes_paginados(db, pagina=1, tamano=9)
    ctx_huecos = consultar_huecos_paginados(db, pagina=1, tamano=9)
    diagnostico_global = obtener_diagnostico_global_cuadres(db)
    return templates.TemplateResponse(
        request=request,
        name="pages/auditoria.html",
        context={
            "pagina_activa": "auditoria",
            "version": cfg.VERSION,
            "tab_inicial": tab_ok,
            "total_lotes_vivos": len(lotes_todos),
            "coste_total_vivo": coste_total_vivo,
            "estado_sqlite": estado_sqlite,
            "estado_boveda": estado_boveda,
            "ctx_cuadres": ctx_cuadres,
            "ctx_lotes": ctx_lotes,
            "ctx_huecos": ctx_huecos,
            "diagnostico_global": diagnostico_global,
        },
    )


@router.get("/datos-personales", response_class=HTMLResponse)
def vista_datos_personales(
    request: Request,
    archivo_id: int | None = Query(default=None),
    hoja: str = Query(default="_resumen"),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    cfg = obtener_configuracion()
    ctx = construir_contexto_datos_personales(db, archivo_id=archivo_id, hoja=hoja, tamano=10)
    return templates.TemplateResponse(
        request=request,
        name="pages/datos_personales.html",
        context={
            "pagina_activa": "datos_personales",
            "version": cfg.VERSION,
            **ctx,
        },
    )
