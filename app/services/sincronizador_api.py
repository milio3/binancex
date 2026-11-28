"""Sincronización exhaustiva de historial desde todos los endpoints Read-Only de Binance."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json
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
) -> int:
    estado = _obtener_o_crear_estado(db, dominio, "GLOBAL")
    cursor_inicio = max(inicio_ms, estado.ultimo_timestamp_ms or inicio_ms)
    total_nuevos = 0

    for v_ini, v_fin in _iterar_ventanas_ms(cursor_inicio, fin_ms, dias_ventana):
        pagina = 1
        while True:
            params: dict[str, Any] = dict(params_base or {})
            params[campo_start] = v_ini
            params[campo_end] = v_fin
            if soporta_paginacion:
                params[campo_pagina] = pagina
                params[campo_tamano] = tamano_pagina

            respuesta = cliente.solicitar_firmado("GET", ruta, params)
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
            for idx, item in enumerate(items):
                clave_unica, fecha_utc = _extraer_identidad_evento(dominio, item, v_ini, idx)
                if _guardar_evento_api(db, dominio, clave_unica, fecha_utc, item, archivo.id):
                    nuevos_lote += 1
            total_nuevos += nuevos_lote

            if not soporta_paginacion or len(items) < tamano_pagina:
                break
            pagina += 1

        _actualizar_estado(db, estado, ultimo_ts_ms=v_fin, nuevos=0, completado=False)

    _actualizar_estado(db, estado, ultimo_ts_ms=fin_ms, nuevos=total_nuevos, completado=True)
    return total_nuevos


def _extraer_identidad_evento(
    dominio: str,
    item: dict[str, Any],
    fallback_ms: int,
    idx: int,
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
        id_nativo = f"{item.get('asset')}:{item.get('type')}:{item.get('updateTime')}:{item.get('amount')}"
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
) -> int:
    """Extrae todo el histórico Spot símbolo a símbolo mediante paginación fromId=0."""
    total_nuevos = 0
    for simbolo in simbolos:
        estado = _obtener_o_crear_estado(db, "SPOT_TRADES", simbolo)
        from_id = (estado.ultimo_id + 1) if estado.ultimo_id is not None else 0

        while True:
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

    return total_nuevos


def ejecutar_sincronizacion_completa(
    db: Session,
    cliente: ClienteBinance,
    fecha_inicio: str | None = None,
    incluir_spot: bool = True,
    incluir_earn: bool = True,
    incluir_fiat: bool = True,
    simbolos_extra: list[str] | None = None,
) -> dict[str, Any]:
    """Orquesta la descarga Read-Only completa y resiliente de la cuenta de Binance."""
    cfg = obtener_configuracion()
    cliente.validar_credenciales_configuradas()
    cliente.sincronizar_reloj_servidor()

    dt_inicio = _parsear_fecha_iso_utc(fecha_inicio or cfg.FECHA_INICIO_HISTORIAL)
    inicio_ms = _datetime_a_ms(dt_inicio)
    fin_ms = _datetime_a_ms(datetime.now(UTC).replace(tzinfo=None))

    resumen: dict[str, int] = {}
    advertencias: list[str] = []

    saldos = _capturar_instantanea_saldos(db, cliente)
    monedas_vistas = set(saldos.keys())

    # 1. Depósitos y Retiros Cripto (además ayudan a descubrir monedas antiguas ya retiradas)
    try:
        resumen["DEPOSIT_CRIPTO"] = _sincronizar_ventanas_temporales(
            db,
            cliente,
            dominio="DEPOSIT_CRIPTO",
            ruta="/sapi/v1/capital/deposit/hisrec",
            dias_ventana=90,
            inicio_ms=inicio_ms,
            fin_ms=fin_ms,
            extractor_items=lambda r: r if isinstance(r, list) else [],
        )
        resumen["WITHDRAW_CRIPTO"] = _sincronizar_ventanas_temporales(
            db,
            cliente,
            dominio="WITHDRAW_CRIPTO",
            ruta="/sapi/v1/capital/withdraw/history",
            dias_ventana=90,
            inicio_ms=inicio_ms,
            fin_ms=fin_ms,
            extractor_items=lambda r: r if isinstance(r, list) else [],
        )
    except ErrorApiBinance as exc:
        advertencias.append(f"Depósitos/Retiros cripto omitidos: {exc}")

    # 2. Dividendos / Launchpool / Airdrops y Dust
    try:
        resumen["DIVIDENDOS"] = _sincronizar_ventanas_temporales(
            db,
            cliente,
            dominio="DIVIDENDOS",
            ruta="/sapi/v1/asset/assetDividend",
            dias_ventana=90,
            inicio_ms=inicio_ms,
            fin_ms=fin_ms,
            extractor_items=lambda r: r.get("rows", []) if isinstance(r, dict) else [],
            params_base={"limit": 500},
        )
    except ErrorApiBinance as exc:
        advertencias.append(f"Dividendos omitidos: {exc}")

    try:
        resumen["DUST"] = _sincronizar_ventanas_temporales(
            db,
            cliente,
            dominio="DUST",
            ruta="/sapi/v1/asset/dribblet",
            dias_ventana=90,
            inicio_ms=inicio_ms,
            fin_ms=fin_ms,
            extractor_items=lambda r: r.get("userAssetDribblets", []) if isinstance(r, dict) else [],
        )
    except ErrorApiBinance as exc:
        advertencias.append(f"Conversiones polvo (Dust) omitidas: {exc}")

    # 3. Convert y Rebates
    try:
        resumen["CONVERT"] = _sincronizar_ventanas_temporales(
            db,
            cliente,
            dominio="CONVERT",
            ruta="/sapi/v1/convert/tradeFlow",
            dias_ventana=30,
            inicio_ms=inicio_ms,
            fin_ms=fin_ms,
            extractor_items=lambda r: r.get("list", []) if isinstance(r, dict) else [],
            params_base={"limit": 1000},
        )
    except ErrorApiBinance as exc:
        advertencias.append(f"Convert omitido: {exc}")

    try:
        inicio_rebates = max(inicio_ms, _datetime_a_ms(datetime(2020, 6, 10)))
        resumen["REBATES"] = _sincronizar_ventanas_temporales(
            db,
            cliente,
            dominio="REBATES",
            ruta="/sapi/v1/rebate/taxQuery",
            dias_ventana=30,
            inicio_ms=inicio_rebates,
            fin_ms=fin_ms,
            extractor_items=lambda r: r.get("data", {}).get("data", []) if isinstance(r, dict) else [],
            soporta_paginacion=True,
            campo_pagina="page",
            campo_tamano="limit",
            tamano_pagina=200,
        )
    except ErrorApiBinance as exc:
        advertencias.append(f"Rebates omitidos: {exc}")

    # 4. Fiat SEPA y Tarjeta
    if incluir_fiat:
        for tipo, dom in [("0", "FIAT_ORDERS_DEP"), ("1", "FIAT_ORDERS_WIT")]:
            try:
                resumen[dom] = _sincronizar_ventanas_temporales(
                    db,
                    cliente,
                    dominio=dom,
                    ruta="/sapi/v1/fiat/orders",
                    dias_ventana=90,
                    inicio_ms=inicio_ms,
                    fin_ms=fin_ms,
                    extractor_items=lambda r: r.get("data", []) if isinstance(r, dict) else [],
                    params_base={"transactionType": tipo},
                    campo_start="beginTime",
                    campo_end="endTime",
                    soporta_paginacion=True,
                    campo_pagina="page",
                    campo_tamano="rows",
                    tamano_pagina=500,
                )
            except ErrorApiBinance as exc:
                advertencias.append(f"{dom} omitido: {exc}")

        for tipo, dom in [("0", "FIAT_PAY_BUY"), ("1", "FIAT_PAY_SELL")]:
            try:
                resumen[dom] = _sincronizar_ventanas_temporales(
                    db,
                    cliente,
                    dominio=dom,
                    ruta="/sapi/v1/fiat/payments",
                    dias_ventana=90,
                    inicio_ms=inicio_ms,
                    fin_ms=fin_ms,
                    extractor_items=lambda r: r.get("data", []) if isinstance(r, dict) else [],
                    params_base={"transactionType": tipo},
                    campo_start="beginTime",
                    campo_end="endTime",
                    soporta_paginacion=True,
                    campo_pagina="page",
                    campo_tamano="rows",
                    tamano_pagina=500,
                )
            except ErrorApiBinance as exc:
                advertencias.append(f"{dom} omitido: {exc}")

    # 5. Simple Earn (Flexible y Locked)
    if incluir_earn:
        for dom, ruta, ventana, extra in [
            ("EARN_FLEX_REWARDS", "/sapi/v1/simple-earn/flexible/history/rewardsRecord", 30, {"type": "ALL"}),
            ("EARN_LOCK_REWARDS", "/sapi/v1/simple-earn/locked/history/rewardsRecord", 90, {}),
        ]:
            try:
                resumen[dom] = _sincronizar_ventanas_temporales(
                    db,
                    cliente,
                    dominio=dom,
                    ruta=ruta,
                    dias_ventana=ventana,
                    inicio_ms=inicio_ms,
                    fin_ms=fin_ms,
                    extractor_items=lambda r: r.get("rows", []) if isinstance(r, dict) else [],
                    params_base=extra,
                    soporta_paginacion=True,
                    campo_pagina="current",
                    campo_tamano="size",
                    tamano_pagina=100,
                )
            except ErrorApiBinance as exc:
                advertencias.append(f"{dom} omitido: {exc}")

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

    # 6. Spot Trades (fromId=0) sobre todos los pares descubiertos
    if incluir_spot:
        try:
            simbolos = _descubrir_simbolos_spot(db, cliente, monedas_vistas, simbolos_extra)
            resumen["SPOT_TRADES"] = _sincronizar_spot_trades(db, cliente, simbolos)
            resumen["SIMBOLOS_CONSULTADOS"] = len(simbolos)
        except ErrorApiBinance as exc:
            advertencias.append(f"Spot trades interrumpidos: {exc}")

    return {
        "resumen_por_dominio": resumen,
        "total_nuevos": sum(v for k, v in resumen.items() if k != "SIMBOLOS_CONSULTADOS"),
        "advertencias": advertencias,
    }
