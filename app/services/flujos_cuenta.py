"""Servicio de consulta, enriquecimiento on-chain/Fiat y exportación de Entradas y Salidas."""

import csv
from decimal import Decimal
import io
import json
import re
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.tipos import normalizar_decimal_str
from app.models.transacciones import EventoApiCrudo, TransaccionUnificada
from app.schemas.flujos import FlujoCuentaOut, KpisFlujos

EXPLORADORES_BLOCKCHAIN: dict[str, tuple[str, str]] = {
    "ETH": ("https://etherscan.io/tx/{tx}", "https://etherscan.io/address/{addr}"),
    "ERC20": ("https://etherscan.io/tx/{tx}", "https://etherscan.io/address/{addr}"),
    "BSC": ("https://bscscan.com/tx/{tx}", "https://bscscan.com/address/{addr}"),
    "BEP20": ("https://bscscan.com/tx/{tx}", "https://bscscan.com/address/{addr}"),
    "TRX": ("https://tronscan.org/#/transaction/{tx}", "https://tronscan.org/#/address/{addr}"),
    "TRC20": ("https://tronscan.org/#/transaction/{tx}", "https://tronscan.org/#/address/{addr}"),
    "BTC": ("https://mempool.space/tx/{tx}", "https://mempool.space/address/{addr}"),
    "MATIC": ("https://polygonscan.com/tx/{tx}", "https://polygonscan.com/address/{addr}"),
    "POL": ("https://polygonscan.com/tx/{tx}", "https://polygonscan.com/address/{addr}"),
    "ADA": ("https://cardanoscan.io/transaction/{tx}", "https://cardanoscan.io/address/{addr}"),
    "XRP": ("https://xrpscan.com/tx/{tx}", "https://xrpscan.com/account/{addr}"),
    "XLM": ("https://stellar.expert/explorer/public/tx/{tx}", "https://stellar.expert/explorer/public/account/{addr}"),
    "TON": ("https://tonviewer.com/transaction/{tx}", "https://tonviewer.com/{addr}"),
    "HBAR": ("https://hashscan.io/mainnet/transaction/{tx}", "https://hashscan.io/mainnet/account/{addr}"),
    "ROSE": (
        "https://explorer.oasis.io/mainnet/consensus/tx/{tx}",
        "https://explorer.oasis.io/mainnet/consensus/address/{addr}",
    ),
    "CHZ": ("https://chiliscan.com/tx/{tx}", "https://chiliscan.com/address/{addr}"),
    "CHZ2": ("https://chiliscan.com/tx/{tx}", "https://chiliscan.com/address/{addr}"),
    "IOTA": ("https://explorer.iota.org/mainnet/search/{tx}", "https://explorer.iota.org/mainnet/addr/{addr}"),
    "ARBITRUM": ("https://arbiscan.io/tx/{tx}", "https://arbiscan.io/address/{addr}"),
    "ARB": ("https://arbiscan.io/tx/{tx}", "https://arbiscan.io/address/{addr}"),
    "OPTIMISM": ("https://optimistic.etherscan.io/tx/{tx}", "https://optimistic.etherscan.io/address/{addr}"),
    "OP": ("https://optimistic.etherscan.io/tx/{tx}", "https://optimistic.etherscan.io/address/{addr}"),
    "BASE": ("https://basescan.org/tx/{tx}", "https://basescan.org/address/{addr}"),
    "AVAXC": ("https://snowtrace.io/tx/{tx}", "https://snowtrace.io/address/{addr}"),
    "SOL": ("https://solscan.io/tx/{tx}", "https://solscan.io/account/{addr}"),
    "LTC": ("https://litecoinspace.org/tx/{tx}", "https://litecoinspace.org/address/{addr}"),
    "DOGE": ("https://dogechain.info/tx/{tx}", "https://dogechain.info/address/{addr}"),
}

_TIPOS_CANDIDATOS_FLUJOS = {
    "DEPOSITO_FIAT",
    "RETIRO_FIAT",
    "DEPOSITO_CRIPTO",
    "RETIRO_CRIPTO",
    "COMPRA",
    "VENTA",
    "INGRESO_AIRDROP",
    "INGRESO_EARN",
    "REEMBOLSO_FEE",
}


def _q2(valor: Decimal) -> Decimal:
    return valor.quantize(Decimal("0.01"))


def _extraer_direccion_origen_info(info_raw: Any) -> str | None:
    """Extrae una dirección válida del campo `info` de retiros Binance (p. ej. `broadcast:bc1q...`)."""
    if not isinstance(info_raw, str):
        return None
    texto = info_raw.strip()
    if not texto or texto.lower() in {"risk control", "none", "null"}:
        return None

    for parte in texto.split(","):
        token = parte.strip()
        if not token:
            continue
        if token.lower().startswith("broadcast:"):
            token = token.split(":", 1)[1].strip()
        if not token or " " in token or token.isdigit():
            continue
        # Descartar hashes base64 de TON terminados en '=' cuando viene la dirección en el siguiente segmento
        if token.endswith("=") and len(token) >= 24:
            continue
        if len(token) >= 5 and re.fullmatch(r"[A-Za-z0-9._:-]+", token):
            return token
    return None


def _construir_urls_explorador(
    red: str | None,
    tx_id: str | None,
    dir_origen: str | None,
    dir_destino: str | None,
    es_offchain: bool,
) -> tuple[str | None, str | None, str | None]:
    if es_offchain or not red:
        return None, None, None
    plantillas = EXPLORADORES_BLOCKCHAIN.get(red.strip().upper())
    if plantillas is None:
        return None, None, None

    tpl_tx, tpl_addr = plantillas
    url_tx = (
        tpl_tx.format(tx=tx_id.strip())
        if tx_id and tx_id.strip() and not tx_id.strip().lower().startswith("off-chain")
        else None
    )
    url_orig = tpl_addr.format(addr=dir_origen.strip()) if dir_origen and dir_origen.strip() else None
    url_dest = tpl_addr.format(addr=dir_destino.strip()) if dir_destino and dir_destino.strip() else None
    return url_tx, url_orig, url_dest


def _clasificar_transaccion_flujo(tx: TransaccionUnificada, alcance: str) -> tuple[str, str] | None:
    """Determina (sentido, canal_base) si la operación pertenece al visor de entradas/salidas."""
    tipo = tx.tipo_evento
    cat = tx.categoria_origen or ""
    cat_low = cat.lower()

    if tipo == "DEPOSITO_FIAT":
        return "ENTRADA", "FIAT"
    if tipo == "RETIRO_FIAT":
        return "SALIDA", "FIAT"
    if tipo == "DEPOSITO_CRIPTO":
        return "ENTRADA", "CRIPTO"
    if tipo == "RETIRO_CRIPTO":
        return "SALIDA", "CRIPTO"

    es_pago_fiat_externo = (
        (cat.startswith("Pago Fiat ") and "Cash Balance" not in cat)
        or cat_low == "buy crypto with fiat"
    )
    if tipo == "COMPRA" and es_pago_fiat_externo:
        return "ENTRADA", "FIAT"
    if tipo == "VENTA" and es_pago_fiat_externo:
        return "SALIDA", "FIAT"

    if alcance in {"CON_AIRDROPS", "TODOS_INCL_EARN"} and tipo == "INGRESO_AIRDROP":
        return "ENTRADA", "AIRDROP"
    if alcance == "TODOS_INCL_EARN" and tipo in {"INGRESO_EARN", "REEMBOLSO_FEE"}:
        return "ENTRADA", "EARN_REBATE"

    return None


def _cargar_metadatos_api(db: Session, claves: list[str]) -> dict[str, dict[str, Any]]:
    """Carga y decodifica los payloads JSON crudos relevantes para las claves consultadas."""
    if not claves:
        return {}
    resultado: dict[str, dict[str, Any]] = {}
    tam_bloque = 400
    for i in range(0, len(claves), tam_bloque):
        bloque = claves[i : i + tam_bloque]
        filas = db.execute(
            select(EventoApiCrudo.clave_unica_nativa, EventoApiCrudo.datos_json).where(
                EventoApiCrudo.clave_unica_nativa.in_(bloque)
            )
        ).all()
        for clave, datos_json in filas:
            try:
                parsed = json.loads(datos_json)
                if isinstance(parsed, dict):
                    resultado[clave] = parsed
            except ValueError:
                continue
    return resultado


def _construir_flujo_item(
    tx: TransaccionUnificada,
    sentido: str,
    canal_base: str,
    meta_api: dict[str, Any] | None,
) -> FlujoCuentaOut:
    """Normaliza una fila enriquecida de entrada o salida con direcciones, red y enlaces."""
    meta = meta_api or {}
    memo_tag = str(meta.get("addressTag") or "").strip() or None
    transfer_type = meta.get("transferType")
    tx_id = (tx.tx_id_blockchain or "").strip() or None
    es_offchain = (
        canal_base == "CRIPTO"
        and (
            transfer_type in (1, "1")
            or (tx_id is not None and tx_id.lower().startswith("off-chain"))
        )
    )

    if canal_base == "CRIPTO":
        canal = "CRIPTO_OFFCHAIN" if es_offchain else "CRIPTO_ONCHAIN"
        canal_legible = "Off-Chain Binance" if es_offchain else "Cripto On-Chain"
    elif canal_base == "FIAT":
        canal = "FIAT"
        canal_legible = "Fiat / SEPA / Tarjeta"
    elif canal_base == "AIRDROP":
        canal = "AIRDROP"
        canal_legible = "Airdrop / Distribución"
    else:
        canal = "EARN_REBATE"
        canal_legible = "Simple Earn / Rebate"

    # Moneda y cantidad principal de la operación + contrapartida si es compra/venta Fiat directa
    contrapartida_texto: str | None = None
    if tx.tipo_evento == "COMPRA" and tx.moneda_entrada:
        moneda = tx.moneda_entrada
        cantidad = tx.cantidad_entrada or Decimal("0")
        if tx.moneda_salida and tx.cantidad_salida is not None:
            contrapartida_texto = f"Pagado: {normalizar_decimal_str(tx.cantidad_salida)} {tx.moneda_salida}"
    elif tx.tipo_evento == "VENTA" and tx.moneda_salida:
        moneda = tx.moneda_salida
        cantidad = tx.cantidad_salida or Decimal("0")
        if tx.moneda_entrada and tx.cantidad_entrada is not None:
            contrapartida_texto = f"Recibido: {normalizar_decimal_str(tx.cantidad_entrada)} {tx.moneda_entrada}"
    elif sentido == "ENTRADA":
        moneda = tx.moneda_entrada or tx.moneda_salida or "EUR"
        cantidad = tx.cantidad_entrada or tx.cantidad_salida or Decimal("0")
    else:
        moneda = tx.moneda_salida or tx.moneda_entrada or "EUR"
        cantidad = tx.cantidad_salida or tx.cantidad_entrada or Decimal("0")

    # Red y direcciones origen -> destino
    dir_origen: str | None = None
    dir_destino: str | None = None
    if canal_base == "CRIPTO":
        red_raw = (tx.red_blockchain or meta.get("network") or "").strip().upper()
        red = red_raw or ("OFF-CHAIN" if es_offchain else "CSV / Sin red")
        if sentido == "ENTRADA":
            src_api = str(meta.get("sourceAddress") or "").strip() or None
            dir_origen = src_api
            if src_api:
                origen_etiqueta = src_api
            elif es_offchain:
                origen_etiqueta = "Otra cuenta Binance (Off-chain)"
            elif tx.origen_dato == "SOLO_CSV":
                origen_etiqueta = "Externa (no disponible en CSV)"
            else:
                origen_etiqueta = "Externa (no facilitada por API)"

            dir_destino = (tx.direccion_destino or meta.get("address") or "").strip() or None
            destino_etiqueta = dir_destino or "Wallet Binance (sin dirección en CSV)"
        else:
            dir_origen = _extraer_direccion_origen_info(meta.get("info"))
            if dir_origen:
                origen_etiqueta = dir_origen
            elif es_offchain:
                origen_etiqueta = "Cuenta Binance (Off-chain)"
            else:
                origen_etiqueta = "Cuenta Binance (Hot Wallet)"

            dir_destino = (tx.direccion_destino or meta.get("address") or "").strip() or None
            destino_etiqueta = dir_destino or "Destino externo (sin dirección en CSV)"
    elif canal_base == "FIAT":
        metodo = str(meta.get("paymentMethod") or meta.get("method") or "").strip()
        if not metodo:
            if tx.categoria_origen.startswith("Pago Fiat "):
                metodo = tx.categoria_origen.removeprefix("Pago Fiat ").strip()
            elif tx.categoria_origen.startswith("Fiat "):
                metodo = tx.categoria_origen.removeprefix("Fiat ").strip()
            else:
                metodo = tx.notas or "SEPA / Transferencia"
        metodo_low = metodo.lower()
        if "sepa" in metodo_low:
            red = "FIAT · SEPA"
        elif "bank transfer" in metodo_low or "transferencia" in metodo_low:
            red = "FIAT · Transferencia"
        elif "card" in metodo_low or "tarjeta" in metodo_low:
            red = "FIAT · Tarjeta"
        else:
            red = f"FIAT · {metodo}"
        if sentido == "ENTRADA":
            origen_etiqueta = metodo
            destino_etiqueta = "Cuenta Binance Fiat / Spot"
        else:
            origen_etiqueta = "Cuenta Binance Fiat / Spot"
            destino_etiqueta = metodo
    else:
        red = "BINANCE INTERNO"
        origen_etiqueta = tx.categoria_origen or "Binance"
        destino_etiqueta = "Cuenta Binance Spot"

    url_tx, url_orig, url_dest = _construir_urls_explorador(
        red=tx.red_blockchain or meta.get("network"),
        tx_id=tx_id,
        dir_origen=dir_origen,
        dir_destino=dir_destino,
        es_offchain=es_offchain,
    )

    cantidad_com_txt = (
        normalizar_decimal_str(tx.cantidad_comision)
        if tx.cantidad_comision is not None and tx.cantidad_comision > 0
        else None
    )

    return FlujoCuentaOut(
        id=tx.id,
        fecha_utc=tx.fecha_utc,
        fecha_madrid=tx.fecha_madrid[:19].replace("T", " "),
        anio_fiscal=tx.anio_fiscal,
        sentido=sentido,
        canal=canal,
        canal_legible=canal_legible,
        tipo_evento=tx.tipo_evento,
        categoria_origen=tx.categoria_origen,
        moneda=moneda,
        cantidad=cantidad,
        cantidad_texto=normalizar_decimal_str(cantidad),
        contrapartida_texto=contrapartida_texto,
        moneda_comision=tx.moneda_comision if cantidad_com_txt else None,
        cantidad_comision=tx.cantidad_comision if cantidad_com_txt else None,
        cantidad_comision_texto=cantidad_com_txt,
        valor_eur_comision=tx.valor_eur_comision,
        valor_eur_operacion=tx.valor_eur_operacion,
        red=red,
        es_offchain=es_offchain,
        memo_tag=memo_tag,
        direccion_origen=dir_origen,
        origen_etiqueta=origen_etiqueta,
        direccion_destino=dir_destino,
        destino_etiqueta=destino_etiqueta,
        tx_id_blockchain=tx_id,
        order_id=tx.order_id,
        url_explorador_tx=url_tx,
        url_explorador_origen=url_orig,
        url_explorador_destino=url_dest,
        origen_dato=tx.origen_dato,
        es_traspaso_propio=tx.es_traspaso_propio,
        notas=tx.notas,
    )


def consultar_flujos_cuenta(
    db: Session,
    sentido: str = "TODAS",
    anio: int | None = None,
    alcance: str = "EXTERNO",
    canal: str = "",
    moneda: str = "",
    red: str = "",
    q: str = "",
    pagina: int = 1,
    tamano: int = 25,
) -> dict[str, Any]:
    """Consulta, enriquece y pagina los flujos de entrada y salida junto con KPIs comparativos."""
    alcance_norm = (alcance or "EXTERNO").strip().upper()
    if alcance_norm not in {"EXTERNO", "CON_AIRDROPS", "TODOS_INCL_EARN"}:
        alcance_norm = "EXTERNO"

    sentido_norm = (sentido or "TODAS").strip().upper()
    if sentido_norm not in {"TODAS", "ENTRADA", "SALIDA"}:
        sentido_norm = "TODAS"

    stmt = select(TransaccionUnificada).where(
        TransaccionUnificada.tipo_evento.in_(_TIPOS_CANDIDATOS_FLUJOS)
    )
    if anio is not None:
        stmt = stmt.where(TransaccionUnificada.anio_fiscal == anio)

    txs = list(
        db.scalars(
            stmt.order_by(TransaccionUnificada.fecha_utc.desc(), TransaccionUnificada.id.desc())
        ).all()
    )

    clasificadas: list[tuple[TransaccionUnificada, str, str]] = []
    claves_meta: list[str] = []
    for tx in txs:
        res = _clasificar_transaccion_flujo(tx, alcance_norm)
        if res is None:
            continue
        sent, canal_base = res
        clasificadas.append((tx, sent, canal_base))
        if canal_base in {"CRIPTO", "FIAT"} and tx.origen_dato != "SOLO_CSV":
            claves_meta.append(tx.clave_idempotencia)

    meta_map = _cargar_metadatos_api(db, claves_meta)
    items_todos = [
        _construir_flujo_item(tx, sent, canal_base, meta_map.get(tx.clave_idempotencia))
        for tx, sent, canal_base in clasificadas
    ]

    redes_disponibles = sorted({it.red for it in items_todos if it.red})

    # Aplicar filtros transversales (canal, moneda, red, búsqueda) antes de separar Entradas / Salidas
    canal_f = (canal or "").strip().upper()
    mon_f = (moneda or "").strip().upper()
    red_f = (red or "").strip().upper()
    q_f = (q or "").strip().lower()

    filtrados_base: list[FlujoCuentaOut] = []
    for it in items_todos:
        if canal_f:
            if canal_f == "CRIPTO" and not it.canal.startswith("CRIPTO"):
                continue
            if canal_f != "CRIPTO" and it.canal != canal_f:
                continue
        if mon_f:
            coincide_mon = (
                mon_f in it.moneda.upper()
                or (it.contrapartida_texto and mon_f in it.contrapartida_texto.upper())
                or (it.moneda_comision and mon_f in it.moneda_comision.upper())
            )
            if not coincide_mon:
                continue
        if red_f and it.red.upper() != red_f:
            continue
        if q_f:
            campos = (
                it.categoria_origen,
                it.moneda,
                it.red,
                it.memo_tag or "",
                it.origen_etiqueta,
                it.destino_etiqueta,
                it.tx_id_blockchain or "",
                it.order_id or "",
                it.notas or "",
            )
            if not any(q_f in c.lower() for c in campos):
                continue
        filtrados_base.append(it)

    # KPIs comparativos calculados sobre ambos sentidos bajo los filtros actuales
    entradas = [it for it in filtrados_base if it.sentido == "ENTRADA"]
    salidas = [it for it in filtrados_base if it.sentido == "SALIDA"]

    ent_eur = sum(((it.valor_eur_operacion or Decimal("0")) for it in entradas), Decimal("0"))
    sal_eur = sum(((it.valor_eur_operacion or Decimal("0")) for it in salidas), Decimal("0"))
    com_eur = sum(((it.valor_eur_comision or Decimal("0")) for it in filtrados_base), Decimal("0"))
    ent_fiat_eur = sum(
        ((it.valor_eur_operacion or Decimal("0")) for it in entradas if it.canal == "FIAT"),
        Decimal("0"),
    )
    ent_cripto_eur = sum(
        ((it.valor_eur_operacion or Decimal("0")) for it in entradas if it.canal.startswith("CRIPTO")),
        Decimal("0"),
    )
    sal_fiat_eur = sum(
        ((it.valor_eur_operacion or Decimal("0")) for it in salidas if it.canal == "FIAT"),
        Decimal("0"),
    )
    sal_cripto_eur = sum(
        ((it.valor_eur_operacion or Decimal("0")) for it in salidas if it.canal.startswith("CRIPTO")),
        Decimal("0"),
    )

    kpis = KpisFlujos(
        total_todas=len(filtrados_base),
        total_entradas=len(entradas),
        total_salidas=len(salidas),
        entradas_eur=_q2(ent_eur),
        salidas_eur=_q2(sal_eur),
        flujo_neto_eur=_q2(ent_eur - sal_eur),
        comisiones_eur=_q2(com_eur),
        entradas_fiat_eur=_q2(ent_fiat_eur),
        entradas_cripto_eur=_q2(ent_cripto_eur),
        salidas_fiat_eur=_q2(sal_fiat_eur),
        salidas_cripto_eur=_q2(sal_cripto_eur),
    )

    if sentido_norm == "ENTRADA":
        items_sentido = entradas
    elif sentido_norm == "SALIDA":
        items_sentido = salidas
    else:
        items_sentido = filtrados_base

    total = len(items_sentido)
    total_paginas = max((total + tamano - 1) // tamano, 1)
    pagina_ok = min(max(pagina, 1), total_paginas)
    inicio = (pagina_ok - 1) * tamano
    items_pagina = items_sentido[inicio : inicio + tamano]

    return {
        "total": total,
        "pagina": pagina_ok,
        "tamano": tamano,
        "total_paginas": total_paginas,
        "kpis": kpis,
        "redes_disponibles": redes_disponibles,
        "items": items_pagina,
        "todos_filtrados": items_sentido,
        "sentido": sentido_norm,
        "alcance": alcance_norm,
        "canal": canal_f,
        "moneda": (moneda or "").strip().upper(),
        "red": (red or "").strip(),
        "q": (q or "").strip(),
        "anio": anio,
    }


def obtener_flujo_por_id(db: Session, tx_id: int) -> FlujoCuentaOut | None:
    """Devuelve una fila enriquecida individual tras actualizar su estado (p. ej. traspaso propio)."""
    tx = db.get(TransaccionUnificada, tx_id)
    if tx is None:
        return None
    res = _clasificar_transaccion_flujo(tx, "TODOS_INCL_EARN")
    if res is None:
        return None
    sent, canal_base = res
    meta_map = _cargar_metadatos_api(db, [tx.clave_idempotencia])
    return _construir_flujo_item(tx, sent, canal_base, meta_map.get(tx.clave_idempotencia))


_CABECERAS_EXPORT = [
    "ID",
    "Fecha Madrid",
    "Año",
    "Sentido",
    "Canal",
    "Tipo Evento",
    "Categoría Binance",
    "Moneda / Token",
    "Cantidad",
    "Contrapartida",
    "Moneda Comisión",
    "Cantidad Comisión",
    "Comisión (EUR)",
    "Valor Operación (EUR)",
    "Red / Método",
    "Memo / Tag",
    "Dirección Origen (Salida)",
    "Dirección Destino (Entrada)",
    "TxID Blockchain",
    "Order ID",
    "Traspaso Propio",
    "Fuente",
    "Notas",
]


def _fila_export(it: FlujoCuentaOut) -> list[Any]:
    return [
        it.id,
        it.fecha_madrid,
        it.anio_fiscal,
        it.sentido,
        it.canal_legible,
        it.tipo_evento,
        it.categoria_origen,
        it.moneda,
        it.cantidad_texto,
        it.contrapartida_texto or "",
        it.moneda_comision or "",
        it.cantidad_comision_texto or "",
        float(it.valor_eur_comision) if it.valor_eur_comision is not None else "",
        float(it.valor_eur_operacion) if it.valor_eur_operacion is not None else "",
        it.red,
        it.memo_tag or "",
        it.origen_etiqueta,
        it.destino_etiqueta,
        it.tx_id_blockchain or "",
        it.order_id or "",
        "SÍ" if it.es_traspaso_propio else "NO",
        it.origen_dato,
        it.notas or "",
    ]


def generar_csv_flujos_bytes(items: list[FlujoCuentaOut]) -> bytes:
    """Exporta los flujos filtrados a CSV UTF-8 con BOM para apertura directa en Excel."""
    buffer = io.StringIO()
    escritor = csv.writer(buffer)
    escritor.writerow(_CABECERAS_EXPORT)
    for it in items:
        escritor.writerow(_fila_export(it))
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")


def generar_excel_flujos_bytes(items: list[FlujoCuentaOut]) -> bytes:
    """Exporta los flujos filtrados a un libro Excel .xlsx formateado."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Entradas y Salidas"

    relleno_cab = PatternFill(start_color="20252C", end_color="20252C", fill_type="solid")
    fuente_cab = Font(color="F0F2F5", bold=True, size=11)
    ws.append(_CABECERAS_EXPORT)
    for celda in ws[1]:
        celda.fill = relleno_cab
        celda.font = fuente_cab
        celda.alignment = Alignment(horizontal="center", vertical="center")

    for it in items:
        ws.append(_fila_export(it))

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(_CABECERAS_EXPORT))}{max(len(items) + 1, 1)}"
    for col in ws.columns:
        letra = col[0].column_letter
        largo = max((len(str(c.value or "")) for c in col), default=10)
        ws.column_dimensions[letra].width = min(max(largo + 3, 12), 48)

    salida = io.BytesIO()
    wb.save(salida)
    return salida.getvalue()
