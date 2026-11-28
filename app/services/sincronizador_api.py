"""Sincronización exhaustiva de historial desde todos los endpoints Read-Only de Binance."""

from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
import json
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import ahora_madrid, obtener_configuracion
from app.models.boveda import EstadoSincronizacion
from app.models.fiscal import InstantaneaSaldo
from app.models.transacciones import ApunteCsvMayor, EventoApiCrudo
from app.services.boveda_documental import archivar_json_api
from app.services.cliente_binance import ClienteBinance, ErrorApiBinance

MONEDAS_COTIZADAS_BASE = ("EUR", "USDT", "USDC", "BUSD", "BTC", "ETH", "BNB", "FDUSD", "TUSD")
MILISEGUNDOS_DIA = 86_400_000

CATALOGO_FASES_SYNC: dict[str, dict[str, Any]] = {
    "SALDOS": {"nombre": "Saldos Actuales (Spot, Funding, Earn)", "peso": 1.0},
    "DEPOSIT_CRIPTO": {"nombre": "Depósitos Cripto", "peso": 1.5},
    "WITHDRAW_CRIPTO": {"nombre": "Retiros Cripto", "peso": 1.5},
    "DIVIDENDOS": {"nombre": "Dividendos, Launchpool y Airdrops", "peso": 1.5},
    "DUST": {"nombre": "Conversiones de Polvo (Dust a BNB)", "peso": 1.5},
    "CONVERT": {"nombre": "Operaciones Convert", "peso": 2.5},
    "REBATES": {"nombre": "Reembolsos de Comisiones (Rebates)", "peso": 2.5},
    "FIAT_ORDERS_DEP": {"nombre": "Depósitos Fiat (SEPA / Transferencia)", "peso": 1.5},
    "FIAT_ORDERS_WIT": {"nombre": "Retiros Fiat (SEPA / Transferencia)", "peso": 1.5},
    "FIAT_PAY_BUY": {"nombre": "Compras Cripto con Tarjeta", "peso": 1.5},
    "FIAT_PAY_SELL": {"nombre": "Ventas Cripto a Tarjeta", "peso": 1.5},
    "EARN_FLEX_REWARDS": {"nombre": "Recompensas Simple Earn Flexible", "peso": 2.5},
    "EARN_LOCK_REWARDS": {"nombre": "Recompensas Simple Earn Bloqueado", "peso": 1.5},
    "SPOT_TRADES": {"nombre": "Historial Spot Trades (fromId=0)", "peso": 6.0},
}


class _MonitorProgresoSync:
    """Rastrea el avance ponderado por fases, ventanas y pares para UI/telemetría."""

    def __init__(
        self,
        fases_activas: list[str],
        cliente: ClienteBinance,
        callback: Callable[[dict[str, Any]], None] | None,
    ) -> None:
        self._cliente = cliente
        self._callback = callback
        self._inicio_mono = time.monotonic()
        self._fases_orden = fases_activas
        self._peso_total = sum(float(CATALOGO_FASES_SYNC[f]["peso"]) for f in fases_activas) or 1.0
        self._indice_actual = 0
        self._fase_actual = fases_activas[0] if fases_activas else ""
        self._fases: dict[str, dict[str, Any]] = {
            clave: {
                "clave": clave,
                "nombre": CATALOGO_FASES_SYNC[clave]["nombre"],
                "peso": float(CATALOGO_FASES_SYNC[clave]["peso"]),
                "estado": "pendiente",
                "detalle": "En cola",
                "eventos_nuevos": 0,
                "porcentaje_fase": 0.0,
            }
            for clave in fases_activas
        }

    def iniciar_fase(self, clave: str, detalle: str) -> None:
        if clave not in self._fases:
            return
        self._fase_actual = clave
        self._indice_actual = self._fases_orden.index(clave) + 1
        fase = self._fases[clave]
        fase["estado"] = "en_curso"
        fase["detalle"] = detalle
        self._emitir(detalle)

    def actualizar_fase(
        self,
        clave: str,
        fraccion: float,
        detalle: str,
        eventos_nuevos: int = 0,
    ) -> None:
        if clave not in self._fases:
            return
        fase = self._fases[clave]
        fase["porcentaje_fase"] = round(max(0.0, min(1.0, fraccion)) * 100.0, 1)
        fase["detalle"] = detalle
        fase["eventos_nuevos"] = eventos_nuevos
        self._emitir(detalle)

    def completar_fase(
        self,
        clave: str,
        detalle: str,
        eventos_nuevos: int = 0,
        estado: str = "completado",
    ) -> None:
        if clave not in self._fases:
            return
        fase = self._fases[clave]
        fase["estado"] = estado
        fase["porcentaje_fase"] = 100.0
        fase["detalle"] = detalle
        fase["eventos_nuevos"] = eventos_nuevos
        self._emitir(detalle)

    def notificar_espera(self, motivo: str) -> None:
        if self._fase_actual in self._fases:
            self._fases[self._fase_actual]["detalle"] = motivo
        self._emitir(motivo)

    def _emitir(self, detalle_actual: str) -> None:
        if self._callback is None:
            return

        peso_acumulado = 0.0
        eventos_totales = 0
        for fase in self._fases.values():
            eventos_totales += int(fase["eventos_nuevos"])
            if fase["estado"] in {"completado", "aviso", "omitido"}:
                peso_acumulado += fase["peso"]
            elif fase["estado"] == "en_curso":
                peso_acumulado += fase["peso"] * (float(fase["porcentaje_fase"]) / 100.0)

        porcentaje = round(min(100.0, (peso_acumulado / self._peso_total) * 100.0), 1)
        transcurrido = max(0, int(time.monotonic() - self._inicio_mono))
        restante_est: int | None = None
        if 3.0 <= porcentaje < 100.0 and transcurrido >= 2:
            restante_est = max(1, int(transcurrido * (100.0 - porcentaje) / porcentaje))

        fase_info = self._fases.get(self._fase_actual, {})
        self._callback(
            {
                "porcentaje": porcentaje,
                "fase_actual_indice": self._indice_actual,
                "total_fases": len(self._fases_orden),
                "fase_actual_clave": self._fase_actual,
                "fase_actual_nombre": fase_info.get("nombre", ""),
                "detalle_actual": detalle_actual,
                "transcurrido_seg": transcurrido,
                "restante_estimado_seg": restante_est,
                "peticiones_api": self._cliente.total_peticiones,
                "peso_api_1m": self._cliente.ultimo_peso_1m,
                "peso_uid_1m": self._cliente.ultimo_peso_uid_1m,
                "eventos_nuevos_sesion": eventos_totales,
                "fases": [
                    {
                        "clave": f["clave"],
                        "nombre": f["nombre"],
                        "estado": f["estado"],
                        "detalle": f["detalle"],
                        "eventos_nuevos": f["eventos_nuevos"],
                        "porcentaje_fase": f["porcentaje_fase"],
                    }
                    for f in self._fases.values()
                ],
            }
        )


def _ms_a_datetime_utc(timestamp_ms: int | float | str) -> datetime:
    valor = float(timestamp_ms)
    if valor > 10_000_000_000:
        valor = valor / 1000.0
    return datetime.fromtimestamp(valor, tz=UTC).replace(tzinfo=None)


def _datetime_a_ms(dt: datetime) -> int:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return int(dt.timestamp() * 1000)


def _parsear_fecha_iso_utc(fecha_str: str) -> datetime:
    dt = datetime.fromisoformat(fecha_str)
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC).replace(tzinfo=None)
    return dt


def _guardar_evento_api(
    db: Session,
    dominio: str,
    clave_unica: str,
    fecha_utc: datetime,
    payload: dict[str, Any],
    archivo_boveda_id: int | None,
) -> bool:
    """Inserta un evento API de forma idempotente; devuelve True si es nuevo."""
    # Comprueba primero objetos aún no volcados en la sesión (autoflush=False)
    for pendiente in db.new:
        if isinstance(pendiente, EventoApiCrudo) and pendiente.clave_unica_nativa == clave_unica:
            return False

    existente = db.scalar(
        select(EventoApiCrudo.id).where(EventoApiCrudo.clave_unica_nativa == clave_unica)
    )
    if existente is not None:
        return False

    evento = EventoApiCrudo(
        dominio=dominio,
        clave_unica_nativa=clave_unica,
        fecha_utc=fecha_utc,
        datos_json=json.dumps(payload, ensure_ascii=False),
        archivo_boveda_id=archivo_boveda_id,
        conciliado=False,
        creado_en_madrid=ahora_madrid().isoformat(),
    )
    db.add(evento)
    return True


def _obtener_o_crear_estado(db: Session, dominio: str, clave_curso: str) -> EstadoSincronizacion:
    estado = db.scalar(
        select(EstadoSincronizacion).where(
            EstadoSincronizacion.dominio == dominio,
            EstadoSincronizacion.clave_curso == clave_curso,
        )
    )
    if estado is None:
        estado = EstadoSincronizacion(
            dominio=dominio,
            clave_curso=clave_curso,
            actualizado_en_madrid=ahora_madrid().isoformat(),
        )
        db.add(estado)
        db.flush()
    return estado


def _actualizar_estado(
    db: Session,
    estado: EstadoSincronizacion,
    ultimo_id: int | None = None,
    ultimo_ts_ms: int | None = None,
    nuevos: int = 0,
    completado: bool = False,
) -> None:
    if ultimo_id is not None:
        estado.ultimo_id = ultimo_id
    if ultimo_ts_ms is not None:
        estado.ultimo_timestamp_ms = ultimo_ts_ms
    estado.total_registros += nuevos
    estado.completado = completado
    estado.actualizado_en_madrid = ahora_madrid().isoformat()
    db.commit()


def _capturar_instantanea_saldos(db: Session, cliente: ClienteBinance) -> dict[str, Decimal]:
    """Consulta saldos actuales en Spot, Funding y Simple Earn para auditoría."""
    saldos_spot: dict[str, Decimal] = {}
    saldos_funding: dict[str, Decimal] = {}
    saldos_earn: dict[str, Decimal] = {}

    cuenta = cliente.solicitar_firmado("GET", "/api/v3/account")
    archivar_json_api(db, "SNAPSHOT_SPOT", "account", cuenta)
    for item in cuenta.get("balances", []):
        moneda = str(item.get("asset", "")).upper()
        total = Decimal(str(item.get("free", "0"))) + Decimal(str(item.get("locked", "0")))
        if total > 0 or moneda in MONEDAS_COTIZADAS_BASE:
            saldos_spot[moneda] = total

    try:
        funding = cliente.solicitar_firmado("POST", "/sapi/v1/asset/get-funding-asset")
        archivar_json_api(db, "SNAPSHOT_FUNDING", "funding", funding)
        if isinstance(funding, list):
            for item in funding:
                moneda = str(item.get("asset", "")).upper()
                total = (
                    Decimal(str(item.get("free", "0")))
                    + Decimal(str(item.get("locked", "0")))
                    + Decimal(str(item.get("freeze", "0")))
                )
                if total > 0:
                    saldos_funding[moneda] = saldos_funding.get(moneda, Decimal("0")) + total
    except ErrorApiBinance:
        pass

    for ruta_earn, clave in [
        ("/sapi/v1/simple-earn/flexible/position", "rows"),
        ("/sapi/v1/simple-earn/locked/position", "rows"),
    ]:
        try:
            datos_earn = cliente.solicitar_firmado("GET", ruta_earn, {"size": 100})
            archivar_json_api(db, "SNAPSHOT_EARN", ruta_earn.split("/")[-2], datos_earn)
            for item in datos_earn.get(clave, []) if isinstance(datos_earn, dict) else []:
                moneda = str(item.get("asset", "")).upper()
                cantidad = Decimal(str(item.get("totalAmount") or item.get("amount") or "0"))
                if cantidad > 0:
                    saldos_earn[moneda] = saldos_earn.get(moneda, Decimal("0")) + cantidad
        except ErrorApiBinance:
            pass

    todas_monedas = sorted(set(saldos_spot) | set(saldos_funding) | set(saldos_earn))
    ahora_str = ahora_madrid().isoformat()
    totales: dict[str, Decimal] = {}
    for moneda in todas_monedas:
        sp = saldos_spot.get(moneda, Decimal("0"))
        fu = saldos_funding.get(moneda, Decimal("0"))
        ea = saldos_earn.get(moneda, Decimal("0"))
        tot = sp + fu + ea
        totales[moneda] = tot
        existente = db.scalar(select(InstantaneaSaldo).where(InstantaneaSaldo.moneda == moneda))
        if existente is None:
            existente = InstantaneaSaldo(moneda=moneda, capturado_en_madrid=ahora_str)
            db.add(existente)
        existente.saldo_spot = sp
        existente.saldo_funding = fu
        existente.saldo_earn = ea
        existente.saldo_total_api = tot
        existente.capturado_en_madrid = ahora_str

    db.commit()
    return totales


def _iterar_ventanas_ms(inicio_ms: int, fin_ms: int, dias_ventana: int) -> list[tuple[int, int]]:
    paso = dias_ventana * MILISEGUNDOS_DIA
    ventanas: list[tuple[int, int]] = []
    cursor = inicio_ms
    while cursor < fin_ms:
        siguiente = min(cursor + paso - 1, fin_ms)
        ventanas.append((cursor, siguiente))
        cursor = siguiente + 1
    return ventanas


def _formato_fecha_corta(ms: int) -> str:
    return _ms_a_datetime_utc(ms).strftime("%d/%m/%Y")


def _sincronizar_ventanas_temporales(
    db: Session,
    cliente: ClienteBinance,
    dominio: str,
    ruta: str,
    dias_ventana: int,
    inicio_ms: int,
    fin_ms: int,
    extractor_items: Any,
    params_base: dict[str, Any] | None = None,
    campo_start: str = "startTime",
    campo_end: str = "endTime",
    soporta_paginacion: bool = False,
    campo_pagina: str = "page",
    campo_tamano: str = "rows",
    tamano_pagina: int = 100,
    pausa_entre_peticiones_seg: float = 0.0,
    monitor: _MonitorProgresoSync | None = None,
) -> int:
    estado = _obtener_o_crear_estado(db, dominio, "GLOBAL")
    if estado.ultimo_timestamp_ms is not None and estado.ultimo_timestamp_ms >= inicio_ms:
        cursor_inicio = estado.ultimo_timestamp_ms + 1
    else:
        cursor_inicio = inicio_ms

    ventanas = _iterar_ventanas_ms(cursor_inicio, fin_ms, dias_ventana)
    total_ventanas = len(ventanas)
    total_nuevos = 0

    if total_ventanas == 0:
        _actualizar_estado(db, estado, ultimo_ts_ms=fin_ms, nuevos=0, completado=True)
        if monitor is not None:
            monitor.completar_fase(dominio, "Al día (sin ventanas pendientes)", eventos_nuevos=0)
        return 0

    for idx_v, (v_ini, v_fin) in enumerate(ventanas, start=1):
        pagina = 1
        idx_ventana = 0
        nuevos_ventana = 0
        conteo_firmas: dict[str, int] = defaultdict(int)
        rango_txt = f"{_formato_fecha_corta(v_ini)} -> {_formato_fecha_corta(v_fin)}"

        while True:
            if monitor is not None:
                monitor.actualizar_fase(
                    dominio,
                    (idx_v - 1) / total_ventanas,
                    f"Ventana {idx_v}/{total_ventanas} ({rango_txt}) · Pág. {pagina}",
                    eventos_nuevos=total_nuevos,
                )

            params: dict[str, Any] = dict(params_base or {})
            params[campo_start] = v_ini
            params[campo_end] = v_fin
            if soporta_paginacion:
                params[campo_pagina] = pagina
                params[campo_tamano] = tamano_pagina

            respuesta = cliente.solicitar_firmado("GET", ruta, params)
            if pausa_entre_peticiones_seg > 0 and not cliente._es_mock:
                time.sleep(pausa_entre_peticiones_seg)
            items = extractor_items(respuesta)
            if not items:
                break

            etiqueta = f"{v_ini}_{v_fin}_p{pagina}"
            archivo = archivar_json_api(
                db,
                dominio=dominio,
                etiqueta=etiqueta,
                datos=items,
                rango_desde_utc=_ms_a_datetime_utc(v_ini).isoformat(),
                rango_hasta_utc=_ms_a_datetime_utc(v_fin).isoformat(),
            )
            nuevos_lote = 0
            for item in items:
                clave_unica, fecha_utc = _extraer_identidad_evento(
                    dominio,
                    item,
                    v_ini,
                    idx_ventana,
                    conteo_firmas=conteo_firmas,
                )
                idx_ventana += 1
                if _guardar_evento_api(db, dominio, clave_unica, fecha_utc, item, archivo.id):
                    nuevos_lote += 1
            nuevos_ventana += nuevos_lote
            total_nuevos += nuevos_lote

            if not soporta_paginacion or len(items) < tamano_pagina:
                break
            pagina += 1

        _actualizar_estado(db, estado, ultimo_ts_ms=v_fin, nuevos=nuevos_ventana, completado=False)
        if monitor is not None:
            monitor.actualizar_fase(
                dominio,
                idx_v / total_ventanas,
                f"Ventana {idx_v}/{total_ventanas} ({rango_txt}) completada",
                eventos_nuevos=total_nuevos,
            )

    _actualizar_estado(db, estado, ultimo_ts_ms=fin_ms, nuevos=0, completado=True)
    if monitor is not None:
        monitor.completar_fase(
            dominio,
            f"Completado ({total_ventanas} ventanas · {total_nuevos} nuevos)",
            eventos_nuevos=total_nuevos,
        )
    return total_nuevos


def _extraer_identidad_evento(
    dominio: str,
    item: dict[str, Any],
    fallback_ms: int,
    idx: int,
    conteo_firmas: dict[str, int] | None = None,
) -> tuple[str, datetime]:
    """Deriva clave única idempotente y timestamp UTC normalizado por tipo de endpoint."""
    ts_raw = (
        item.get("time")
        or item.get("insertTime")
        or item.get("createTime")
        or item.get("operateTime")
        or item.get("divTime")
        or item.get("updateTime")
        or item.get("transactionTime")
        or fallback_ms
    )
    if isinstance(ts_raw, str) and "-" in ts_raw:
        fecha_utc = datetime.fromisoformat(ts_raw.replace("Z", "+00:00")).astimezone(UTC).replace(tzinfo=None)
    else:
        fecha_utc = _ms_a_datetime_utc(ts_raw)

    if dominio == "DEPOSIT_CRIPTO":
        id_nativo = item.get("id") or f"{item.get('txId')}:{item.get('insertTime')}"
    elif dominio == "WITHDRAW_CRIPTO":
        id_nativo = item.get("id") or f"{item.get('txId')}:{item.get('applyTime')}"
    elif dominio == "CONVERT":
        id_nativo = item.get("orderId") or item.get("quoteId") or f"{ts_raw}:{idx}"
    elif dominio in {"FIAT_ORDERS_DEP", "FIAT_ORDERS_WIT", "FIAT_PAY_BUY", "FIAT_PAY_SELL"}:
        id_nativo = item.get("orderNo") or f"{ts_raw}:{idx}"
    elif dominio == "DIVIDENDOS":
        id_nativo = item.get("tranId") or item.get("id") or f"{ts_raw}:{item.get('asset')}:{idx}"
    elif dominio == "DUST":
        id_nativo = item.get("transId") or f"{item.get('operateTime')}:{idx}"
    elif dominio == "REBATES":
        # Binance taxQuery carece de ID único y puede emitir múltiples rebates idénticos en el mismo segundo
        firma = f"{item.get('asset')}:{item.get('type')}:{item.get('updateTime')}:{item.get('amount')}"
        if conteo_firmas is not None:
            ocurrencia = conteo_firmas[firma]
            conteo_firmas[firma] = ocurrencia + 1
        else:
            ocurrencia = idx
        id_nativo = f"{firma}:{ocurrencia}"
    else:
        id_nativo = (
            item.get("id")
            or item.get("tranId")
            or f"{item.get('asset')}:{ts_raw}:{item.get('amount') or item.get('rewards')}:{idx}"
        )

    return f"{dominio}:{id_nativo}", fecha_utc


def _descubrir_simbolos_spot(
    db: Session,
    cliente: ClienteBinance,
    monedas_conocidas: set[str],
    simbolos_extra: list[str] | None = None,
) -> list[str]:
    """Cruza las monedas históricas detectadas contra exchangeInfo para no consultar miles de pares inútiles."""
    simbolos_objetivo: set[str] = {s.strip().upper() for s in (simbolos_extra or []) if s.strip()}

    # Añadir monedas vistas previamente en CSV o en eventos API ya almacenados
    monedas_csv = db.scalars(select(ApunteCsvMayor.moneda).distinct()).all()
    for m in monedas_csv:
        if m:
            monedas_conocidas.add(m.upper())

    monedas_conocidas.update({"BTC", "ETH", "BNB", "EUR", "USDT", "USDC", "BUSD"})

    info = cliente.obtener_exchange_info()
    for s_info in info.get("symbols", []):
        simbolo = str(s_info.get("symbol", "")).upper()
        base = str(s_info.get("baseAsset", "")).upper()
        quote = str(s_info.get("quoteAsset", "")).upper()
        if base in monedas_conocidas and quote in monedas_conocidas and base != quote:
            simbolos_objetivo.add(simbolo)

    return sorted(simbolos_objetivo)


def _sincronizar_spot_trades(
    db: Session,
    cliente: ClienteBinance,
    simbolos: list[str],
    monitor: _MonitorProgresoSync | None = None,
) -> int:
    """Extrae todo el histórico Spot símbolo a símbolo mediante paginación fromId=0."""
    total_nuevos = 0
    total_simbolos = len(simbolos)
    if total_simbolos == 0:
        if monitor is not None:
            monitor.completar_fase("SPOT_TRADES", "Sin pares Spot pendientes", eventos_nuevos=0)
        return 0

    for idx_s, simbolo in enumerate(simbolos, start=1):
        estado = _obtener_o_crear_estado(db, "SPOT_TRADES", simbolo)
        from_id = (estado.ultimo_id + 1) if estado.ultimo_id is not None else 0

        while True:
            if monitor is not None:
                monitor.actualizar_fase(
                    "SPOT_TRADES",
                    (idx_s - 1) / total_simbolos,
                    f"Par {simbolo} ({idx_s}/{total_simbolos}) · fromId={from_id}",
                    eventos_nuevos=total_nuevos,
                )

            lote = cliente.solicitar_firmado(
                "GET",
                "/api/v3/myTrades",
                {"symbol": simbolo, "fromId": from_id, "limit": 1000},
            )
            if not isinstance(lote, list) or not lote:
                _actualizar_estado(db, estado, completado=True)
                break

            archivo = archivar_json_api(
                db,
                dominio="SPOT_TRADES",
                etiqueta=f"{simbolo}_from_{from_id}",
                datos=lote,
                rango_desde_utc=_ms_a_datetime_utc(lote[0]["time"]).isoformat(),
                rango_hasta_utc=_ms_a_datetime_utc(lote[-1]["time"]).isoformat(),
            )
            nuevos_lote = 0
            for trade in lote:
                clave = f"SPOT:{simbolo}:{trade['id']}"
                fecha_utc = _ms_a_datetime_utc(trade["time"])
                payload = dict(trade)
                payload.setdefault("symbol", simbolo)
                if _guardar_evento_api(db, "SPOT_TRADES", clave, fecha_utc, payload, archivo.id):
                    nuevos_lote += 1

            total_nuevos += nuevos_lote
            ultimo_id = int(lote[-1]["id"])
            fin_simbolo = len(lote) < 1000
            _actualizar_estado(
                db,
                estado,
                ultimo_id=ultimo_id,
                nuevos=nuevos_lote,
                completado=fin_simbolo,
            )
            if fin_simbolo:
                break
            from_id = ultimo_id + 1

        if monitor is not None:
            monitor.actualizar_fase(
                "SPOT_TRADES",
                idx_s / total_simbolos,
                f"Pares procesados: {idx_s}/{total_simbolos} ({simbolo})",
                eventos_nuevos=total_nuevos,
            )

    if monitor is not None:
        monitor.completar_fase(
            "SPOT_TRADES",
            f"Completado ({total_simbolos} pares · {total_nuevos} operaciones nuevas)",
            eventos_nuevos=total_nuevos,
        )
    return total_nuevos


def ejecutar_sincronizacion_completa(
    db: Session,
    cliente: ClienteBinance,
    fecha_inicio: str | None = None,
    incluir_spot: bool = True,
    incluir_earn: bool = True,
    incluir_fiat: bool = True,
    simbolos_extra: list[str] | None = None,
    progreso_callback: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Orquesta la descarga Read-Only completa y resiliente de la cuenta de Binance."""
    cfg = obtener_configuracion()
    cliente.validar_credenciales_configuradas()
    cliente.sincronizar_reloj_servidor()

    dt_inicio = _parsear_fecha_iso_utc(fecha_inicio or cfg.FECHA_INICIO_HISTORIAL)
    inicio_ms = _datetime_a_ms(dt_inicio)
    fin_ms = _datetime_a_ms(datetime.now(UTC).replace(tzinfo=None))

    fases_activas = [
        "SALDOS",
        "DEPOSIT_CRIPTO",
        "WITHDRAW_CRIPTO",
        "DIVIDENDOS",
        "DUST",
        "CONVERT",
        "REBATES",
    ]
    if incluir_fiat:
        fases_activas.extend(["FIAT_ORDERS_DEP", "FIAT_ORDERS_WIT", "FIAT_PAY_BUY", "FIAT_PAY_SELL"])
    if incluir_earn:
        fases_activas.extend(["EARN_FLEX_REWARDS", "EARN_LOCK_REWARDS"])
    if incluir_spot:
        fases_activas.append("SPOT_TRADES")

    monitor = _MonitorProgresoSync(fases_activas, cliente, progreso_callback)
    callback_espera_previo = cliente.on_espera

    def _on_espera_combinado(motivo: str) -> None:
        monitor.notificar_espera(motivo)
        if callback_espera_previo is not None:
            callback_espera_previo(motivo)

    cliente.on_espera = _on_espera_combinado
    resumen: dict[str, int] = {}
    advertencias: list[str] = []

    try:
        return _ejecutar_fases_sincronizacion(
            db=db,
            cliente=cliente,
            inicio_ms=inicio_ms,
            fin_ms=fin_ms,
            incluir_spot=incluir_spot,
            incluir_earn=incluir_earn,
            incluir_fiat=incluir_fiat,
            simbolos_extra=simbolos_extra,
            monitor=monitor,
            resumen=resumen,
            advertencias=advertencias,
        )
    finally:
        cliente.on_espera = callback_espera_previo


def _ejecutar_fases_sincronizacion(
    db: Session,
    cliente: ClienteBinance,
    inicio_ms: int,
    fin_ms: int,
    incluir_spot: bool,
    incluir_earn: bool,
    incluir_fiat: bool,
    simbolos_extra: list[str] | None,
    monitor: _MonitorProgresoSync,
    resumen: dict[str, int],
    advertencias: list[str],
) -> dict[str, Any]:

    monitor.iniciar_fase("SALDOS", "Consultando saldos actuales Spot, Funding y Earn...")
    saldos = _capturar_instantanea_saldos(db, cliente)
    monedas_vistas = set(saldos.keys())
    monitor.completar_fase("SALDOS", f"{len(saldos)} activos en instantánea actual")

    inicio_rebates = max(inicio_ms, _datetime_a_ms(datetime(2020, 6, 10)))
    especificaciones_ventanas: list[dict[str, Any]] = [
        {
            "dominio": "DEPOSIT_CRIPTO",
            "aviso": "Depósitos cripto omitidos",
            "ruta": "/sapi/v1/capital/deposit/hisrec",
            "dias_ventana": 90,
            "inicio": inicio_ms,
            "extractor": lambda r: r if isinstance(r, list) else [],
        },
        {
            "dominio": "WITHDRAW_CRIPTO",
            "aviso": "Retiros cripto omitidos",
            "ruta": "/sapi/v1/capital/withdraw/history",
            "dias_ventana": 90,
            "inicio": inicio_ms,
            "extractor": lambda r: r if isinstance(r, list) else [],
        },
        {
            "dominio": "DIVIDENDOS",
            "aviso": "Dividendos omitidos",
            "ruta": "/sapi/v1/asset/assetDividend",
            "dias_ventana": 90,
            "inicio": inicio_ms,
            "extractor": lambda r: r.get("rows", []) if isinstance(r, dict) else [],
            "params_base": {"limit": 500},
        },
        {
            "dominio": "DUST",
            "aviso": "Conversiones polvo (Dust) omitidas",
            "ruta": "/sapi/v1/asset/dribblet",
            "dias_ventana": 90,
            "inicio": inicio_ms,
            "extractor": lambda r: r.get("userAssetDribblets", []) if isinstance(r, dict) else [],
        },
        {
            "dominio": "CONVERT",
            "aviso": "Convert omitido",
            "ruta": "/sapi/v1/convert/tradeFlow",
            "dias_ventana": 30,
            "inicio": inicio_ms,
            "extractor": lambda r: r.get("list", []) if isinstance(r, dict) else [],
            "params_base": {"limit": 1000},
        },
        {
            "dominio": "REBATES",
            "aviso": "Rebates omitidos",
            "ruta": "/sapi/v1/rebate/taxQuery",
            "dias_ventana": 30,
            "inicio": inicio_rebates,
            "extractor": lambda r: r.get("data", {}).get("data", []) if isinstance(r, dict) else [],
            "soporta_paginacion": True,
            "campo_pagina": "page",
            "campo_tamano": "limit",
            "tamano_pagina": 200,
            "pausa_seg": 4.1,
        },
    ]

    if incluir_fiat:
        for tipo, dom in [("0", "FIAT_ORDERS_DEP"), ("1", "FIAT_ORDERS_WIT")]:
            especificaciones_ventanas.append(
                {
                    "dominio": dom,
                    "aviso": f"{dom} omitido",
                    "ruta": "/sapi/v1/fiat/orders",
                    "dias_ventana": 90,
                    "inicio": inicio_ms,
                    "extractor": lambda r: r.get("data", []) if isinstance(r, dict) else [],
                    "params_base": {"transactionType": tipo},
                    "campo_start": "beginTime",
                    "campo_end": "endTime",
                    "soporta_paginacion": True,
                    "campo_pagina": "page",
                    "campo_tamano": "rows",
                    "tamano_pagina": 500,
                    "pausa_seg": 1.0,
                }
            )
        for tipo, dom in [("0", "FIAT_PAY_BUY"), ("1", "FIAT_PAY_SELL")]:
            especificaciones_ventanas.append(
                {
                    "dominio": dom,
                    "aviso": f"{dom} omitido",
                    "ruta": "/sapi/v1/fiat/payments",
                    "dias_ventana": 90,
                    "inicio": inicio_ms,
                    "extractor": lambda r: r.get("data", []) if isinstance(r, dict) else [],
                    "params_base": {"transactionType": tipo},
                    "campo_start": "beginTime",
                    "campo_end": "endTime",
                    "soporta_paginacion": True,
                    "campo_pagina": "page",
                    "campo_tamano": "rows",
                    "tamano_pagina": 500,
                }
            )

    if incluir_earn:
        for dom, ruta, ventana, extra in [
            ("EARN_FLEX_REWARDS", "/sapi/v1/simple-earn/flexible/history/rewardsRecord", 30, {"type": "ALL"}),
            # Binance impone máximo 30 días también para Simple Earn Locked (-6021)
            ("EARN_LOCK_REWARDS", "/sapi/v1/simple-earn/locked/history/rewardsRecord", 30, {}),
        ]:
            especificaciones_ventanas.append(
                {
                    "dominio": dom,
                    "aviso": f"{dom} omitido",
                    "ruta": ruta,
                    "dias_ventana": ventana,
                    "inicio": inicio_ms,
                    "extractor": lambda r: r.get("rows", []) if isinstance(r, dict) else [],
                    "params_base": extra,
                    "soporta_paginacion": True,
                    "campo_pagina": "current",
                    "campo_tamano": "size",
                    "tamano_pagina": 100,
                }
            )

    for esp in especificaciones_ventanas:
        dom = esp["dominio"]
        monitor.iniciar_fase(dom, "Calculando ventanas temporales pendientes...")
        try:
            resumen[dom] = _sincronizar_ventanas_temporales(
                db,
                cliente,
                dominio=dom,
                ruta=esp["ruta"],
                dias_ventana=esp["dias_ventana"],
                inicio_ms=esp["inicio"],
                fin_ms=fin_ms,
                extractor_items=esp["extractor"],
                params_base=esp.get("params_base"),
                campo_start=esp.get("campo_start", "startTime"),
                campo_end=esp.get("campo_end", "endTime"),
                soporta_paginacion=esp.get("soporta_paginacion", False),
                campo_pagina=esp.get("campo_pagina", "page"),
                campo_tamano=esp.get("campo_tamano", "rows"),
                tamano_pagina=esp.get("tamano_pagina", 100),
                pausa_entre_peticiones_seg=esp.get("pausa_seg", 0.0),
                monitor=monitor,
            )
        except ErrorApiBinance as exc:
            msg_adv = f"{esp['aviso']}: {exc}"
            advertencias.append(msg_adv)
            monitor.completar_fase(dom, f"Omitido por API: {exc}", estado="aviso")

    # Recolectar monedas descubiertas en todos los eventos API recién guardados
    eventos_previos = db.scalars(select(EventoApiCrudo)).all()
    for ev in eventos_previos:
        datos = json.loads(ev.datos_json)
        for campo in ("coin", "asset", "fiatCurrency", "cryptoCurrency", "fromAsset", "toAsset"):
            val = datos.get(campo)
            if isinstance(val, str) and val:
                monedas_vistas.add(val.upper())
        for detalle in datos.get("userAssetDribbletDetails", []) or []:
            from_a = detalle.get("fromAsset")
            if isinstance(from_a, str) and from_a:
                monedas_vistas.add(from_a.upper())

    if incluir_spot:
        monitor.iniciar_fase("SPOT_TRADES", "Descubriendo pares históricos en exchangeInfo...")
        try:
            simbolos = _descubrir_simbolos_spot(db, cliente, monedas_vistas, simbolos_extra)
            monitor.actualizar_fase(
                "SPOT_TRADES",
                0.0,
                f"{len(simbolos)} pares candidatos descubiertos. Iniciando descarga...",
            )
            resumen["SPOT_TRADES"] = _sincronizar_spot_trades(db, cliente, simbolos, monitor=monitor)
            resumen["SIMBOLOS_CONSULTADOS"] = len(simbolos)
        except ErrorApiBinance as exc:
            advertencias.append(f"Spot trades interrumpidos: {exc}")
            monitor.completar_fase("SPOT_TRADES", f"Interrumpido: {exc}", estado="aviso")

    return {
        "resumen_por_dominio": resumen,
        "total_nuevos": sum(v for k, v in resumen.items() if k != "SIMBOLOS_CONSULTADOS"),
        "advertencias": advertencias,
    }
