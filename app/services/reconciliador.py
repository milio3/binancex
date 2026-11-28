"""Motor de reconciliación determinista entre eventos API crudos y Libro Mayor CSV."""

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import ZONA_HORARIA_MADRID, ahora_madrid
from app.models.fiscal import InstantaneaSaldo, ResumenCuadreActivo
from app.models.transacciones import ApunteCsvMayor, EventoApiCrudo, TransaccionUnificada

MONEDAS_FIAT = {"EUR", "USD", "GBP", "CHF", "PLN", "TRY"}
SUFIJOS_COTIZACION = (
    "FDUSD",
    "USDT",
    "USDC",
    "BUSD",
    "TUSD",
    "USDP",
    "EUR",
    "BTC",
    "ETH",
    "BNB",
    "DAI",
    "GBP",
    "TRY",
)
TOLERANCIA_CUADRE = Decimal("0.00001")


@dataclass
class _CandidatoTransaccion:
    clave_idempotencia: str
    fecha_utc: datetime
    tipo_evento: str
    categoria_origen: str
    moneda_entrada: str | None = None
    cantidad_entrada: Decimal | None = None
    moneda_salida: str | None = None
    cantidad_salida: Decimal | None = None
    moneda_comision: str | None = None
    cantidad_comision: Decimal | None = None
    precio_unitario_par: Decimal | None = None
    origen_dato: str = "SOLO_API"
    order_id: str | None = None
    trade_id: str | None = None
    tx_id_blockchain: str | None = None
    red_blockchain: str | None = None
    direccion_destino: str | None = None
    es_traspaso_propio: bool = True
    notas: str | None = None


def _a_madrid_iso(fecha_utc: datetime) -> str:
    dt_utc = fecha_utc.replace(tzinfo=UTC)
    return dt_utc.astimezone(ZONA_HORARIA_MADRID).isoformat()


def _partir_simbolo(simbolo: str) -> tuple[str, str]:
    s = simbolo.upper().strip()
    for sufijo in SUFIJOS_COTIZACION:
        if s.endswith(sufijo) and len(s) > len(sufijo):
            return s[: -len(sufijo)], sufijo
    return s[:-4], s[-4:]


def _dec(valor: Any, defecto: str = "0") -> Decimal:
    if valor is None or valor == "":
        return Decimal(defecto)
    return Decimal(str(valor))


def _normalizar_evento_api(evento: EventoApiCrudo) -> list[_CandidatoTransaccion]:
    """Transforma un EventoApiCrudo en una o más transacciones normalizadas."""
    datos = json.loads(evento.datos_json)
    dom = evento.dominio

    if dom == "SPOT_TRADES":
        simbolo = str(datos.get("symbol", "")).upper()
        base, quote = _partir_simbolo(simbolo)
        qty = _dec(datos.get("qty"))
        quote_qty = _dec(datos.get("quoteQty"))
        comision = _dec(datos.get("commission"))
        moneda_com = str(datos.get("commissionAsset", "")).upper() or None
        es_compra = bool(datos.get("isBuyer"))

        if es_compra:
            m_in, c_in, m_out, c_out = base, qty, quote, quote_qty
            if quote == "EUR":
                tipo = "COMPRA"
            elif base == "EUR":
                tipo = "VENTA"
            else:
                tipo = "PERMUTA"
        else:
            m_in, c_in, m_out, c_out = quote, quote_qty, base, qty
            if quote == "EUR":
                tipo = "VENTA"
            elif base == "EUR":
                tipo = "COMPRA"
            else:
                tipo = "PERMUTA"

        return [
            _CandidatoTransaccion(
                clave_idempotencia=evento.clave_unica_nativa,
                fecha_utc=evento.fecha_utc,
                tipo_evento=tipo,
                categoria_origen=f"Spot {simbolo}",
                moneda_entrada=m_in,
                cantidad_entrada=c_in,
                moneda_salida=m_out,
                cantidad_salida=c_out,
                moneda_comision=moneda_com if comision > 0 else None,
                cantidad_comision=comision if comision > 0 else None,
                precio_unitario_par=_dec(datos.get("price")) if datos.get("price") else None,
                origen_dato="SOLO_API",
                order_id=str(datos.get("orderId")) if datos.get("orderId") is not None else None,
                trade_id=str(datos.get("id")) if datos.get("id") is not None else None,
                es_traspaso_propio=False,
            )
        ]

    if dom == "CONVERT":
        from_a = str(datos.get("fromAsset", "")).upper()
        to_a = str(datos.get("toAsset", "")).upper()
        from_amt = _dec(datos.get("fromAmount"))
        to_amt = _dec(datos.get("toAmount"))
        if from_a == "EUR":
            tipo = "COMPRA"
        elif to_a == "EUR":
            tipo = "VENTA"
        else:
            tipo = "PERMUTA"
        return [
            _CandidatoTransaccion(
                clave_idempotencia=evento.clave_unica_nativa,
                fecha_utc=evento.fecha_utc,
                tipo_evento=tipo,
                categoria_origen="Binance Convert",
                moneda_entrada=to_a,
                cantidad_entrada=to_amt,
                moneda_salida=from_a,
                cantidad_salida=from_amt,
                precio_unitario_par=_dec(datos.get("ratio")) if datos.get("ratio") else None,
                origen_dato="SOLO_API",
                order_id=str(datos.get("orderId") or datos.get("quoteId") or ""),
                es_traspaso_propio=False,
            )
        ]

    if dom == "DEPOSIT_CRIPTO":
        # Solo depósitos completados (status 1 o 6 en Binance)
        status = datos.get("status")
        if status not in (None, 1, 6, "1", "6"):
            return []
        moneda = str(datos.get("coin", "")).upper()
        cantidad = _dec(datos.get("amount"))
        if cantidad <= 0:
            return []
        return [
            _CandidatoTransaccion(
                clave_idempotencia=evento.clave_unica_nativa,
                fecha_utc=evento.fecha_utc,
                tipo_evento="DEPOSITO_CRIPTO",
                categoria_origen="Depósito Cripto API",
                moneda_entrada=moneda,
                cantidad_entrada=cantidad,
                origen_dato="SOLO_API",
                tx_id_blockchain=datos.get("txId"),
                red_blockchain=datos.get("network"),
                direccion_destino=datos.get("address"),
                es_traspaso_propio=True,
            )
        ]

    if dom == "WITHDRAW_CRIPTO":
        # Status 6 = Completed en Binance Withdraw History
        status = datos.get("status")
        if status not in (None, 6, "6"):
            return []
        moneda = str(datos.get("coin", "")).upper()
        cantidad = _dec(datos.get("amount"))
        fee = _dec(datos.get("transactionFee"))
        if cantidad <= 0:
            return []
        return [
            _CandidatoTransaccion(
                clave_idempotencia=evento.clave_unica_nativa,
                fecha_utc=evento.fecha_utc,
                tipo_evento="RETIRO_CRIPTO",
                categoria_origen="Retiro Cripto API",
                moneda_salida=moneda,
                cantidad_salida=cantidad,
                moneda_comision=moneda if fee > 0 else None,
                cantidad_comision=fee if fee > 0 else None,
                origen_dato="SOLO_API",
                order_id=datos.get("id"),
                tx_id_blockchain=datos.get("txId"),
                red_blockchain=datos.get("network"),
                direccion_destino=datos.get("address"),
                es_traspaso_propio=True,
            )
        ]

    if dom in {"FIAT_ORDERS_DEP", "FIAT_ORDERS_WIT"}:
        estado = str(datos.get("status", "")).lower()
        if estado and "succ" not in estado and "comp" not in estado:
            return []
        moneda = str(datos.get("fiatCurrency", "EUR")).upper()
        importe_total = _dec(datos.get("indicatedAmount") or datos.get("amount"))
        fee = _dec(datos.get("totalFee"))
        es_dep = dom == "FIAT_ORDERS_DEP"
        return [
            _CandidatoTransaccion(
                clave_idempotencia=evento.clave_unica_nativa,
                fecha_utc=evento.fecha_utc,
                tipo_evento="DEPOSITO_FIAT" if es_dep else "RETIRO_FIAT",
                categoria_origen=f"Fiat {datos.get('method', 'Transferencia')}",
                moneda_entrada=moneda if es_dep else None,
                cantidad_entrada=_dec(datos.get("amount")) if es_dep else None,
                moneda_salida=moneda if not es_dep else None,
                cantidad_salida=importe_total if not es_dep else None,
                moneda_comision=moneda if fee > 0 else None,
                cantidad_comision=fee if fee > 0 else None,
                origen_dato="SOLO_API",
                order_id=datos.get("orderNo"),
                es_traspaso_propio=True,
            )
        ]

    if dom in {"FIAT_PAY_BUY", "FIAT_PAY_SELL"}:
        estado = str(datos.get("status", "")).lower()
        if estado and "comp" not in estado and "succ" not in estado:
            return []
        fiat_c = str(datos.get("fiatCurrency", "EUR")).upper()
        crypto_c = str(datos.get("cryptoCurrency", "")).upper()
        fiat_amt = _dec(datos.get("sourceAmount"))
        crypto_amt = _dec(datos.get("obtainAmount"))
        fee = _dec(datos.get("totalFee"))
        es_compra = dom == "FIAT_PAY_BUY"
        return [
            _CandidatoTransaccion(
                clave_idempotencia=evento.clave_unica_nativa,
                fecha_utc=evento.fecha_utc,
                tipo_evento="COMPRA" if es_compra else "VENTA",
                categoria_origen=f"Pago Fiat {datos.get('paymentMethod', 'Tarjeta')}",
                moneda_entrada=crypto_c if es_compra else fiat_c,
                cantidad_entrada=crypto_amt if es_compra else fiat_amt,
                moneda_salida=fiat_c if es_compra else crypto_c,
                cantidad_salida=fiat_amt if es_compra else crypto_amt,
                moneda_comision=fiat_c if fee > 0 else None,
                cantidad_comision=fee if fee > 0 else None,
                origen_dato="SOLO_API",
                order_id=datos.get("orderNo"),
                es_traspaso_propio=False,
            )
        ]

    if dom in {"EARN_FLEX_REWARDS", "EARN_LOCK_REWARDS"}:
        moneda = str(datos.get("asset", "")).upper()
        cantidad = _dec(datos.get("rewards") or datos.get("amount"))
        if cantidad <= 0:
            return []
        return [
            _CandidatoTransaccion(
                clave_idempotencia=evento.clave_unica_nativa,
                fecha_utc=evento.fecha_utc,
                tipo_evento="INGRESO_EARN",
                categoria_origen=f"Simple Earn ({datos.get('type', dom)})",
                moneda_entrada=moneda,
                cantidad_entrada=cantidad,
                origen_dato="SOLO_API",
                es_traspaso_propio=False,
                notas=datos.get("projectId"),
            )
        ]

    if dom == "DIVIDENDOS":
        moneda = str(datos.get("asset", "")).upper()
        cantidad = _dec(datos.get("amount"))
        if cantidad <= 0:
            return []
        info = str(datos.get("enInfo", "Distribución / Airdrop"))
        es_earn = any(k in info.lower() for k in ("earn", "staking", "launchpool", "vault", "savings"))
        return [
            _CandidatoTransaccion(
                clave_idempotencia=evento.clave_unica_nativa,
                fecha_utc=evento.fecha_utc,
                tipo_evento="INGRESO_EARN" if es_earn else "INGRESO_AIRDROP",
                categoria_origen=info,
                moneda_entrada=moneda,
                cantidad_entrada=cantidad,
                origen_dato="SOLO_API",
                order_id=str(datos.get("tranId") or ""),
                es_traspaso_propio=False,
            )
        ]

    if dom == "REBATES":
        moneda = str(datos.get("asset", "")).upper()
        cantidad = _dec(datos.get("amount"))
        if cantidad <= 0:
            return []
        return [
            _CandidatoTransaccion(
                clave_idempotencia=evento.clave_unica_nativa,
                fecha_utc=evento.fecha_utc,
                tipo_evento="REEMBOLSO_FEE",
                categoria_origen=f"Rebate tipo {datos.get('type', '')}",
                moneda_entrada=moneda,
                cantidad_entrada=cantidad,
                origen_dato="SOLO_API",
                es_traspaso_propio=False,
            )
        ]

    if dom == "DUST":
        detalles = datos.get("userAssetDribbletDetails", []) or []
        transacciones: list[_CandidatoTransaccion] = []
        for idx, det in enumerate(detalles):
            from_a = str(det.get("fromAsset", "")).upper()
            amt = _dec(det.get("amount"))
            bnb_recibido = _dec(det.get("transferedAmount"))
            bnb_fee = _dec(det.get("serviceChargeAmount"))
            if amt <= 0 or bnb_recibido <= 0:
                continue
            transacciones.append(
                _CandidatoTransaccion(
                    clave_idempotencia=f"{evento.clave_unica_nativa}:{from_a}:{idx}",
                    fecha_utc=evento.fecha_utc,
                    tipo_evento="CONVERSION_POLVO",
                    categoria_origen="Conversión Polvo a BNB (API)",
                    moneda_entrada="BNB",
                    cantidad_entrada=bnb_recibido,
                    moneda_salida=from_a,
                    cantidad_salida=amt,
                    moneda_comision="BNB" if bnb_fee > 0 else None,
                    cantidad_comision=bnb_fee if bnb_fee > 0 else None,
                    origen_dato="SOLO_API",
                    order_id=str(datos.get("transId") or ""),
                    es_traspaso_propio=False,
                )
            )
        return transacciones

    return []


def _normalizar_grupo_csv(id_grupo: str, filas: list[ApunteCsvMayor]) -> list[_CandidatoTransaccion]:
    """Convierte un grupo del Libro Mayor CSV en una o varias transacciones normalizadas."""
    if not filas:
        return []
    fecha = filas[0].fecha_utc
    op_principal = filas[0].operacion.strip()
    op_lower = op_principal.lower()

    # 1. Conversión de polvo multi-fila (N salidas -> 1 BNB positivo)
    if op_lower == "small assets exchange bnb":
        positivos_bnb = sum((f.variacion for f in filas if f.moneda == "BNB" and f.variacion > 0), Decimal("0"))
        salidas = [f for f in filas if f.variacion < 0]
        if not salidas or positivos_bnb <= 0:
            return []
        reparto_base = positivos_bnb / Decimal(len(salidas))
        repartido = Decimal("0")
        resultados: list[_CandidatoTransaccion] = []
        for idx, f_sal in enumerate(salidas):
            bnb_asignado = positivos_bnb - repartido if idx == len(salidas) - 1 else reparto_base.quantize(Decimal("0.00000001"))
            repartido += bnb_asignado
            resultados.append(
                _CandidatoTransaccion(
                    clave_idempotencia=f"CSV:{id_grupo}:{f_sal.moneda}:{idx}",
                    fecha_utc=fecha,
                    tipo_evento="CONVERSION_POLVO",
                    categoria_origen=op_principal,
                    moneda_entrada="BNB",
                    cantidad_entrada=bnb_asignado,
                    moneda_salida=f_sal.moneda,
                    cantidad_salida=abs(f_sal.variacion),
                    origen_dato="SOLO_CSV",
                    es_traspaso_propio=False,
                    notas=f_sal.observacion,
                )
            )
        return resultados

    # 2. Movimientos internos entre cuentas de Binance (Spot <-> Earn <-> Funding)
    ops_internas = {
        "transfer",
        "simple earn flexible subscription",
        "simple earn flexible redemption",
        "simple earn locked subscription",
        "simple earn locked redemption",
        "pos savings purchase",
        "pos savings redemption",
        "savings purchase",
        "savings redemption",
        "launchpool subscription",
        "launchpool redemption",
        "bnb vault subscription",
        "bnb vault redemption",
    }
    if (
        op_lower in ops_internas
        or "subscription" in op_lower
        or "redemption" in op_lower
        or "sub-account" in op_lower
        or "transfer between" in op_lower
        or "transfer funds" in op_lower
    ):
        positivos = [f for f in filas if f.variacion > 0]
        negativos = [f for f in filas if f.variacion < 0]
        return [
            _CandidatoTransaccion(
                clave_idempotencia=f"CSV:{id_grupo}",
                fecha_utc=fecha,
                tipo_evento="MOVIMIENTO_INTERNO",
                categoria_origen=op_principal,
                moneda_entrada=positivos[0].moneda if positivos else None,
                cantidad_entrada=sum((f.variacion for f in positivos), Decimal("0")) if positivos else None,
                moneda_salida=negativos[0].moneda if negativos else None,
                cantidad_salida=abs(sum((f.variacion for f in negativos), Decimal("0"))) if negativos else None,
                origen_dato="SOLO_CSV",
                es_traspaso_propio=True,
                notas=filas[0].observacion,
            )
        ]

    # 3. Trade Spot o Convert agrupado
    if id_grupo.startswith(("SPOT:", "CONVERT:")):
        fees = [f for f in filas if "fee" in f.operacion.lower()]
        no_fees = [f for f in filas if "fee" not in f.operacion.lower()]
        entradas_por_moneda: dict[str, Decimal] = defaultdict(Decimal)
        salidas_por_moneda: dict[str, Decimal] = defaultdict(Decimal)
        for f in no_fees:
            if f.variacion > 0:
                entradas_por_moneda[f.moneda] += f.variacion
            elif f.variacion < 0:
                salidas_por_moneda[f.moneda] += abs(f.variacion)

        m_in = next(iter(entradas_por_moneda), None)
        c_in = entradas_por_moneda[m_in] if m_in else None
        m_out = next(iter(salidas_por_moneda), None)
        c_out = salidas_por_moneda[m_out] if m_out else None

        m_fee = fees[0].moneda if fees else None
        c_fee = abs(sum((f.variacion for f in fees), Decimal("0"))) if fees else None

        if m_out == "EUR" and m_in:
            tipo = "COMPRA"
        elif m_in == "EUR" and m_out:
            tipo = "VENTA"
        elif m_in and m_out:
            tipo = "PERMUTA"
        else:
            tipo = "AJUSTE_OTRO"

        return [
            _CandidatoTransaccion(
                clave_idempotencia=f"CSV:{id_grupo}",
                fecha_utc=fecha,
                tipo_evento=tipo,
                categoria_origen=op_principal,
                moneda_entrada=m_in,
                cantidad_entrada=c_in,
                moneda_salida=m_out,
                cantidad_salida=c_out,
                moneda_comision=m_fee,
                cantidad_comision=c_fee,
                origen_dato="SOLO_CSV",
                es_traspaso_propio=False,
                notas="; ".join(f.observacion for f in filas if f.observacion) or None,
            )
        ]

    # 4. Apunte único (Depósito, Retiro, Earn, Airdrop, Rebate, etc.)
    fila = filas[0]
    var = fila.variacion
    if "deposit" in op_lower:
        tipo = "DEPOSITO_FIAT" if fila.moneda in MONEDAS_FIAT else "DEPOSITO_CRIPTO"
        es_propio = True
    elif "withdraw" in op_lower:
        tipo = "RETIRO_FIAT" if fila.moneda in MONEDAS_FIAT else "RETIRO_CRIPTO"
        es_propio = True
    elif any(k in op_lower for k in ("earn", "interest", "staking", "savings", "vault", "launchpool")):
        tipo = "INGRESO_EARN"
        es_propio = False
    elif any(k in op_lower for k in ("distribution", "airdrop", "bonus", "reward", "crypto box")):
        tipo = "INGRESO_AIRDROP"
        es_propio = False
    elif "asset recovery" in op_lower:
        tipo = "AJUSTE_OTRO"
        es_propio = True
    elif any(k in op_lower for k in ("commission", "rebate", "cashback", "referral")):
        tipo = "REEMBOLSO_FEE"
        es_propio = False
    elif "buy" in op_lower and var > 0:
        tipo = "COMPRA"
        es_propio = False
    elif "sell" in op_lower and var < 0:
        tipo = "VENTA"
        es_propio = False
    else:
        tipo = "AJUSTE_OTRO"
        es_propio = False

    return [
        _CandidatoTransaccion(
            clave_idempotencia=f"CSV:{id_grupo}",
            fecha_utc=fecha,
            tipo_evento=tipo,
            categoria_origen=op_principal,
            moneda_entrada=fila.moneda if var > 0 else None,
            cantidad_entrada=var if var > 0 else None,
            moneda_salida=fila.moneda if var < 0 else None,
            cantidad_salida=abs(var) if var < 0 else None,
            origen_dato="SOLO_CSV",
            es_traspaso_propio=es_propio,
            notas=fila.observacion,
        )
    ]


def _coinciden_candidatos(api_c: _CandidatoTransaccion, csv_c: _CandidatoTransaccion) -> bool:
    """Verifica si un evento API y un grupo CSV representan la misma operación real."""
    diferencia_seg = abs((api_c.fecha_utc - csv_c.fecha_utc).total_seconds())
    if diferencia_seg > 15:
        return False

    if api_c.tipo_evento != csv_c.tipo_evento:
        # Un depósito/retiro o earn siempre debe compartir categoría compatible
        compatibles = {
            ("COMPRA", "COMPRA"),
            ("VENTA", "VENTA"),
            ("PERMUTA", "PERMUTA"),
            ("CONVERSION_POLVO", "CONVERSION_POLVO"),
        }
        if (api_c.tipo_evento, csv_c.tipo_evento) not in compatibles:
            return False

    if api_c.moneda_entrada != csv_c.moneda_entrada or api_c.moneda_salida != csv_c.moneda_salida:
        return False

    for c1, c2 in [
        (api_c.cantidad_entrada, csv_c.cantidad_entrada),
        (api_c.cantidad_salida, csv_c.cantidad_salida),
    ]:
        if c1 is None and c2 is None:
            continue
        if c1 is None or c2 is None:
            return False
        if abs(c1 - c2) > TOLERANCIA_CUADRE:
            return False

    return True


def ejecutar_reconciliacion(
    db: Session,
    progreso_callback: Callable[[int, int, str], None] | None = None,
) -> dict[str, int]:
    """Reconcilia API + CSV en transacciones_unificadas sin duplicados y audita saldos."""
    if progreso_callback is not None:
        progreso_callback(0, 100, "Cargando eventos API y apuntes CSV...")
    # Preservar overrides manuales de usuario (ej. retiro marcado como no traspaso propio)
    overrides_previos = {
        t.clave_idempotencia: (t.es_traspaso_propio, t.notas)
        for t in db.scalars(select(TransaccionUnificada)).all()
    }

    db.execute(delete(TransaccionUnificada))
    db.flush()

    eventos_api = db.scalars(
        select(EventoApiCrudo).order_by(EventoApiCrudo.fecha_utc.asc(), EventoApiCrudo.id.asc())
    ).all()
    apuntes_csv = db.scalars(
        select(ApunteCsvMayor).order_by(ApunteCsvMayor.fecha_utc.asc(), ApunteCsvMayor.id.asc())
    ).all()

    candidatos_api: list[_CandidatoTransaccion] = []
    for ev in eventos_api:
        ev.conciliado = False
        candidatos_api.extend(_normalizar_evento_api(ev))

    grupos_csv: dict[str, list[ApunteCsvMayor]] = defaultdict(list)
    for ap in apuntes_csv:
        ap.conciliado = False
        clave_g = ap.id_grupo_mayor or f"SINGLE:{ap.id}"
        grupos_csv[clave_g].append(ap)

    candidatos_csv: list[tuple[str, _CandidatoTransaccion]] = []
    for id_g, lista in grupos_csv.items():
        for cand in _normalizar_grupo_csv(id_g, lista):
            candidatos_csv.append((id_g, cand))

    # Indexación temporal por minuto para cruce O(1) amortizado incluso con >12.000 filas
    indice_csv_por_minuto: dict[str, list[int]] = defaultdict(list)
    for idx_csv, (_id_g, cand_csv) in enumerate(candidatos_csv):
        for delta_min in (-1, 0, 1):
            minuto = (cand_csv.fecha_utc + timedelta(minutes=delta_min)).strftime("%Y-%m-%d %H:%M")
            indice_csv_por_minuto[minuto].append(idx_csv)

    usados_csv: set[int] = set()
    finales: list[_CandidatoTransaccion] = []
    conciliados = 0
    solo_api = 0
    solo_csv = 0

    for cand_api in candidatos_api:
        clave_min = cand_api.fecha_utc.strftime("%Y-%m-%d %H:%M")
        pareja_idx: int | None = None
        for idx_csv in indice_csv_por_minuto.get(clave_min, []):
            if idx_csv in usados_csv:
                continue
            if _coinciden_candidatos(cand_api, candidatos_csv[idx_csv][1]):
                pareja_idx = idx_csv
                break

        if pareja_idx is not None:
            usados_csv.add(pareja_idx)
            cand_api.origen_dato = "CONCILIADO_API_CSV"
            conciliados += 1
        else:
            cand_api.origen_dato = "SOLO_API"
            solo_api += 1
        finales.append(cand_api)

    for idx_csv, (id_g, cand_csv) in enumerate(candidatos_csv):
        if idx_csv not in usados_csv:
            cand_csv.origen_dato = "SOLO_CSV"
            solo_csv += 1
            finales.append(cand_csv)
        else:
            for ap in grupos_csv[id_g]:
                ap.conciliado = True

    finales.sort(key=lambda c: (c.fecha_utc, c.clave_idempotencia))
    total_finales = max(len(finales), 1)

    for idx_f, cand in enumerate(finales, start=1):
        if progreso_callback is not None and (idx_f % 500 == 0 or idx_f == len(finales)):
            progreso_callback(idx_f, total_finales, f"Guardando Libro Maestro ({idx_f}/{len(finales)})...")
        traspaso = cand.es_traspaso_propio
        notas = cand.notas
        if cand.clave_idempotencia in overrides_previos:
            traspaso, notas_prev = overrides_previos[cand.clave_idempotencia]
            notas = notas_prev or notas

        tx = TransaccionUnificada(
            clave_idempotencia=cand.clave_idempotencia,
            fecha_utc=cand.fecha_utc,
            fecha_madrid=_a_madrid_iso(cand.fecha_utc),
            anio_fiscal=cand.fecha_utc.astimezone(ZONA_HORARIA_MADRID).year
            if cand.fecha_utc.tzinfo
            else cand.fecha_utc.replace(tzinfo=UTC).astimezone(ZONA_HORARIA_MADRID).year,
            tipo_evento=cand.tipo_evento,
            categoria_origen=cand.categoria_origen,
            moneda_entrada=cand.moneda_entrada,
            cantidad_entrada=cand.cantidad_entrada,
            moneda_salida=cand.moneda_salida,
            cantidad_salida=cand.cantidad_salida,
            moneda_comision=cand.moneda_comision,
            cantidad_comision=cand.cantidad_comision,
            precio_unitario_par=cand.precio_unitario_par,
            origen_dato=cand.origen_dato,
            order_id=cand.order_id,
            trade_id=cand.trade_id,
            tx_id_blockchain=cand.tx_id_blockchain,
            red_blockchain=cand.red_blockchain,
            direccion_destino=cand.direccion_destino,
            es_traspaso_propio=traspaso,
            notas=notas,
        )
        db.add(tx)

    db.flush()
    if progreso_callback is not None:
        progreso_callback(95, 100, "Calculando cuadre matemático de saldos...")
    recalcular_cuadre_saldos(db)
    db.commit()
    if progreso_callback is not None:
        progreso_callback(100, 100, f"Reconciliación completada ({len(finales)} operaciones).")

    return {
        "total_unificadas": len(finales),
        "conciliadas_api_csv": conciliados,
        "solo_api": solo_api,
        "solo_csv": solo_csv,
    }


def recalcular_cuadre_saldos(db: Session) -> list[ResumenCuadreActivo]:
    """Compara saldos reales de API frente a suma algebraica del CSV y Libro Maestro."""
    db.execute(delete(ResumenCuadreActivo))

    saldos_api = {
        s.moneda: s.saldo_total_api
        for s in db.scalars(select(InstantaneaSaldo)).all()
    }

    saldos_csv: dict[str, Decimal] = defaultdict(Decimal)
    for ap in db.scalars(select(ApunteCsvMayor)).all():
        saldos_csv[ap.moneda] += ap.variacion

    saldos_maestro: dict[str, Decimal] = defaultdict(Decimal)
    for tx in db.scalars(select(TransaccionUnificada)).all():
        if tx.tipo_evento == "MOVIMIENTO_INTERNO":
            continue
        if tx.moneda_entrada and tx.cantidad_entrada:
            saldos_maestro[tx.moneda_entrada] += tx.cantidad_entrada
        if tx.moneda_salida and tx.cantidad_salida:
            saldos_maestro[tx.moneda_salida] -= tx.cantidad_salida
        if tx.moneda_comision and tx.cantidad_comision:
            saldos_maestro[tx.moneda_comision] -= tx.cantidad_comision

    todas = sorted(set(saldos_api) | set(saldos_csv) | set(saldos_maestro))
    ahora_str = ahora_madrid().isoformat()
    registros: list[ResumenCuadreActivo] = []

    for moneda in todas:
        s_api = saldos_api.get(moneda, Decimal("0"))
        s_csv = saldos_csv.get(moneda, Decimal("0"))
        s_mae = saldos_maestro.get(moneda, Decimal("0"))

        referencia = s_api if moneda in saldos_api else s_csv
        diferencia = s_mae - referencia
        if abs(diferencia) <= TOLERANCIA_CUADRE:
            estado = "CUADRADO"
        elif moneda not in saldos_api and not saldos_api:
            estado = "SOLO_HISTORICO"
        else:
            estado = "DESCUADRE"

        reg = ResumenCuadreActivo(
            moneda=moneda,
            saldo_api=s_api,
            saldo_csv_neto=s_csv,
            saldo_libro_maestro=s_mae,
            diferencia=diferencia,
            estado=estado,
            actualizado_en_madrid=ahora_str,
        )
        db.add(reg)
        registros.append(reg)

    db.flush()
    return registros


_TOKENS_MIGRADOS: dict[str, str] = {
    "NPXS": "Migración/redenominación NPXS → PUNDIX (1000:1)",
    "PUNDIX": "Migración/redenominación NPXS → PUNDIX (1000:1)",
    "MATIC": "Migración de token MATIC → POL",
    "POL": "Migración de token MATIC → POL",
    "BTT": "Redenominación BTT → BTTC (1:1000)",
    "BTTC": "Redenominación BTT → BTTC (1:1000)",
    "LUNA": "Split/migración Terra LUNA → LUNC",
    "LUNC": "Split/migración Terra LUNA → LUNC",
    "GAL": "Migración GAL → G",
    "DAR": "Migración DAR → D",
    "RNDR": "Migración RNDR → RENDER",
}


def diagnosticar_descuadre(cuadre: ResumenCuadreActivo, tiene_csv: bool) -> dict[str, str]:
    """Clasifica la causa probable de un descuadre y sugiere cómo resolverlo."""
    if cuadre.estado == "CUADRADO":
        return {"categoria": "CUADRADO", "motivo": "Cuadrado dentro de tolerancia."}
    if cuadre.estado == "SOLO_HISTORICO":
        return {
            "categoria": "SOLO_HISTORICO",
            "motivo": "Sin instantánea API; saldo calculado solo con histórico.",
        }

    mon = cuadre.moneda.upper()
    if mon in _TOKENS_MIGRADOS:
        return {
            "categoria": "MIGRACION_TOKEN",
            "motivo": f"{_TOKENS_MIGRADOS[mon]}. Requiere extracto CSV anual para ver el canje.",
        }
    if mon.endswith(("UP", "DOWN")) and len(mon) > 4:
        return {
            "categoria": "TOKEN_APALANCADO",
            "motivo": "Token apalancado (BLVT) retirado de Spot; su historial solo está en el CSV anual.",
        }
    if abs(cuadre.diferencia) <= Decimal("0.001"):
        return {
            "categoria": "REDONDEO_POLVO",
            "motivo": "Diferencia mínima por redondeo o polvo residual (< 0.001 uds).",
        }
    if not tiene_csv and cuadre.saldo_libro_maestro < 0:
        return {
            "categoria": "FALTA_COMPRA_SPOT",
            "motivo": "Hay salidas/ventas sin las compras previas en API. Sube el CSV anual de Binance.",
        }
    if not tiene_csv and cuadre.saldo_libro_maestro > 0 and cuadre.saldo_api == 0:
        return {
            "categoria": "FALTA_VENTA_O_RETIRO",
            "motivo": "Entradas registradas cuya venta o retiro no devolvió la API. Sube el CSV anual.",
        }
    if cuadre.saldo_api > 0 and cuadre.saldo_libro_maestro == 0:
        return {
            "categoria": "AIRDROP_O_DEPOSITO_NO_SINCRONIZADO",
            "motivo": "Saldo real en Binance (airdrop/Launchpool) sin apunte de entrada en API. Sube el CSV anual.",
        }
    return {
        "categoria": "OTRO_DESCUADRE",
        "motivo": "Operación parcial entre API y Libro Maestro. Revisa con el CSV anual.",
    }


def obtener_diagnostico_global_cuadres(db: Session) -> dict[str, Any]:
    """Resume los descuadres agrupados por causa raíz para guiar al usuario."""
    from sqlalchemy import func

    total_csv = int(db.scalar(select(func.count(ApunteCsvMayor.id))) or 0)
    tiene_csv = total_csv > 0
    cuadres = list(db.scalars(select(ResumenCuadreActivo)).all())

    descuadres = [c for c in cuadres if c.estado == "DESCUADRE"]
    conteo_cat: dict[str, int] = defaultdict(int)
    for c in descuadres:
        diag = diagnosticar_descuadre(c, tiene_csv=tiene_csv)
        conteo_cat[diag["categoria"]] += 1

    return {
        "total_activos": len(cuadres),
        "total_cuadrados": sum(1 for c in cuadres if c.estado == "CUADRADO"),
        "total_descuadres": len(descuadres),
        "tiene_csv": tiene_csv,
        "total_apuntes_csv": total_csv,
        "por_categoria": dict(conteo_cat),
    }
