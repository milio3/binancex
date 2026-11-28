"""Endpoints de ingesta Doble Blindaje (CSV + API Read-Only) y recálculo."""

import html
from threading import Lock
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import ahora_madrid, obtener_configuracion
from app.core.database import SessionLocal, get_db
from app.models.boveda import EstadoSincronizacion
from app.services.cliente_binance import ClienteBinance, ErrorApiBinance
from app.services.cotizador_eur import valorar_transacciones_eur
from app.services.importador_csv import importar_archivo_extracto
from app.services.motor_fiscal_fifo import recalcular_fiscal_fifo
from app.services.reconciliador import ejecutar_reconciliacion
from app.services.sincronizador_api import ejecutar_sincronizacion_completa

router = APIRouter(prefix="/api/v1", tags=["Ingesta y Proceso"])

_lock_sync = Lock()
_estado_sync: dict[str, Any] = {
    "en_curso": False,
    "ultimo_mensaje": "En espera de sincronización.",
    "actualizado_en": None,
    "resultado": None,
    "error": None,
}


def _tarea_sincronizar_en_segundo_plano(
    fecha_inicio: str | None,
    incluir_spot: bool,
    incluir_earn: bool,
    incluir_fiat: bool,
) -> None:
    with _lock_sync:
        _estado_sync["en_curso"] = True
        _estado_sync["error"] = None
        _estado_sync["ultimo_mensaje"] = "Extrayendo historial desde la API de Binance..."
        _estado_sync["actualizado_en"] = ahora_madrid().strftime("%d/%m/%Y %H:%M:%S")

    try:
        with SessionLocal() as db, ClienteBinance() as cliente:
            resultado = ejecutar_sincronizacion_completa(
                db=db,
                cliente=cliente,
                fecha_inicio=fecha_inicio,
                incluir_spot=incluir_spot,
                incluir_earn=incluir_earn,
                incluir_fiat=incluir_fiat,
            )
        with _lock_sync:
            _estado_sync["en_curso"] = False
            _estado_sync["resultado"] = resultado
            _estado_sync["ultimo_mensaje"] = (
                f"Sincronización completada: {resultado['total_nuevos']} eventos nuevos archivados."
            )
            _estado_sync["actualizado_en"] = ahora_madrid().strftime("%d/%m/%Y %H:%M:%S")
    except (ErrorApiBinance, Exception) as exc:
        with _lock_sync:
            _estado_sync["en_curso"] = False
            _estado_sync["error"] = str(exc)
            _estado_sync["ultimo_mensaje"] = f"Error durante la sincronización: {exc}"
            _estado_sync["actualizado_en"] = ahora_madrid().strftime("%d/%m/%Y %H:%M:%S")


def _render_banner_html(titulo: str, detalle: str, tipo: str = "success") -> str:
    colores = {
        "success": "bg-[#7DD9A5]/12 border-[#7DD9A5]/30 text-[#7DD9A5]",
        "warning": "bg-[#F2CC7D]/12 border-[#F2CC7D]/30 text-[#F2CC7D]",
        "danger": "bg-[#FF9292]/12 border-[#FF9292]/30 text-[#FF9292]",
    }.get(tipo, "bg-[#8AB4F8]/12 border-[#8AB4F8]/30 text-[#8AB4F8]")
    return (
        f'<div class="rounded-xl border p-5 {colores} text-base leading-relaxed">'
        f'<p class="font-semibold text-[#F0F2F5]">{html.escape(titulo)}</p>'
        f'<p class="mt-1 text-[#C4CBD4]">{html.escape(detalle)}</p>'
        f"</div>"
    )


@router.post("/ingesta/csv")
def subir_extractos_csv(
    request: Request,
    archivos: list[UploadFile] = File(...),
    db: Session = Depends(get_db),
):
    """Ingesta uno o varios extractos (.csv, .zip, .tar.gz) en bóveda y SQLite."""
    acumulado = {
        "archivos_procesados": 0,
        "filas_nuevas": 0,
        "filas_duplicadas_omitidas": 0,
        "grupos_creados": 0,
    }
    errores: list[str] = []

    for fichero in archivos:
        nombre = fichero.filename or "extracto.csv"
        contenido = fichero.file.read()
        try:
            res = importar_archivo_extracto(db, nombre, contenido)
            for k in acumulado:
                acumulado[k] += res[k]
        except Exception as exc:
            errores.append(f"{nombre}: {exc}")

    if "HX-Request" in request.headers:
        if errores:
            return HTMLResponse(
                _render_banner_html(
                    "Importación completada con avisos",
                    f"Nuevas filas: {acumulado['filas_nuevas']}. Errores: {'; '.join(errores)}",
                    "warning",
                ),
                status_code=200,
            )
        return HTMLResponse(
            _render_banner_html(
                "Extractos archivados en la bóveda SHA-256",
                f"Archivos procesados: {acumulado['archivos_procesados']} · "
                f"Filas nuevas: {acumulado['filas_nuevas']} · "
                f"Duplicadas omitidas: {acumulado['filas_duplicadas_omitidas']}. "
                "Pulsa ahora 'Recalcular Libro Maestro y FIFO' para consolidar.",
                "success",
            ),
            status_code=200,
        )

    return JSONResponse({"resultado": acumulado, "errores": errores})


@router.post("/ingesta/sincronizar")
def iniciar_sincronizacion_api(
    request: Request,
    background_tasks: BackgroundTasks,
    fecha_inicio: str | None = Form(default=None),
    incluir_spot: bool = Form(default=True),
    incluir_earn: bool = Form(default=True),
    incluir_fiat: bool = Form(default=True),
):
    """Dispara la sincronización Read-Only contra Binance API en segundo plano."""
    cfg = obtener_configuracion()
    if not cfg.BINANCE_API_KEY or not cfg.BINANCE_API_SECRET:
        msg = "Configura BINANCE_API_KEY y BINANCE_API_SECRET en tu fichero .env antes de sincronizar por API."
        if "HX-Request" in request.headers:
            return HTMLResponse(_render_banner_html("Credenciales API no configuradas", msg, "warning"))
        return JSONResponse({"ok": False, "detail": msg}, status_code=400)

    with _lock_sync:
        if _estado_sync["en_curso"]:
            msg = "Ya existe una sincronización en ejecución."
            if "HX-Request" in request.headers:
                return HTMLResponse(_render_banner_html("Sincronización en curso", msg, "warning"))
            return JSONResponse({"ok": True, "en_curso": True, "detail": msg})

    background_tasks.add_task(
        _tarea_sincronizar_en_segundo_plano,
        fecha_inicio or cfg.FECHA_INICIO_HISTORIAL,
        incluir_spot,
        incluir_earn,
        incluir_fiat,
    )
    if "HX-Request" in request.headers:
        return HTMLResponse(
            _render_banner_html(
                "Sincronización API iniciada",
                "Consultando endpoints Read-Only de Binance con control automático de límites...",
                "info",
            )
        )
    return JSONResponse({"ok": True, "en_curso": True})


@router.get("/ingesta/estado")
def consultar_estado_sincronizacion(request: Request, db: Session = Depends(get_db)):
    """Devuelve el estado de la tarea de sincronización y cursores guardados."""
    with _lock_sync:
        snapshot = dict(_estado_sync)
    estados_db = db.scalars(
        select(EstadoSincronizacion).order_by(EstadoSincronizacion.dominio.asc(), EstadoSincronizacion.clave_curso.asc())
    ).all()

    if "HX-Request" in request.headers:
        tipo = "danger" if snapshot["error"] else ("warning" if snapshot["en_curso"] else "success")
        detalle = snapshot["ultimo_mensaje"]
        if snapshot["actualizado_en"]:
            detalle += f" (Última actualización: {snapshot['actualizado_en']})"
        return HTMLResponse(_render_banner_html("Estado de la conexión API", detalle, tipo))

    return {
        "tarea": snapshot,
        "cursores": [
            {
                "dominio": e.dominio,
                "clave_curso": e.clave_curso,
                "total_registros": e.total_registros,
                "completado": e.completado,
                "actualizado_en_madrid": e.actualizado_en_madrid,
            }
            for e in estados_db
        ],
    }


@router.post("/proceso/recalcular")
def recalcular_pipeline_completo(
    request: Request,
    sin_red: bool = Form(default=False),
    db: Session = Depends(get_db),
):
    """Ejecuta reconciliación API+CSV, valoración en EUR y recálculo estricto FIFO AEAT."""
    rec = ejecutar_reconciliacion(db)
    with ClienteBinance() as cliente:
        val = valorar_transacciones_eur(db, cliente_binance=cliente, permitir_red=not sin_red)
    fifo = recalcular_fiscal_fifo(db)

    if "HX-Request" in request.headers:
        return HTMLResponse(
            _render_banner_html(
                "Pipeline contable y fiscal AEAT completado",
                f"Transacciones unificadas: {rec['total_unificadas']} "
                f"(Conciliadas API+CSV: {rec['conciliadas_api_csv']}, Solo API: {rec['solo_api']}, Solo CSV: {rec['solo_csv']}) · "
                f"Valoradas EUR: {val['valoradas_eur']} · "
                f"Transmisiones FIFO: {fifo['total_transmisiones_fifo']} (Huecos: {fifo['huecos_fifo']}).",
                "warning" if fifo["huecos_fifo"] else "success",
            )
        )

    return {"reconciliacion": rec, "valoracion_eur": val, "fifo": fifo}
