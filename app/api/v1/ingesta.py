"""Endpoints de ingesta Doble Blindaje (API Read-Only prioritaria + CSV) y recálculo."""

from datetime import UTC, datetime
import html
from math import ceil
from threading import Lock
import time
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import ahora_madrid, guardar_credenciales_api_env, obtener_configuracion
from app.core.database import SessionLocal, get_db
from app.core.logging_config import obtener_logger
from app.models.boveda import ArchivoBoveda, EstadoSincronizacion
from app.models.fiscal import InstantaneaSaldo
from app.models.transacciones import EventoApiCrudo
from app.services.cliente_binance import ClienteBinance, ErrorApiBinance
from app.services.cotizador_eur import valorar_transacciones_eur
from app.services.importador_csv import importar_archivo_extracto
from app.services.motor_fiscal_fifo import recalcular_fiscal_fifo
from app.services.reconciliador import ejecutar_reconciliacion
from app.services.sincronizador_api import CATALOGO_FASES_SYNC, ejecutar_sincronizacion_completa
from app.web.templating import templates

router = APIRouter(prefix="/api/v1", tags=["Ingesta y Proceso"])
logger = obtener_logger("binancex")

_lock_sync = Lock()
_ultimo_log_sync_clave: tuple[int, str] | None = None
_ultimo_log_sync_mono: float = 0.0
_estado_sync: dict[str, Any] = {
    "en_curso": False,
    "ultimo_mensaje": "En espera de sincronización.",
    "actualizado_en": None,
    "resultado": None,
    "error": None,
    "progreso": None,
}

_lock_recalculo = Lock()
_estado_recalculo: dict[str, Any] = {
    "en_curso": False,
    "porcentaje": 0.0,
    "fase_actual_indice": 0,
    "total_fases": 3,
    "fase_actual_nombre": "En espera de consolidación",
    "detalle_actual": "Listo para conciliar API + CSV, valorar en EUR y calcular FIFO AEAT.",
    "transcurrido_seg": 0,
    "restante_estimado_seg": None,
    "actualizado_en": None,
    "resultado": None,
    "error": None,
}


def _formatear_duracion(segundos: int | None) -> str:
    if segundos is None:
        return "Calculando..."
    if segundos < 60:
        return f"{segundos} s"
    minutos, resto = divmod(segundos, 60)
    if minutos < 60:
        return f"{minutos} min {resto:02d} s"
    horas, min_resto = divmod(minutos, 60)
    return f"{horas} h {min_resto:02d} min"


def _formatear_cursor_ms(ts_ms: int | None) -> str:
    if not ts_ms:
        return "Sin iniciar"
    valor = ts_ms / 1000.0 if ts_ms > 10_000_000_000 else float(ts_ms)
    return datetime.fromtimestamp(valor, tz=UTC).strftime("%d/%m/%Y %H:%M UTC")


def construir_contexto_estado_sync(db: Session) -> dict[str, Any]:
    """Construye el estado combinado (progreso en vivo + cursores SQLite) para la Web UI."""
    with _lock_sync:
        estado = {
            "en_curso": _estado_sync["en_curso"],
            "ultimo_mensaje": _estado_sync["ultimo_mensaje"],
            "actualizado_en": _estado_sync["actualizado_en"],
            "resultado": _estado_sync["resultado"],
            "error": _estado_sync["error"],
            "progreso": dict(_estado_sync["progreso"]) if isinstance(_estado_sync["progreso"], dict) else None,
        }

    estados_db = db.scalars(
        select(EstadoSincronizacion).order_by(EstadoSincronizacion.dominio.asc(), EstadoSincronizacion.clave_curso.asc())
    ).all()
    conteo_eventos_raw = db.execute(
        select(EventoApiCrudo.dominio, func.count(EventoApiCrudo.id)).group_by(EventoApiCrudo.dominio)
    ).all()
    conteo_por_dom: dict[str, int] = {dom: int(cnt) for dom, cnt in conteo_eventos_raw}
    total_saldos_bd = int(db.scalar(select(func.count(InstantaneaSaldo.id))) or 0)

    estados_globales: dict[str, EstadoSincronizacion] = {}
    spot_estados: list[EstadoSincronizacion] = []
    for est in estados_db:
        if est.dominio == "SPOT_TRADES":
            spot_estados.append(est)
        else:
            estados_globales[est.dominio] = est

    fases_vivas: dict[str, dict[str, Any]] = {}
    if estado["progreso"] and isinstance(estado["progreso"].get("fases"), list):
        for f in estado["progreso"]["fases"]:
            fases_vivas[f["clave"]] = f

    dominios_progreso: list[dict[str, Any]] = []
    for clave, meta in CATALOGO_FASES_SYNC.items():
        vivo = fases_vivas.get(clave)
        if clave == "SALDOS":
            registros_bd = total_saldos_bd
            estado_bd = "completado" if total_saldos_bd > 0 else "pendiente"
            detalle_bd = f"{total_saldos_bd} activos guardados" if total_saldos_bd > 0 else "Sin consultar"
        elif clave == "SPOT_TRADES":
            registros_bd = conteo_por_dom.get("SPOT_TRADES", 0)
            pares_total = len(spot_estados)
            pares_ok = sum(1 for e in spot_estados if e.completado)
            if pares_total == 0:
                estado_bd = "pendiente"
                detalle_bd = "Sin iniciar"
            elif pares_ok == pares_total:
                estado_bd = "completado"
                detalle_bd = f"{pares_ok}/{pares_total} pares al día"
            else:
                estado_bd = "parcial"
                detalle_bd = f"{pares_ok}/{pares_total} pares completados"
        else:
            est_bd = estados_globales.get(clave)
            registros_bd = conteo_por_dom.get(clave, 0)
            if est_bd is None:
                estado_bd = "pendiente"
                detalle_bd = "Sin iniciar"
            elif est_bd.completado:
                estado_bd = "completado"
                detalle_bd = f"Hasta {_formatear_cursor_ms(est_bd.ultimo_timestamp_ms)}"
            else:
                estado_bd = "parcial"
                detalle_bd = f"Pausado en {_formatear_cursor_ms(est_bd.ultimo_timestamp_ms)}"

        dominios_progreso.append(
            {
                "clave": clave,
                "nombre": meta["nombre"],
                "estado": vivo["estado"] if vivo else estado_bd,
                "detalle": vivo["detalle"] if vivo else detalle_bd,
                "registros_bd": registros_bd,
                "eventos_sesion": int(vivo["eventos_nuevos"]) if vivo else 0,
            }
        )

    prog = estado["progreso"]
    transcurrido_txt = _formatear_duracion(prog.get("transcurrido_seg") if prog else 0)
    restante_txt = _formatear_duracion(prog.get("restante_estimado_seg") if prog else None)
    cfg = obtener_configuracion()

    return {
        "estado": estado,
        "dominios_progreso": dominios_progreso,
        "total_eventos_api_bd": sum(conteo_por_dom.values()),
        "transcurrido_txt": transcurrido_txt,
        "restante_txt": restante_txt,
        "api_configurada": bool(cfg.BINANCE_API_KEY and cfg.BINANCE_API_SECRET),
        "fecha_inicio_defecto": cfg.FECHA_INICIO_HISTORIAL,
    }


def _actualizar_progreso_sync(progreso: dict[str, Any]) -> None:
    global _ultimo_log_sync_clave, _ultimo_log_sync_mono
    debe_loguear = False
    ahora_mono = time.monotonic()
    clave = (int(progreso["fase_actual_indice"]), str(progreso["fase_actual_nombre"]))
    with _lock_sync:
        _estado_sync["progreso"] = progreso
        _estado_sync["ultimo_mensaje"] = (
            f"Extrayendo fase {progreso['fase_actual_indice']}/{progreso['total_fases']}: "
            f"{progreso['fase_actual_nombre']}"
        )
        _estado_sync["actualizado_en"] = ahora_madrid().strftime("%d/%m/%Y %H:%M:%S")
        if clave != _ultimo_log_sync_clave or (ahora_mono - _ultimo_log_sync_mono) >= 15.0:
            _ultimo_log_sync_clave = clave
            _ultimo_log_sync_mono = ahora_mono
            debe_loguear = True

    if debe_loguear:
        logger.info(
            "[SYNC API] Fase %d/%d · %s (%.1f%%) — %s",
            progreso["fase_actual_indice"],
            progreso["total_fases"],
            progreso["fase_actual_nombre"],
            float(progreso.get("porcentaje") or 0.0),
            progreso.get("detalle_actual") or "",
        )


def _tarea_sincronizar_en_segundo_plano(
    fecha_inicio: str | None,
    incluir_spot: bool,
    incluir_earn: bool,
    incluir_fiat: bool,
) -> None:
    global _ultimo_log_sync_clave, _ultimo_log_sync_mono
    with _lock_sync:
        _estado_sync["en_curso"] = True
        _estado_sync["error"] = None
        _estado_sync["ultimo_mensaje"] = "Extrayendo historial desde la API de Binance..."
        _estado_sync["actualizado_en"] = ahora_madrid().strftime("%d/%m/%Y %H:%M:%S")
        _ultimo_log_sync_clave = None
        _ultimo_log_sync_mono = 0.0

    logger.info(
        "[SYNC API] Iniciando extracción desde %s (Spot=%s, Earn=%s, Fiat=%s).",
        fecha_inicio or "inicio",
        incluir_spot,
        incluir_earn,
        incluir_fiat,
    )
    try:
        with SessionLocal() as db, ClienteBinance() as cliente:
            resultado = ejecutar_sincronizacion_completa(
                db=db,
                cliente=cliente,
                fecha_inicio=fecha_inicio,
                incluir_spot=incluir_spot,
                incluir_earn=incluir_earn,
                incluir_fiat=incluir_fiat,
                progreso_callback=_actualizar_progreso_sync,
            )
        with _lock_sync:
            _estado_sync["en_curso"] = False
            _estado_sync["resultado"] = resultado
            _estado_sync["ultimo_mensaje"] = (
                f"Sincronización completada: {resultado['total_nuevos']} eventos nuevos archivados."
            )
            _estado_sync["actualizado_en"] = ahora_madrid().strftime("%d/%m/%Y %H:%M:%S")
        logger.info("[SYNC API] Completada: +%d eventos nuevos archivados en bóveda.", resultado["total_nuevos"])
    except (ErrorApiBinance, Exception) as exc:
        with _lock_sync:
            _estado_sync["en_curso"] = False
            _estado_sync["error"] = str(exc)
            _estado_sync["ultimo_mensaje"] = f"Error durante la sincronización: {exc}"
            _estado_sync["actualizado_en"] = ahora_madrid().strftime("%d/%m/%Y %H:%M:%S")
        logger.error("[SYNC API] Error durante la sincronización: %s", exc)


def _render_banner_html(titulo: str, detalle: str, tipo: str = "success") -> str:
    colores = {
        "success": "bg-[#7DD9A5]/10 border-[#7DD9A5]/30 text-[#7DD9A5]",
        "warning": "bg-[#F2CC7D]/10 border-[#F2CC7D]/30 text-[#F2CC7D]",
        "danger": "bg-[#FF9292]/10 border-[#FF9292]/30 text-[#FF9292]",
    }.get(tipo, "bg-[#8AB4F8]/10 border-[#8AB4F8]/30 text-[#8AB4F8]")
    return (
        f'<div class="rounded-lg border px-3.5 py-2 {colores} text-[15px] leading-snug">'
        f'<span class="font-semibold">{html.escape(titulo)}:</span> '
        f'<span class="text-[#C4CBD4]">{html.escape(detalle)}</span>'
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

    if errores:
        logger.warning(
            "[CSV] Importación con avisos (%d filas nuevas, %d errores): %s",
            acumulado["filas_nuevas"],
            len(errores),
            "; ".join(errores),
        )
    else:
        logger.info(
            "[CSV] Importados %d archivo(s): +%d filas nuevas (%d duplicadas omitidas).",
            acumulado["archivos_procesados"],
            acumulado["filas_nuevas"],
            acumulado["filas_duplicadas_omitidas"],
        )

    if "HX-Request" in request.headers:
        if errores:
            return HTMLResponse(
                _render_banner_html(
                    "Importación completada con avisos",
                    f"Nuevas filas: {acumulado['filas_nuevas']}. Errores: {'; '.join(errores)}",
                    "warning",
                ),
                status_code=200,
                headers={"HX-Trigger": "bovedaActualizada"},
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
            headers={"HX-Trigger": "bovedaActualizada"},
        )

    return JSONResponse({"resultado": acumulado, "errores": errores})


@router.post("/config/api-keys")
def guardar_claves_api_web(
    request: Request,
    api_key: str = Form(default=""),
    api_secret: str = Form(default=""),
    db: Session = Depends(get_db),
):
    """Guarda las credenciales Read-Only de Binance en .env y actualiza el panel API."""
    clave = api_key.strip()
    secreto = api_secret.strip()
    if not clave or not secreto:
        msg = "Introduce tanto la API Key como el API Secret antes de guardar."
        if "HX-Request" in request.headers:
            ctx = construir_contexto_estado_sync(db)
            ctx["estado"] = dict(ctx["estado"])
            ctx["estado"]["error"] = msg
            return templates.TemplateResponse(
                request=request,
                name="fragments/estado_sincronizacion.html",
                context=ctx,
            )
        return JSONResponse({"ok": False, "detail": msg}, status_code=400)

    guardar_credenciales_api_env(clave, secreto)
    with _lock_sync:
        _estado_sync["error"] = None
        _estado_sync["ultimo_mensaje"] = "Claves API guardadas en .env (listo para sincronizar)."
        _estado_sync["actualizado_en"] = ahora_madrid().strftime("%d/%m/%Y %H:%M:%S")

    logger.info("[CONFIG] Credenciales Read-Only de Binance actualizadas en .env desde la web.")
    if "HX-Request" in request.headers:
        ctx = construir_contexto_estado_sync(db)
        return templates.TemplateResponse(
            request=request,
            name="fragments/estado_sincronizacion.html",
            context=ctx,
            headers={"HX-Trigger": "apikeys-actualizadas"},
        )
    return JSONResponse({"ok": True, "api_configurada": True})


@router.post("/ingesta/sincronizar")
def iniciar_sincronizacion_api(
    request: Request,
    background_tasks: BackgroundTasks,
    fecha_inicio: str | None = Form(default=None),
    incluir_spot: bool | None = Form(default=None),
    incluir_earn: bool | None = Form(default=None),
    incluir_fiat: bool | None = Form(default=None),
    formulario_web: bool = Form(default=False),
    db: Session = Depends(get_db),
):
    """Dispara la sincronización Read-Only contra Binance API en segundo plano."""
    cfg = obtener_configuracion()
    if not cfg.BINANCE_API_KEY or not cfg.BINANCE_API_SECRET:
        msg = "Configura BINANCE_API_KEY y BINANCE_API_SECRET en tu fichero .env antes de sincronizar por API."
        if "HX-Request" in request.headers:
            ctx = construir_contexto_estado_sync(db)
            ctx["estado"] = dict(ctx["estado"])
            ctx["estado"]["error"] = msg
            ctx["estado"]["ultimo_mensaje"] = msg
            return templates.TemplateResponse(
                request=request,
                name="fragments/estado_sincronizacion.html",
                context=ctx,
            )
        return JSONResponse({"ok": False, "detail": msg}, status_code=400)

    def _resolver_check(valor: bool | None) -> bool:
        if formulario_web:
            return bool(valor)
        return True if valor is None else valor

    spot_activo = _resolver_check(incluir_spot)
    earn_activo = _resolver_check(incluir_earn)
    fiat_activo = _resolver_check(incluir_fiat)

    with _lock_sync:
        if _estado_sync["en_curso"]:
            if "HX-Request" in request.headers:
                return templates.TemplateResponse(
                    request=request,
                    name="fragments/estado_sincronizacion.html",
                    context=construir_contexto_estado_sync(db),
                )
            return JSONResponse({"ok": True, "en_curso": True, "detail": "Ya existe una sincronización en ejecución."})

        _estado_sync["en_curso"] = True
        _estado_sync["error"] = None
        _estado_sync["resultado"] = None
        _estado_sync["progreso"] = None
        _estado_sync["ultimo_mensaje"] = "Iniciando extracción Read-Only desde la API de Binance..."
        _estado_sync["actualizado_en"] = ahora_madrid().strftime("%d/%m/%Y %H:%M:%S")

    background_tasks.add_task(
        _tarea_sincronizar_en_segundo_plano,
        fecha_inicio or cfg.FECHA_INICIO_HISTORIAL,
        spot_activo,
        earn_activo,
        fiat_activo,
    )
    if "HX-Request" in request.headers:
        return templates.TemplateResponse(
            request=request,
            name="fragments/estado_sincronizacion.html",
            context=construir_contexto_estado_sync(db),
        )
    return JSONResponse({"ok": True, "en_curso": True})


@router.get("/ingesta/estado")
def consultar_estado_sincronizacion(request: Request, db: Session = Depends(get_db)):
    """Devuelve el estado de la tarea de sincronización y cursores guardados."""
    if "HX-Request" in request.headers:
        return templates.TemplateResponse(
            request=request,
            name="fragments/estado_sincronizacion.html",
            context=construir_contexto_estado_sync(db),
        )

    with _lock_sync:
        snapshot = dict(_estado_sync)
    estados_db = db.scalars(
        select(EstadoSincronizacion).order_by(EstadoSincronizacion.dominio.asc(), EstadoSincronizacion.clave_curso.asc())
    ).all()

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


def construir_contexto_boveda(db: Session, pagina: int = 1, tamano: int = 5) -> dict[str, Any]:
    """Devuelve archivos de bóveda paginados para mantener vistas compactas sin scroll."""
    total = int(db.scalar(select(func.count(ArchivoBoveda.id))) or 0)
    total_paginas = max(ceil(total / tamano), 1)
    pagina_ok = min(max(pagina, 1), total_paginas)
    archivos = db.scalars(
        select(ArchivoBoveda)
        .order_by(ArchivoBoveda.id.desc())
        .offset((pagina_ok - 1) * tamano)
        .limit(tamano)
    ).all()
    return {
        "archivos": list(archivos),
        "boveda_total": total,
        "boveda_pagina": pagina_ok,
        "boveda_tamano": tamano,
        "boveda_total_paginas": total_paginas,
    }


def construir_contexto_estado_recalculo() -> dict[str, Any]:
    """Snapshot seguro del estado del pipeline de consolidación y FIFO."""
    with _lock_recalculo:
        snap = dict(_estado_recalculo)
    return {
        "recalculo": snap,
        "recalculo_transcurrido_txt": _formatear_duracion(snap.get("transcurrido_seg") or 0),
        "recalculo_restante_txt": _formatear_duracion(snap.get("restante_estimado_seg")),
    }


def _actualizar_progreso_recalculo(
    inicio_mono: float,
    fase_idx: int,
    fase_nombre: str,
    base_pct: float,
    peso_pct: float,
    actual: int,
    total: int,
    detalle: str,
) -> None:
    frac = max(0.0, min(1.0, actual / max(total, 1)))
    porcentaje = round(min(99.5, base_pct + peso_pct * frac), 1)
    transcurrido = max(0, int(time.monotonic() - inicio_mono))
    restante: int | None = None
    if porcentaje >= 3.0 and transcurrido >= 2:
        restante = max(1, int(transcurrido * (100.0 - porcentaje) / porcentaje))

    with _lock_recalculo:
        _estado_recalculo["porcentaje"] = porcentaje
        _estado_recalculo["fase_actual_indice"] = fase_idx
        _estado_recalculo["fase_actual_nombre"] = fase_nombre
        _estado_recalculo["detalle_actual"] = detalle
        _estado_recalculo["transcurrido_seg"] = transcurrido
        _estado_recalculo["restante_estimado_seg"] = restante
        _estado_recalculo["actualizado_en"] = ahora_madrid().strftime("%d/%m/%Y %H:%M:%S")


def _ejecutar_pipeline_con_progreso(db: Session, sin_red: bool) -> dict[str, Any]:
    inicio_mono = time.monotonic()
    ultimo_log_fase = 0
    ultimo_log_mono = 0.0

    def _reportar_progreso(
        fase_idx: int,
        fase_nombre: str,
        base_pct: float,
        peso_pct: float,
        actual: int,
        total: int,
        detalle: str,
    ) -> None:
        nonlocal ultimo_log_fase, ultimo_log_mono
        _actualizar_progreso_recalculo(
            inicio_mono, fase_idx, fase_nombre, base_pct, peso_pct, actual, total, detalle
        )
        ahora_mono = time.monotonic()
        if fase_idx != ultimo_log_fase or (ahora_mono - ultimo_log_mono) >= 10.0:
            ultimo_log_fase = fase_idx
            ultimo_log_mono = ahora_mono
            with _lock_recalculo:
                pct = float(_estado_recalculo["porcentaje"])
                trans_txt = _formatear_duracion(_estado_recalculo.get("transcurrido_seg"))
                rest_txt = _formatear_duracion(_estado_recalculo.get("restante_estimado_seg"))
            logger.info(
                "[CONSOLIDACIÓN] Fase %d/3 · %s (%.1f%%) — %s | Transcurrido: %s · Restante est.: %s",
                fase_idx,
                fase_nombre,
                pct,
                detalle,
                trans_txt,
                rest_txt,
            )

    with _lock_recalculo:
        _estado_recalculo["en_curso"] = True
        _estado_recalculo["porcentaje"] = 1.0
        _estado_recalculo["fase_actual_indice"] = 1
        _estado_recalculo["fase_actual_nombre"] = "Reconciliación API + CSV"
        _estado_recalculo["detalle_actual"] = "Cruzando operaciones sin duplicados..."
        _estado_recalculo["transcurrido_seg"] = 0
        _estado_recalculo["restante_estimado_seg"] = None
        _estado_recalculo["resultado"] = None
        _estado_recalculo["error"] = None
        _estado_recalculo["actualizado_en"] = ahora_madrid().strftime("%d/%m/%Y %H:%M:%S")

    logger.info(
        "[CONSOLIDACIÓN] Iniciando pipeline (%s)...",
        "Modo Offline (solo caché local EUR)" if sin_red else "con red Binance/BCE",
    )
    try:
        rec = ejecutar_reconciliacion(
            db,
            progreso_callback=lambda a, t, d: _reportar_progreso(
                1, "Reconciliación API + CSV", 0.0, 15.0, a, t, d
            ),
        )
        with ClienteBinance() as cliente:
            val = valorar_transacciones_eur(
                db,
                cliente_binance=cliente,
                permitir_red=not sin_red,
                progreso_callback=lambda a, t, d: _reportar_progreso(
                    2, "Valoración Histórica EUR", 15.0, 70.0, a, t, d
                ),
            )
        fifo = recalcular_fiscal_fifo(
            db,
            progreso_callback=lambda a, t, d: _reportar_progreso(
                3, "Motor Fiscal FIFO AEAT", 85.0, 15.0, a, t, d
            ),
        )
        resultado = {"reconciliacion": rec, "valoracion_eur": val, "fifo": fifo}
        transcurrido = max(0, int(time.monotonic() - inicio_mono))
        with _lock_recalculo:
            _estado_recalculo["en_curso"] = False
            _estado_recalculo["porcentaje"] = 100.0
            _estado_recalculo["fase_actual_indice"] = 3
            _estado_recalculo["fase_actual_nombre"] = "Consolidación completada"
            _estado_recalculo["detalle_actual"] = (
                f"Transacciones unificadas: {rec['total_unificadas']} "
                f"(Conciliadas API+CSV: {rec['conciliadas_api_csv']}, Solo API: {rec['solo_api']}, Solo CSV: {rec['solo_csv']}) · "
                f"Valoradas EUR: {val['valoradas_eur']} · "
                f"Transmisiones FIFO: {fifo['total_transmisiones_fifo']} (Huecos: {fifo['huecos_fifo']})."
            )
            _estado_recalculo["transcurrido_seg"] = transcurrido
            _estado_recalculo["restante_estimado_seg"] = 0
            _estado_recalculo["resultado"] = resultado
            _estado_recalculo["actualizado_en"] = ahora_madrid().strftime("%d/%m/%Y %H:%M:%S")
        logger.info(
            "[CONSOLIDACIÓN] Completada en %s: %d unificadas · %d valoradas EUR (%d sin cotización) · %d transmisiones FIFO (%d huecos).",
            _formatear_duracion(transcurrido),
            rec["total_unificadas"],
            val["valoradas_eur"],
            val["sin_cotizacion"],
            fifo["total_transmisiones_fifo"],
            fifo["huecos_fifo"],
        )
        return resultado
    except Exception as exc:
        transcurrido = max(0, int(time.monotonic() - inicio_mono))
        with _lock_recalculo:
            _estado_recalculo["en_curso"] = False
            _estado_recalculo["error"] = str(exc)
            _estado_recalculo["detalle_actual"] = f"Error durante el recálculo: {exc}"
            _estado_recalculo["transcurrido_seg"] = transcurrido
            _estado_recalculo["actualizado_en"] = ahora_madrid().strftime("%d/%m/%Y %H:%M:%S")
        logger.error("[CONSOLIDACIÓN] Error tras %s: %s", _formatear_duracion(transcurrido), exc)
        raise


def _tarea_recalculo_en_segundo_plano(sin_red: bool) -> None:
    try:
        with SessionLocal() as db:
            _ejecutar_pipeline_con_progreso(db, sin_red=sin_red)
    except Exception:
        pass


@router.get("/ingesta/boveda", response_class=HTMLResponse)
def fragmento_tabla_boveda(
    request: Request,
    pagina: int = Query(default=1, ge=1),
    tamano: int = Query(default=5, ge=1, le=50),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Devuelve la tabla paginada de archivos custodiados en la bóveda SHA-256."""
    return templates.TemplateResponse(
        request=request,
        name="fragments/tabla_boveda.html",
        context=construir_contexto_boveda(db, pagina=pagina, tamano=tamano),
    )


@router.get("/proceso/estado")
def consultar_estado_recalculo(request: Request):
    """Devuelve el progreso del pipeline de consolidación, valoración EUR y FIFO."""
    ctx = construir_contexto_estado_recalculo()
    if "HX-Request" in request.headers:
        return templates.TemplateResponse(
            request=request,
            name="fragments/estado_recalculo.html",
            context=ctx,
        )
    return ctx["recalculo"]


@router.post("/proceso/recalcular")
def recalcular_pipeline_completo(
    request: Request,
    background_tasks: BackgroundTasks,
    sin_red: bool = Form(default=False),
    segundo_plano: bool = Form(default=False),
    db: Session = Depends(get_db),
):
    """Ejecuta reconciliación API+CSV, valoración en EUR y recálculo estricto FIFO AEAT."""
    if segundo_plano:
        with _lock_recalculo:
            if not _estado_recalculo["en_curso"]:
                _estado_recalculo["en_curso"] = True
                _estado_recalculo["porcentaje"] = 1.0
                _estado_recalculo["fase_actual_indice"] = 1
                _estado_recalculo["fase_actual_nombre"] = "Iniciando consolidación"
                _estado_recalculo["detalle_actual"] = "Preparando reconciliación API + CSV..."
                _estado_recalculo["transcurrido_seg"] = 0
                _estado_recalculo["restante_estimado_seg"] = None
                _estado_recalculo["resultado"] = None
                _estado_recalculo["error"] = None
                _estado_recalculo["actualizado_en"] = ahora_madrid().strftime("%d/%m/%Y %H:%M:%S")
                background_tasks.add_task(_tarea_recalculo_en_segundo_plano, sin_red)

        if "HX-Request" in request.headers:
            return templates.TemplateResponse(
                request=request,
                name="fragments/estado_recalculo.html",
                context=construir_contexto_estado_recalculo(),
            )
        return JSONResponse({"ok": True, "en_curso": True})

    resultado = _ejecutar_pipeline_con_progreso(db, sin_red=sin_red)

    if "HX-Request" in request.headers:
        return templates.TemplateResponse(
            request=request,
            name="fragments/estado_recalculo.html",
            context=construir_contexto_estado_recalculo(),
        )

    return resultado
