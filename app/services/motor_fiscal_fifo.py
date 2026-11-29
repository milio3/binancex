"""Motor fiscal AEAT con método FIFO estricto por activo homogéneo y cálculo en EUR."""

from collections import defaultdict, deque
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from app.models.fiscal import CotizacionHistoricaEur, InstantaneaSaldo, LoteFifo, ResumenCuadreActivo, TransmisionFifo
from app.models.tipos import normalizar_decimal_str
from app.models.transacciones import TransaccionUnificada

DOS_DECIMALES = Decimal("0.01")
OCHO_DECIMALES = Decimal("0.00000001")


def _q2(valor: Decimal) -> Decimal:
    return valor.quantize(DOS_DECIMALES)


def _q8(valor: Decimal) -> Decimal:
    return valor.quantize(OCHO_DECIMALES)


def _crear_lote(
    db: Session,
    colas: dict[str, deque[LoteFifo]],
    moneda: str,
    tx_id: int,
    fecha_utc: datetime,
    cantidad: Decimal,
    coste_total_eur: Decimal,
    origen_tipo: str,
) -> None:
    if cantidad <= 0 or moneda == "EUR":
        return
    coste_unitario = coste_total_eur / cantidad if cantidad > 0 else Decimal("0")
    lote = LoteFifo(
        moneda=moneda,
        transaccion_origen_id=tx_id,
        fecha_adquisicion_utc=fecha_utc,
        cantidad_inicial=cantidad,
        cantidad_disponible=cantidad,
        coste_unitario_eur=_q8(coste_unitario),
        coste_total_eur=_q8(coste_total_eur),
        origen_tipo=origen_tipo,
    )
    db.add(lote)
    db.flush()
    colas[moneda].append(lote)


def _consumir_fifo(
    db: Session,
    colas: dict[str, deque[LoteFifo]],
    tx: TransaccionUnificada,
    moneda: str,
    cantidad_a_consumir: Decimal,
    valor_transmision_total_eur: Decimal,
    rol: str,
) -> list[TransmisionFifo]:
    """Consume la cantidad solicitada en orden FIFO estricto registrando cada lote."""
    if cantidad_a_consumir <= 0 or moneda == "EUR":
        return []

    cola = colas[moneda]
    pendiente = cantidad_a_consumir
    transmisiones: list[TransmisionFifo] = []

    while pendiente > Decimal("0") and cola:
        lote = cola[0]
        disponible = lote.cantidad_disponible
        if disponible <= Decimal("0"):
            cola.popleft()
            continue

        consumido = min(pendiente, disponible)
        proporcion_tx = consumido / cantidad_a_consumir
        valor_parte_eur = valor_transmision_total_eur * proporcion_tx

        if consumido == lote.cantidad_inicial:
            coste_parte_eur = lote.coste_total_eur
        else:
            coste_parte_eur = consumido * lote.coste_unitario_eur

        ganancia = Decimal("0") if rol == "COMISION_RETIRO_RED" else (valor_parte_eur - coste_parte_eur)
        dias = max((tx.fecha_utc.date() - lote.fecha_adquisicion_utc.date()).days, 0)

        lote.cantidad_disponible = disponible - consumido
        if lote.cantidad_disponible <= Decimal("0"):
            lote.cantidad_disponible = Decimal("0")
            cola.popleft()

        reg = TransmisionFifo(
            transaccion_id=tx.id,
            lote_id=lote.id,
            anio_fiscal=tx.anio_fiscal,
            moneda=moneda,
            rol=rol,
            fecha_adquisicion_utc=lote.fecha_adquisicion_utc,
            fecha_transmision_utc=tx.fecha_utc,
            dias_tenencia=dias,
            cantidad_consumida=consumido,
            valor_transmision_eur=_q8(valor_parte_eur),
            coste_adquisicion_eur=_q8(coste_parte_eur),
            ganancia_perdida_eur=_q8(ganancia),
            es_hueco_fifo=False,
        )
        db.add(reg)
        transmisiones.append(reg)
        pendiente -= consumido

    if pendiente > Decimal("0.00000001"):
        proporcion_hueco = pendiente / cantidad_a_consumir
        valor_hueco_eur = valor_transmision_total_eur * proporcion_hueco
        reg_hueco = TransmisionFifo(
            transaccion_id=tx.id,
            lote_id=None,
            anio_fiscal=tx.anio_fiscal,
            moneda=moneda,
            rol=rol,
            fecha_adquisicion_utc=tx.fecha_utc,
            fecha_transmision_utc=tx.fecha_utc,
            dias_tenencia=0,
            cantidad_consumida=pendiente,
            valor_transmision_eur=_q8(valor_hueco_eur),
            coste_adquisicion_eur=Decimal("0"),
            ganancia_perdida_eur=_q8(valor_hueco_eur),
            es_hueco_fifo=True,
        )
        db.add(reg_hueco)
        transmisiones.append(reg_hueco)

    return transmisiones


def recalcular_fiscal_fifo(
    db: Session,
    progreso_callback: Callable[[int, int, str], None] | None = None,
) -> dict[str, object]:
    """Recalcula íntegramente las colas FIFO AEAT sobre todo el Libro Maestro."""
    if progreso_callback is not None:
        progreso_callback(0, 100, "Reiniciando colas y lotes FIFO...")
    db.execute(delete(TransmisionFifo))
    db.execute(delete(LoteFifo))
    db.flush()

    transacciones = db.scalars(
        select(TransaccionUnificada).order_by(TransaccionUnificada.fecha_utc.asc(), TransaccionUnificada.id.asc())
    ).all()

    colas: dict[str, deque[LoteFifo]] = defaultdict(deque)
    total_transmisiones = 0
    huecos = 0
    total_tx = max(len(transacciones), 1)

    for idx_tx, tx in enumerate(transacciones, start=1):
        if progreso_callback is not None and (idx_tx == 1 or idx_tx % 500 == 0 or idx_tx == len(transacciones)):
            progreso_callback(idx_tx, total_tx, f"Procesando FIFO {idx_tx}/{len(transacciones)}...")
        valor_op = tx.valor_eur_operacion or Decimal("0")
        valor_fee = tx.valor_eur_comision or Decimal("0")
        m_in = tx.moneda_entrada
        c_in = tx.cantidad_entrada or Decimal("0")
        m_out = tx.moneda_salida
        c_out = tx.cantidad_salida or Decimal("0")
        m_fee = tx.moneda_comision
        c_fee = tx.cantidad_comision or Decimal("0")

        if tx.tipo_evento in {"DEPOSITO_FIAT", "RETIRO_FIAT", "MOVIMIENTO_INTERNO", "AJUSTE_OTRO"}:
            continue

        # 1. Ingresos pasivos o reembolsos (crean lote FIFO por su valor de mercado en EUR)
        if tx.tipo_evento in {"INGRESO_EARN", "INGRESO_AIRDROP", "REEMBOLSO_FEE"}:
            if m_in and c_in > 0:
                _crear_lote(db, colas, m_in, tx.id, tx.fecha_utc, c_in, valor_op, tx.tipo_evento)
            continue

        # 2. Depósito cripto externo
        if tx.tipo_evento == "DEPOSITO_CRIPTO":
            if m_in and c_in > 0:
                _crear_lote(db, colas, m_in, tx.id, tx.fecha_utc, c_in, valor_op, "DEPOSITO_CRIPTO")
            continue

        # 3. Retiro cripto
        if tx.tipo_evento == "RETIRO_CRIPTO":
            if tx.es_traspaso_propio:
                # Se conservan los lotes principales vivos y se descuenta solo la comisión de red
                if m_fee and c_fee > 0 and m_fee != "EUR":
                    generadas = _consumir_fifo(
                        db,
                        colas,
                        tx,
                        moneda=m_fee,
                        cantidad_a_consumir=c_fee,
                        valor_transmision_total_eur=Decimal("0"),
                        rol="COMISION_RETIRO_RED",
                    )
                    total_transmisiones += len(generadas)
                    huecos += sum(1 for g in generadas if g.es_hueco_fifo)
            else:
                # Retiro marcado como disposición gravable (ej. pago a tercero)
                if m_out and c_out > 0:
                    generadas = _consumir_fifo(
                        db,
                        colas,
                        tx,
                        moneda=m_out,
                        cantidad_a_consumir=c_out,
                        valor_transmision_total_eur=max(valor_op - valor_fee, Decimal("0")),
                        rol="PRINCIPAL",
                    )
                    total_transmisiones += len(generadas)
                    huecos += sum(1 for g in generadas if g.es_hueco_fifo)
            continue

        # 4. Compra cripto con EUR
        if tx.tipo_evento == "COMPRA":
            fee_tercera_moneda = bool(m_fee and c_fee > 0 and m_fee not in {"EUR", m_in})
            if fee_tercera_moneda and m_fee is not None:
                generadas_fee = _consumir_fifo(
                    db,
                    colas,
                    tx,
                    moneda=m_fee,
                    cantidad_a_consumir=c_fee,
                    valor_transmision_total_eur=valor_fee,
                    rol="COMISION_TERCERA_MONEDA",
                )
                total_transmisiones += len(generadas_fee)
                huecos += sum(1 for g in generadas_fee if g.es_hueco_fifo)

            if m_in and c_in > 0:
                cantidad_neta = c_in - c_fee if (m_fee == m_in and c_fee > 0) else c_in
                coste_total = valor_op if m_fee == m_in else valor_op + valor_fee
                _crear_lote(db, colas, m_in, tx.id, tx.fecha_utc, cantidad_neta, coste_total, "COMPRA")
            continue

        # 5. Venta cripto a EUR
        if tx.tipo_evento == "VENTA":
            fee_tercera_moneda = bool(m_fee and c_fee > 0 and m_fee not in {"EUR", m_out})
            if fee_tercera_moneda and m_fee is not None:
                generadas_fee = _consumir_fifo(
                    db,
                    colas,
                    tx,
                    moneda=m_fee,
                    cantidad_a_consumir=c_fee,
                    valor_transmision_total_eur=valor_fee,
                    rol="COMISION_TERCERA_MONEDA",
                )
                total_transmisiones += len(generadas_fee)
                huecos += sum(1 for g in generadas_fee if g.es_hueco_fifo)

            if m_out and c_out > 0:
                # Si la comisión ya se restó de la entrada en EUR, valor_op es bruto y restamos valor_fee
                valor_neto = max(valor_op - valor_fee, Decimal("0"))
                generadas = _consumir_fifo(
                    db,
                    colas,
                    tx,
                    moneda=m_out,
                    cantidad_a_consumir=c_out,
                    valor_transmision_total_eur=valor_neto,
                    rol="PRINCIPAL",
                )
                total_transmisiones += len(generadas)
                huecos += sum(1 for g in generadas if g.es_hueco_fifo)
            continue

        # 6. Permuta cripto-cripto o conversión de polvo a BNB
        if tx.tipo_evento in {"PERMUTA", "CONVERSION_POLVO"}:
            fee_tercera = bool(m_fee and c_fee > 0 and m_fee not in {"EUR", m_in, m_out})
            if fee_tercera and m_fee is not None:
                generadas_fee = _consumir_fifo(
                    db,
                    colas,
                    tx,
                    moneda=m_fee,
                    cantidad_a_consumir=c_fee,
                    valor_transmision_total_eur=valor_fee,
                    rol="COMISION_TERCERA_MONEDA",
                )
                total_transmisiones += len(generadas_fee)
                huecos += sum(1 for g in generadas_fee if g.es_hueco_fifo)

            if m_out and c_out > 0:
                valor_tx_salida = max(valor_op - (valor_fee if m_fee == m_out else Decimal("0")), Decimal("0"))
                generadas = _consumir_fifo(
                    db,
                    colas,
                    tx,
                    moneda=m_out,
                    cantidad_a_consumir=c_out,
                    valor_transmision_total_eur=valor_tx_salida,
                    rol="PRINCIPAL",
                )
                total_transmisiones += len(generadas)
                huecos += sum(1 for g in generadas if g.es_hueco_fifo)

            if m_in and c_in > 0:
                cantidad_neta_in = c_in - c_fee if (m_fee == m_in and c_fee > 0) else c_in
                coste_lote_in = valor_op if m_fee == m_in else valor_op + (valor_fee if fee_tercera else Decimal("0"))
                _crear_lote(db, colas, m_in, tx.id, tx.fecha_utc, cantidad_neta_in, coste_lote_in, tx.tipo_evento)
            continue

        # 7. Ajustes excepcionales (Launchpad, consolidaciones de una sola pata, recuperaciones)
        if tx.tipo_evento == "AJUSTE_OTRO":
            if m_out and c_out > 0 and m_out != "EUR":
                generadas = _consumir_fifo(
                    db,
                    colas,
                    tx,
                    moneda=m_out,
                    cantidad_a_consumir=c_out,
                    valor_transmision_total_eur=valor_op,
                    rol="PRINCIPAL",
                )
                total_transmisiones += len(generadas)
                huecos += sum(1 for g in generadas if g.es_hueco_fifo)
            if m_in and c_in > 0 and m_in != "EUR":
                _crear_lote(db, colas, m_in, tx.id, tx.fecha_utc, c_in, valor_op, "AJUSTE_OTRO")

    db.commit()
    return {
        "total_transacciones_evaluadas": len(transacciones),
        "total_transmisiones_fifo": total_transmisiones,
        "huecos_fifo": huecos,
    }


def obtener_resumen_fiscal_anual(db: Session, anio: int | None = None) -> dict[str, object]:
    """Agrega métricas fiscales AEAT para un año concreto o el histórico completo."""
    q_tx = select(TransaccionUnificada)
    q_tr = select(TransmisionFifo)
    if anio is not None:
        q_tx = q_tx.where(TransaccionUnificada.anio_fiscal == anio)
        q_tr = q_tr.where(TransmisionFifo.anio_fiscal == anio)

    txs = db.scalars(q_tx).all()
    trs = db.scalars(q_tr).all()

    valor_tx = sum((t.valor_transmision_eur for t in trs), Decimal("0"))
    coste_tx = sum((t.coste_adquisicion_eur for t in trs), Decimal("0"))
    ganancia_neta = sum((t.ganancia_perdida_eur for t in trs), Decimal("0"))
    ganancias_brutas = sum((t.ganancia_perdida_eur for t in trs if t.ganancia_perdida_eur > 0), Decimal("0"))
    perdidas_brutas = sum((t.ganancia_perdida_eur for t in trs if t.ganancia_perdida_eur < 0), Decimal("0"))
    huecos = sum(1 for t in trs if t.es_hueco_fifo)

    ingresos_earn = sum(
        ((tx.valor_eur_operacion or Decimal("0")) for tx in txs if tx.tipo_evento == "INGRESO_EARN"),
        Decimal("0"),
    )
    ingresos_airdrops = sum(
        ((tx.valor_eur_operacion or Decimal("0")) for tx in txs if tx.tipo_evento == "INGRESO_AIRDROP"),
        Decimal("0"),
    )
    reembolsos = sum(
        ((tx.valor_eur_operacion or Decimal("0")) for tx in txs if tx.tipo_evento == "REEMBOLSO_FEE"),
        Decimal("0"),
    )
    comisiones = sum(((tx.valor_eur_comision or Decimal("0")) for tx in txs), Decimal("0"))

    return {
        "anio": anio,
        "total_transacciones": len(txs),
        "total_transmisiones_fifo": len(trs),
        "valor_transmision_total_eur": _q2(valor_tx),
        "coste_adquisicion_total_eur": _q2(coste_tx),
        "ganancia_patrimonial_neta_eur": _q2(ganancia_neta),
        "ganancias_brutas_eur": _q2(ganancias_brutas),
        "perdidas_brutas_eur": _q2(perdidas_brutas),
        "ingresos_earn_eur": _q2(ingresos_earn),
        "ingresos_airdrops_otros_eur": _q2(ingresos_airdrops),
        "reembolsos_fee_eur": _q2(reembolsos),
        "comisiones_totales_eur": _q2(comisiones),
        "huecos_fifo_detectados": huecos,
    }


MESES_CORTOS = ("Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic")
PALETA_GRAFICAS = ("#8AB4F8", "#7DD9A5", "#F2CC7D", "#FF9292", "#B5A8F8", "#ADB6C2")
ETIQUETAS_TIPO = {
    "COMPRA": "Compras",
    "VENTA": "Ventas",
    "PERMUTA": "Permutas",
    "INGRESO_EARN": "Simple Earn",
    "INGRESO_AIRDROP": "Airdrops / Launchpool",
    "REEMBOLSO_FEE": "Rebates",
    "CONVERSION_POLVO": "Polvo a BNB",
    "DEPOSITO_FIAT": "Depósitos Fiat",
    "RETIRO_FIAT": "Retiros Fiat",
    "DEPOSITO_CRIPTO": "Depósitos Cripto",
    "RETIRO_CRIPTO": "Retiros Cripto",
    "MOVIMIENTO_INTERNO": "Internos",
}


def obtener_datos_analiticos(
    db: Session,
    anio: int | None = None,
    moneda: str | None = None,
    tipo: str | None = None,
    solo_saldo: bool = False,
) -> dict[str, Any]:
    """Genera series agregadas y KPIs para el informe visual con gráficas SVG."""
    mon_filtro = moneda.strip().upper() if moneda and moneda.strip() else None
    tipo_filtro = tipo.strip().upper() if tipo and tipo.strip() else None
    mapa_grupos_tipo: dict[str, set[str]] = {
        "ENTRADAS": {"DEPOSITO_FIAT", "DEPOSITO_CRIPTO", "COMPRA"},
        "SALIDAS": {"RETIRO_FIAT", "RETIRO_CRIPTO", "VENTA"},
        "TRADING": {"COMPRA", "VENTA", "PERMUTA", "CONVERSION_POLVO", "AJUSTE_OTRO"},
        "PASIVOS": {"INGRESO_EARN", "INGRESO_AIRDROP", "REEMBOLSO_FEE"},
        "INTERNOS": {"MOVIMIENTO_INTERNO"},
    }
    tipos_objetivo = mapa_grupos_tipo.get(tipo_filtro, {tipo_filtro}) if tipo_filtro else None

    q_tx = select(TransaccionUnificada)
    q_tr = select(TransmisionFifo)
    if anio is not None:
        q_tx = q_tx.where(TransaccionUnificada.anio_fiscal == anio)
        q_tr = q_tr.where(TransmisionFifo.anio_fiscal == anio)
    if mon_filtro:
        q_tx = q_tx.where(
            or_(
                TransaccionUnificada.moneda_entrada == mon_filtro,
                TransaccionUnificada.moneda_salida == mon_filtro,
                TransaccionUnificada.moneda_comision == mon_filtro,
            )
        )
        q_tr = q_tr.where(TransmisionFifo.moneda == mon_filtro)
    if tipos_objetivo is not None:
        q_tx = q_tx.where(TransaccionUnificada.tipo_evento.in_(tipos_objetivo))

    txs = list(db.scalars(q_tx).all())
    trs = list(db.scalars(q_tr).all())
    if tipos_objetivo is not None:
        tx_ids = {tx.id for tx in txs}
        trs = [tr for tr in trs if tr.transaccion_id in tx_ids]

    ganancias_brutas = sum((t.ganancia_perdida_eur for t in trs if t.ganancia_perdida_eur > 0), Decimal("0"))
    perdidas_brutas = sum((t.ganancia_perdida_eur for t in trs if t.ganancia_perdida_eur < 0), Decimal("0"))
    resultado_neto = ganancias_brutas + perdidas_brutas
    volumen_operado = sum(
        ((tx.valor_eur_operacion or Decimal("0")) for tx in txs if tx.tipo_evento in {"COMPRA", "VENTA", "PERMUTA"}),
        Decimal("0"),
    )
    rendimientos_pasivos = sum(
        (
            (tx.valor_eur_operacion or Decimal("0"))
            for tx in txs
            if tx.tipo_evento in {"INGRESO_EARN", "INGRESO_AIRDROP"}
        ),
        Decimal("0"),
    )
    comisiones_eur = sum(((tx.valor_eur_comision or Decimal("0")) for tx in txs), Decimal("0"))
    reembolsos_eur = sum(
        ((tx.valor_eur_operacion or Decimal("0")) for tx in txs if tx.tipo_evento == "REEMBOLSO_FEE"),
        Decimal("0"),
    )

    # Serie temporal (mensual si hay año, anual si es histórico)
    cubos: dict[str, dict[str, Decimal]] = defaultdict(
        lambda: {"ganancias": Decimal("0"), "perdidas": Decimal("0"), "pasivos": Decimal("0")}
    )
    if anio is not None:
        claves_orden = list(MESES_CORTOS)
        for m in claves_orden:
            _ = cubos[m]
        for tr in trs:
            et = MESES_CORTOS[tr.fecha_transmision_utc.month - 1]
            if tr.ganancia_perdida_eur >= 0:
                cubos[et]["ganancias"] += tr.ganancia_perdida_eur
            else:
                cubos[et]["perdidas"] += abs(tr.ganancia_perdida_eur)
        for tx in txs:
            if tx.tipo_evento in {"INGRESO_EARN", "INGRESO_AIRDROP"}:
                et = MESES_CORTOS[tx.fecha_utc.month - 1]
                cubos[et]["pasivos"] += tx.valor_eur_operacion or Decimal("0")
    else:
        anios_set = {tx.anio_fiscal for tx in txs} | {tr.anio_fiscal for tr in trs}
        claves_orden = [str(a) for a in sorted(anios_set)]
        for c in claves_orden:
            _ = cubos[c]
        for tr in trs:
            et = str(tr.anio_fiscal)
            if tr.ganancia_perdida_eur >= 0:
                cubos[et]["ganancias"] += tr.ganancia_perdida_eur
            else:
                cubos[et]["perdidas"] += abs(tr.ganancia_perdida_eur)
        for tx in txs:
            if tx.tipo_evento in {"INGRESO_EARN", "INGRESO_AIRDROP"}:
                et = str(tx.anio_fiscal)
                cubos[et]["pasivos"] += tx.valor_eur_operacion or Decimal("0")

    max_serie = max(
        [
            max(cubos[c]["ganancias"], cubos[c]["perdidas"], cubos[c]["pasivos"])
            for c in claves_orden
        ]
        or [Decimal("1")],
    )
    if max_serie <= 0:
        max_serie = Decimal("1")

    serie_temporal = []
    for c in claves_orden:
        g = _q2(cubos[c]["ganancias"])
        p = _q2(cubos[c]["perdidas"])
        pas = _q2(cubos[c]["pasivos"])
        serie_temporal.append(
            {
                "etiqueta": c,
                "ganancias": g,
                "perdidas": p,
                "pasivos": pas,
                "neto": _q2(g - p),
                "alt_ganancias_pct": round(float(g / max_serie * Decimal("100")), 1),
                "alt_perdidas_pct": round(float(p / max_serie * Decimal("100")), 1),
                "alt_pasivos_pct": round(float(pas / max_serie * Decimal("100")), 1),
            }
        )

    # Distribución de operaciones por tipo para gráfico donut SVG (radio=54, circunferencia=339.292)
    conteo_tipos: dict[str, int] = defaultdict(int)
    for tx in txs:
        conteo_tipos[tx.tipo_evento] += 1
    ordenados_tipos = sorted(conteo_tipos.items(), key=lambda kv: (-kv[1], kv[0]))
    top_tipos = ordenados_tipos[:5]
    resto_tipos = sum(c for _, c in ordenados_tipos[5:])
    if resto_tipos > 0:
        top_tipos.append(("OTROS", resto_tipos))

    total_op_donut = sum(c for _, c in top_tipos) or 1
    circunferencia = 339.292
    acumulado_offset = 0.0
    distribucion_tipos = []
    for idx_t, (tipo_clave, cant) in enumerate(top_tipos):
        frac = cant / total_op_donut
        longitud = round(frac * circunferencia, 2)
        color = PALETA_GRAFICAS[idx_t % len(PALETA_GRAFICAS)]
        distribucion_tipos.append(
            {
                "tipo": tipo_clave,
                "etiqueta": ETIQUETAS_TIPO.get(tipo_clave, "Otros tipos" if tipo_clave == "OTROS" else tipo_clave),
                "cantidad": cant,
                "porcentaje": round(frac * 100.0, 1),
                "color": color,
                "dasharray": f"{longitud} {circunferencia}",
                "dashoffset": round(-acumulado_offset, 2),
            }
        )
        acumulado_offset += longitud

    # Top activos por volumen valorado en EUR
    volumen_moneda: dict[str, Decimal] = defaultdict(Decimal)
    ops_moneda: dict[str, int] = defaultdict(int)
    for tx in txs:
        val = tx.valor_eur_operacion or Decimal("0")
        mon = tx.moneda_entrada if tx.moneda_entrada and tx.moneda_entrada != "EUR" else tx.moneda_salida
        if mon and mon != "EUR":
            volumen_moneda[mon] += val
            ops_moneda[mon] += 1

    top_monedas_ord = sorted(volumen_moneda.items(), key=lambda kv: (-kv[1], kv[0]))[:7]
    max_vol_mon = max((v for _, v in top_monedas_ord), default=Decimal("1"))
    if max_vol_mon <= 0:
        max_vol_mon = Decimal("1")

    top_activos = [
        {
            "moneda": m,
            "volumen_eur": _q2(v),
            "operaciones": ops_moneda[m],
            "ancho_pct": round(float(v / max_vol_mon * Decimal("100")), 1),
        }
        for m, v in top_monedas_ord
    ]

    monedas_disp = sorted(
        {
            m
            for tx in db.scalars(select(TransaccionUnificada)).all()
            for m in (tx.moneda_entrada, tx.moneda_salida)
            if m and m != "EUR"
        }
    )

    # Resumen y detalle de movimientos Fiat (depósitos, retiros y compras/ventas con EUR)
    monedas_fiat = {"EUR", "USD", "GBP"}
    q_fiat = select(TransaccionUnificada).where(
        or_(
            TransaccionUnificada.tipo_evento.in_(["DEPOSITO_FIAT", "RETIRO_FIAT"]),
            TransaccionUnificada.moneda_entrada.in_(monedas_fiat),
            TransaccionUnificada.moneda_salida.in_(monedas_fiat),
        )
    )
    if anio is not None:
        q_fiat = q_fiat.where(TransaccionUnificada.anio_fiscal == anio)
    if mon_filtro:
        q_fiat = q_fiat.where(
            or_(
                TransaccionUnificada.moneda_entrada == mon_filtro,
                TransaccionUnificada.moneda_salida == mon_filtro,
            )
        )
    if tipos_objetivo is not None:
        q_fiat = q_fiat.where(TransaccionUnificada.tipo_evento.in_(tipos_objetivo))
    txs_fiat = list(db.scalars(q_fiat.order_by(TransaccionUnificada.fecha_utc.asc(), TransaccionUnificada.id.asc())).all())

    total_depositado_eur = Decimal("0")
    total_retirado_eur = Decimal("0")
    total_compras_fiat_eur = Decimal("0")
    total_ventas_fiat_eur = Decimal("0")
    movimientos_fiat: list[dict[str, Any]] = []

    for tx in txs_fiat:
        # Excluir micro-intereses Earn en EUR de la tabla de compras/depósitos Fiat para no ensuciarla
        if tx.tipo_evento in {"INGRESO_EARN", "INGRESO_AIRDROP", "REEMBOLSO_FEE"}:
            continue
        val_eur = tx.valor_eur_operacion or Decimal("0")
        if tx.tipo_evento == "DEPOSITO_FIAT":
            total_depositado_eur += val_eur
        elif tx.tipo_evento == "RETIRO_FIAT":
            total_retirado_eur += val_eur
        elif tx.tipo_evento == "COMPRA" and tx.moneda_salida in monedas_fiat:
            total_compras_fiat_eur += val_eur
        elif tx.tipo_evento == "VENTA" and tx.moneda_entrada in monedas_fiat:
            total_ventas_fiat_eur += val_eur

        movimientos_fiat.append(
            {
                "id": tx.id,
                "fecha": tx.fecha_madrid[:19].replace("T", " "),
                "tipo": tx.tipo_evento,
                "tipo_legible": ETIQUETAS_TIPO.get(tx.tipo_evento, tx.tipo_evento),
                "categoria": tx.categoria_origen,
                "moneda_entrada": tx.moneda_entrada,
                "cantidad_entrada": normalizar_decimal_str(tx.cantidad_entrada) if tx.cantidad_entrada is not None else None,
                "moneda_salida": tx.moneda_salida,
                "cantidad_salida": normalizar_decimal_str(tx.cantidad_salida) if tx.cantidad_salida is not None else None,
                "moneda_comision": tx.moneda_comision,
                "cantidad_comision": normalizar_decimal_str(tx.cantidad_comision) if tx.cantidad_comision is not None else None,
                "valor_eur": _q2(val_eur),
                "origen": tx.origen_dato,
            }
        )

    # Balance final por criptomoneda: combina Instantánea API real + Lotes FIFO vivos + Cuadre
    instantaneas = {s.moneda: s for s in db.scalars(select(InstantaneaSaldo)).all()}
    cuadres = {c.moneda: c for c in db.scalars(select(ResumenCuadreActivo)).all()}
    lotes_vivos = list(db.scalars(select(LoteFifo).where(LoteFifo.cantidad_disponible > 0)).all())

    fifo_cant: dict[str, Decimal] = defaultdict(Decimal)
    fifo_coste: dict[str, Decimal] = defaultdict(Decimal)
    for lote in lotes_vivos:
        fifo_cant[lote.moneda] += lote.cantidad_disponible
        fifo_coste[lote.moneda] += lote.cantidad_disponible * lote.coste_unitario_eur

    monedas_balance = set(instantaneas.keys()) | set(fifo_cant.keys())
    if mon_filtro:
        monedas_balance = {m for m in monedas_balance if m == mon_filtro}

    balances_activos: list[dict[str, Any]] = []
    for mon in monedas_balance:
        inst = instantaneas.get(mon)
        cuadre = cuadres.get(mon)
        s_api = inst.saldo_total_api if inst else Decimal("0")
        s_spot = inst.saldo_spot if inst else Decimal("0")
        s_earn = inst.saldo_earn if inst else Decimal("0")
        s_fund = inst.saldo_funding if inst else Decimal("0")
        cant_fifo = fifo_cant.get(mon, Decimal("0"))
        coste_fifo = _q2(fifo_coste.get(mon, Decimal("0")))

        # Omitir monedas con saldo API 0 y coste FIFO 0 y sin presencia relevante
        if s_api == 0 and cant_fifo == 0:
            continue
        if solo_saldo and s_api <= 0:
            continue

        balances_activos.append(
            {
                "moneda": mon,
                "saldo_api": normalizar_decimal_str(s_api),
                "saldo_api_num": float(s_api),
                "saldo_spot": normalizar_decimal_str(s_spot),
                "saldo_earn": normalizar_decimal_str(s_earn),
                "saldo_funding": normalizar_decimal_str(s_fund),
                "cantidad_fifo": normalizar_decimal_str(cant_fifo),
                "coste_vivo_eur": coste_fifo,
                "estado_cuadre": cuadre.estado if cuadre else "SIN_CUADRE",
                "diferencia_cuadre": normalizar_decimal_str(cuadre.diferencia) if cuadre else "0",
            }
        )

    balances_activos.sort(
        key=lambda b: (
            0 if b["saldo_api_num"] > 0 else 1,
            -float(b["coste_vivo_eur"]),
            -b["saldo_api_num"],
            b["moneda"],
        )
    )

    coste_vivo_total = _q2(sum((b["coste_vivo_eur"] for b in balances_activos), Decimal("0")))
    max_coste_bal = max((b["coste_vivo_eur"] for b in balances_activos), default=Decimal("1"))
    if max_coste_bal <= 0:
        max_coste_bal = Decimal("1")
    for b in balances_activos:
        b["ancho_coste_pct"] = round(float(b["coste_vivo_eur"] / max_coste_bal * Decimal("100")), 1)

    todos_cuadres = list(cuadres.values())
    resumen_balances = {
        "activos_con_saldo_api": sum(1 for s in instantaneas.values() if s.saldo_total_api > 0),
        "coste_vivo_total_eur": coste_vivo_total,
        "activos_cuadrados": sum(1 for c in todos_cuadres if c.estado == "CUADRADO"),
        "activos_descuadre": sum(1 for c in todos_cuadres if c.estado == "DESCUADRE"),
        "total_activos_cuadre": len(todos_cuadres),
    }

    # Resumen por año y moneda (entradas, salidas, nº operaciones y resultado FIFO)
    agg_anio_mon: dict[tuple[int, str], dict[str, Any]] = {}

    def _cubo_am(a: int, m: str) -> dict[str, Any]:
        clave = (a, m)
        if clave not in agg_anio_mon:
            agg_anio_mon[clave] = {
                "anio": a,
                "moneda": m,
                "num_ops": 0,
                "total_entra": Decimal("0"),
                "total_sale": Decimal("0"),
                "valor_eur": Decimal("0"),
                "ganancia_fifo_eur": Decimal("0"),
            }
        return agg_anio_mon[clave]

    for tx in txs:
        val_op = tx.valor_eur_operacion or Decimal("0")
        monedas_tocadas: set[str] = set()
        if tx.moneda_entrada and (not mon_filtro or tx.moneda_entrada == mon_filtro):
            c = _cubo_am(tx.anio_fiscal, tx.moneda_entrada)
            c["total_entra"] += tx.cantidad_entrada or Decimal("0")
            c["valor_eur"] += val_op
            monedas_tocadas.add(tx.moneda_entrada)
        if tx.moneda_salida and (not mon_filtro or tx.moneda_salida == mon_filtro):
            c = _cubo_am(tx.anio_fiscal, tx.moneda_salida)
            c["total_sale"] += tx.cantidad_salida or Decimal("0")
            if tx.moneda_salida not in monedas_tocadas:
                c["valor_eur"] += val_op
            monedas_tocadas.add(tx.moneda_salida)
        for m_toc in monedas_tocadas:
            _cubo_am(tx.anio_fiscal, m_toc)["num_ops"] += 1

    for tr in trs:
        if not mon_filtro or tr.moneda == mon_filtro:
            _cubo_am(tr.anio_fiscal, tr.moneda)["ganancia_fifo_eur"] += tr.ganancia_perdida_eur

    resumen_anual_monedas = [
        {
            "anio": item["anio"],
            "moneda": item["moneda"],
            "num_ops": item["num_ops"],
            "total_entra": normalizar_decimal_str(_q8(item["total_entra"])),
            "total_sale": normalizar_decimal_str(_q8(item["total_sale"])),
            "neto_unidades": normalizar_decimal_str(_q8(item["total_entra"] - item["total_sale"])),
            "valor_eur": _q2(item["valor_eur"]),
            "ganancia_fifo_eur": _q2(item["ganancia_fifo_eur"]),
        }
        for item in sorted(
            agg_anio_mon.values(),
            key=lambda x: (-x["anio"], -float(x["valor_eur"]), x["moneda"]),
        )
    ]

    return {
        "kpis": {
            "resultado_neto_eur": _q2(resultado_neto),
            "ganancias_brutas_eur": _q2(ganancias_brutas),
            "perdidas_brutas_eur": _q2(perdidas_brutas),
            "volumen_operado_eur": _q2(volumen_operado),
            "rendimientos_pasivos_eur": _q2(rendimientos_pasivos),
            "comisiones_eur": _q2(comisiones_eur),
            "reembolsos_eur": _q2(reembolsos_eur),
            "total_operaciones": len(txs),
            "total_transmisiones": len(trs),
        },
        "serie_temporal": serie_temporal,
        "distribucion_tipos": distribucion_tipos,
        "top_activos": top_activos,
        "monedas_disponibles": monedas_disp,
        "resumen_fiat": {
            "total_depositado_eur": _q2(total_depositado_eur),
            "total_retirado_eur": _q2(total_retirado_eur),
            "total_compras_fiat_eur": _q2(total_compras_fiat_eur),
            "total_ventas_fiat_eur": _q2(total_ventas_fiat_eur),
            "total_movimientos": len(movimientos_fiat),
            "movimientos": movimientos_fiat,
        },
        "balances_activos": balances_activos,
        "resumen_balances": resumen_balances,
        "resumen_anual_monedas": resumen_anual_monedas,
    }


_MESES_LARGOS = (
    "Enero",
    "Febrero",
    "Marzo",
    "Abril",
    "Mayo",
    "Junio",
    "Julio",
    "Agosto",
    "Septiembre",
    "Octubre",
    "Noviembre",
    "Diciembre",
)


def obtener_balance_mensual(
    db: Session,
    anio: int | None = None,
    divisa: str = "EUR",
) -> dict[str, Any]:
    """Calcula valor real de la cuenta al cierre de cada mes (mark-to-market), entradas y salidas."""
    from bisect import bisect_right

    from app.core.config import ahora_madrid
    from app.services.cotizador_eur import STABLECOINS_USD, _iterar_meses_rango

    div = "USD" if (divisa or "").strip().upper() == "USD" else "EUR"
    simbolo = "$" if div == "USD" else "€"

    txs = list(
        db.scalars(
            select(TransaccionUnificada).order_by(
                TransaccionUnificada.fecha_utc.asc(),
                TransaccionUnificada.id.asc(),
            )
        ).all()
    )

    if not txs:
        return {
            "divisa": div,
            "simbolo": simbolo,
            "tiene_cierres_mensuales": False,
            "kpis": {
                "balance_cierre": Decimal("0.00"),
                "total_entradas": Decimal("0.00"),
                "total_salidas": Decimal("0.00"),
                "incremento_periodo": Decimal("0.00"),
                "total_operaciones": 0,
                "total_meses": 0,
            },
            "datos_grafica": [],
            "resumen_anual": [],
            "detalle_mensual": [],
        }

    # Cargar tabla de precios por (moneda, YYYY-MM) desde cotizaciones_historicas_eur
    precios_cierre: dict[tuple[str, str], Decimal] = {}
    ultimo_precio_mes: dict[tuple[str, str], tuple[str, Decimal]] = {}
    tiene_cierres_1m = False

    for cot in db.scalars(select(CotizacionHistoricaEur)).all():
        if not cot.precio_eur or cot.precio_eur <= 0:
            continue
        mon = cot.moneda.upper()
        ym = cot.minuto_utc[:7]
        if cot.minuto_utc.endswith("-CIERRE"):
            precios_cierre[(mon, ym)] = cot.precio_eur
            if cot.fuente == "BINANCE_1M_CIERRE":
                tiene_cierres_1m = True
        else:
            prev = ultimo_precio_mes.get((mon, ym))
            if prev is None or cot.minuto_utc > prev[0]:
                ultimo_precio_mes[(mon, ym)] = (cot.minuto_utc, cot.precio_eur)

    for (mon, ym), (_, precio) in ultimo_precio_mes.items():
        if (mon, ym) not in precios_cierre:
            precios_cierre[(mon, ym)] = precio

    # Índice ordenado por moneda para fallback al mes anterior/más cercano
    indice_precios: dict[str, tuple[list[str], list[Decimal]]] = {}
    por_mon: dict[str, list[tuple[str, Decimal]]] = defaultdict(list)
    for (mon, ym), p in precios_cierre.items():
        por_mon[mon].append((ym, p))
    for mon, pares in por_mon.items():
        pares.sort(key=lambda x: x[0])
        indice_precios[mon] = ([x[0] for x in pares], [x[1] for x in pares])

    def _precio_mes_eur(moneda: str, ym: str) -> Decimal | None:
        m = moneda.upper()
        if m == "EUR":
            return Decimal("1")
        if (m, ym) in precios_cierre:
            return precios_cierre[(m, ym)]
        if m in STABLECOINS_USD:
            if ("USDT", ym) in precios_cierre:
                return precios_cierre[("USDT", ym)]
            m = "USDT"
        if m in indice_precios:
            yms, vals = indice_precios[m]
            idx = bisect_right(yms, ym) - 1
            if idx >= 0:
                return vals[idx]
            return vals[0]
        if moneda.upper() in STABLECOINS_USD:
            return Decimal("0.92")
        return None

    def _factor_divisa(ym: str) -> Decimal:
        if div == "EUR":
            return Decimal("1")
        p_usd = _precio_mes_eur("USDT", ym) or Decimal("0.92")
        return (Decimal("1") / p_usd) if p_usd > 0 else Decimal("1")

    ym_inicio = txs[0].fecha_madrid[:7]
    ym_hoy = ahora_madrid().strftime("%Y-%m")
    ym_fin = max(txs[-1].fecha_madrid[:7], ym_hoy)
    todos_meses = _iterar_meses_rango(ym_inicio, ym_fin)

    txs_por_mes: dict[str, list[TransaccionUnificada]] = defaultdict(list)
    for tx in txs:
        if tx.tipo_evento != "MOVIMIENTO_INTERNO":
            txs_por_mes[tx.fecha_madrid[:7]].append(tx)

    tipos_solo_entrada = {
        "DEPOSITO_FIAT",
        "DEPOSITO_CRIPTO",
        "INGRESO_EARN",
        "INGRESO_AIRDROP",
        "REEMBOLSO_FEE",
    }
    tipos_solo_salida = {"RETIRO_FIAT", "RETIRO_CRIPTO"}
    tipos_intercambio = {"COMPRA", "VENTA", "PERMUTA", "CONVERSION_POLVO"}

    saldos_api_map = {
        s.moneda.upper(): s.saldo_total_api
        for s in db.scalars(select(InstantaneaSaldo)).all()
    }
    tiene_snapshot_api = bool(saldos_api_map)

    deltas: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    deltas_int: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    primera_ym: dict[str, str] = {}
    ultima_ym: dict[str, str] = {}
    total_neto_mon: dict[str, Decimal] = defaultdict(Decimal)

    for tx in txs:
        ym_tx = tx.fecha_madrid[:7]
        pago_fiat_externo = (
            tx.tipo_evento == "COMPRA"
            and (tx.moneda_salida or "").upper() in {"EUR", "USD", "GBP", "CHF", "PLN", "TRY"}
            and tx.categoria_origen.startswith("Pago Fiat ")
            and "Cash Balance" not in tx.categoria_origen
        )
        pares_delta: list[tuple[str | None, Decimal | None]] = [(tx.moneda_entrada, tx.cantidad_entrada)]
        if not pago_fiat_externo:
            pares_delta.append((tx.moneda_salida, -(tx.cantidad_salida or Decimal("0"))))
        if not (pago_fiat_externo and (tx.moneda_comision or "").upper() in {"EUR", "USD", "GBP", "CHF", "PLN", "TRY"}):
            pares_delta.append((tx.moneda_comision, -(tx.cantidad_comision or Decimal("0"))))

        for m_tx, q_tx in pares_delta:
            if m_tx and q_tx:
                m_up = m_tx.upper()
                deltas[ym_tx][m_up] += q_tx
                if tx.tipo_evento == "MOVIMIENTO_INTERNO":
                    deltas_int[ym_tx][m_up] += q_tx
                total_neto_mon[m_up] += q_tx
                if m_up not in primera_ym:
                    primera_ym[m_up] = ym_tx
                ultima_ym[m_up] = ym_tx

    ultima_tx_global = txs[-1].fecha_madrid[:7]
    todas_monedas = set(total_neto_mon.keys()) | set(saldos_api_map.keys())
    saldos_cierre_mes: dict[str, dict[str, Decimal]] = {ym: {} for ym in todos_meses}
    monedas_descuadre_ancladas = 0

    for mon in todas_monedas:
        s_api = saldos_api_map.get(mon, Decimal("0"))
        s_fwd_fin = total_neto_mon.get(mon, Decimal("0"))
        es_cuadrado = (not tiene_snapshot_api) or abs(s_fwd_fin - s_api) <= Decimal("0.0001")
        if tiene_snapshot_api and not es_cuadrado:
            monedas_descuadre_ancladas += 1

        # Si hay fondos traspasados a Earn/Strategy que aún no volvieron a Spot en meses intermedios,
        # suman dentro del patrimonio total de Binance (salvo saldo residual negativo al cierre final).
        acum_int_fin = sum((deltas_int[ym].get(mon, Decimal("0")) for ym in todos_meses), Decimal("0"))
        earn_residual_fin = max(Decimal("0"), -acum_int_fin)

        fwd: dict[str, Decimal] = {}
        cur_f = Decimal("0")
        cur_int = Decimal("0")
        for ym in todos_meses:
            cur_f += deltas[ym].get(mon, Decimal("0"))
            cur_int += deltas_int[ym].get(mon, Decimal("0"))
            retenido_earn = max(Decimal("0"), -cur_int - earn_residual_fin)
            fwd[ym] = max(Decimal("0"), cur_f + retenido_earn)

        bwd: dict[str, Decimal] = {}
        cur_b = s_api
        for ym in reversed(todos_meses):
            bwd[ym] = cur_b
            cur_b = max(Decimal("0"), cur_b - deltas[ym].get(mon, Decimal("0")))

        p_ym = primera_ym.get(mon, ultima_tx_global)
        u_ym = ultima_ym.get(mon, ultima_tx_global)

        for ym in todos_meses:
            if es_cuadrado:
                saldos_cierre_mes[ym][mon] = fwd[ym]
            elif ym >= ultima_tx_global:
                saldos_cierre_mes[ym][mon] = s_api
            elif s_fwd_fin < s_api:
                saldos_cierre_mes[ym][mon] = bwd[ym] if ym >= p_ym else Decimal("0")
            else:
                saldos_cierre_mes[ym][mon] = s_api if ym >= u_ym else max(Decimal("0"), fwd[ym])

    serie_completa: list[dict[str, Any]] = []
    valor_previo = Decimal("0.00")

    for ym in todos_meses:
        anio_mes = int(ym[:4])
        mes_num = int(ym[5:7])
        fac = _factor_divisa(ym)
        entradas_eur = Decimal("0")
        salidas_eur = Decimal("0")
        trading_eur = Decimal("0")
        ops_mes = txs_por_mes.get(ym, [])

        for tx in ops_mes:
            val_op = tx.valor_eur_operacion
            if val_op is None:
                if tx.moneda_entrada and tx.cantidad_entrada:
                    p_e = _precio_mes_eur(tx.moneda_entrada, ym)
                    if p_e is not None:
                        val_op = tx.cantidad_entrada * p_e
                elif tx.moneda_salida and tx.cantidad_salida:
                    p_s = _precio_mes_eur(tx.moneda_salida, ym)
                    if p_s is not None:
                        val_op = tx.cantidad_salida * p_s
            val_op = val_op or Decimal("0")
            val_fee = tx.valor_eur_comision or Decimal("0")
            pago_fiat_externo = (
                tx.tipo_evento == "COMPRA"
                and (tx.moneda_salida or "").upper() in {"EUR", "USD", "GBP", "CHF", "PLN", "TRY"}
                and tx.categoria_origen.startswith("Pago Fiat ")
                and "Cash Balance" not in tx.categoria_origen
            )

            if tx.tipo_evento in tipos_solo_entrada or pago_fiat_externo:
                entradas_eur += val_op
                salidas_eur += val_fee
            elif tx.tipo_evento in tipos_solo_salida:
                salidas_eur += val_op + val_fee
            elif tx.tipo_evento == "MOVIMIENTO_INTERNO":
                salidas_eur += val_fee
            else:
                # COMPRA/VENTA interna, PERMUTA, CONVERSION_POLVO y AJUSTE_OTRO rotan saldo existente en Binance
                trading_eur += val_op
                salidas_eur += val_fee

        # Valoración mark-to-market al cierre de mes sobre los saldos reales/anclados
        valor_cierre_eur = Decimal("0")
        desglose_activos: list[tuple[str, Decimal, Decimal]] = []
        activos_sin_precio = 0
        for mon, cant in saldos_cierre_mes[ym].items():
            if cant <= Decimal("0.00000001"):
                continue
            p_mes = _precio_mes_eur(mon, ym)
            if p_mes is None:
                activos_sin_precio += 1
                continue
            val_mon_eur = cant * p_mes
            valor_cierre_eur += val_mon_eur
            if val_mon_eur >= Decimal("0.01"):
                desglose_activos.append((mon, cant, _q2(val_mon_eur * fac)))

        desglose_activos.sort(key=lambda x: -float(x[2]))
        composicion_txt = " · ".join(
            f"{mon} ({val} {simbolo})" for mon, _, val in desglose_activos[:3]
        ) or "Sin activos valorados"

        ent_div = _q2(entradas_eur * fac)
        sal_div = _q2(salidas_eur * fac)
        trad_div = _q2(trading_eur * fac)
        bal_div = _q2(valor_cierre_eur * fac)
        var_div = _q2(bal_div - valor_previo)
        valor_previo = bal_div

        serie_completa.append(
            {
                "clave_mes": ym,
                "anio": anio_mes,
                "mes_num": mes_num,
                "mes_nombre": _MESES_LARGOS[mes_num - 1],
                "etiqueta": f"{MESES_CORTOS[mes_num - 1]} {str(anio_mes)[2:]}",
                "num_ops": len(ops_mes),
                "entradas": ent_div,
                "salidas": sal_div,
                "volumen_trading": trad_div,
                "incremento": var_div,
                "balance_acumulado": bal_div,
                "activos_positivos": len(desglose_activos),
                "activos_sin_precio": activos_sin_precio,
                "composicion": composicion_txt,
            }
        )

    serie_filtrada = [m for m in serie_completa if anio is None or m["anio"] == anio]

    # Resumen por año
    anios_agg: dict[int, dict[str, Any]] = {}
    balance_anio_anterior = Decimal("0.00")
    balances_cierre_anio: dict[int, Decimal] = {}
    for m in serie_completa:
        balances_cierre_anio[m["anio"]] = m["balance_acumulado"]

    anios_orden = sorted(balances_cierre_anio.keys())
    prev_anio_bal: dict[int, Decimal] = {}
    for a in anios_orden:
        prev_anio_bal[a] = balance_anio_anterior
        balance_anio_anterior = balances_cierre_anio[a]

    for m in serie_filtrada:
        a = m["anio"]
        if a not in anios_agg:
            anios_agg[a] = {
                "anio": a,
                "num_ops": 0,
                "entradas": Decimal("0"),
                "salidas": Decimal("0"),
                "volumen_trading": Decimal("0"),
                "balance_cierre": Decimal("0"),
                "composicion": "",
            }
        ag = anios_agg[a]
        ag["num_ops"] += m["num_ops"]
        ag["entradas"] += m["entradas"]
        ag["salidas"] += m["salidas"]
        ag["volumen_trading"] += m["volumen_trading"]
        ag["balance_cierre"] = m["balance_acumulado"]
        ag["composicion"] = m["composicion"]

    resumen_anual = [
        {
            "anio": ag["anio"],
            "num_ops": ag["num_ops"],
            "entradas": _q2(ag["entradas"]),
            "salidas": _q2(ag["salidas"]),
            "volumen_trading": _q2(ag["volumen_trading"]),
            "incremento": _q2(ag["balance_cierre"] - prev_anio_bal.get(ag["anio"], Decimal("0.00"))),
            "balance_cierre": _q2(ag["balance_cierre"]),
            "composicion": ag["composicion"],
        }
        for ag in sorted(anios_agg.values(), key=lambda x: x["anio"], reverse=True)
    ]

    # Gráfica: mensual si hay año seleccionado o <= 18 meses; anual si es histórico largo
    datos_grafica = (
        [
            {
                "etiqueta": m["etiqueta"],
                "entradas": m["entradas"],
                "salidas": m["salidas"],
                "volumen_trading": m["volumen_trading"],
                "incremento": m["incremento"],
                "balance": m["balance_acumulado"],
            }
            for m in serie_filtrada
        ]
        if (anio is not None or len(serie_filtrada) <= 18)
        else [
            {
                "etiqueta": str(ag["anio"]),
                "entradas": ag["entradas"],
                "salidas": ag["salidas"],
                "volumen_trading": ag["volumen_trading"],
                "incremento": ag["incremento"],
                "balance": ag["balance_cierre"],
            }
            for ag in sorted(resumen_anual, key=lambda x: x["anio"])
        ]
    )

    max_flujo = max(
        [max(d["entradas"], d["salidas"]) for d in datos_grafica] or [Decimal("1")]
    )
    if max_flujo <= 0:
        max_flujo = Decimal("1")
    max_bal = max(
        [d["balance"] for d in datos_grafica] or [Decimal("1")]
    )
    if max_bal <= 0:
        max_bal = Decimal("1")
    for d in datos_grafica:
        d["alt_entradas_pct"] = round(float(d["entradas"] / max_flujo * Decimal("100")), 1)
        d["alt_salidas_pct"] = round(float(d["salidas"] / max_flujo * Decimal("100")), 1)
        d["alt_balance_pct"] = round(float(max(d["balance"], Decimal("0")) / max_bal * Decimal("100")), 1)

    total_ent = _q2(sum((m["entradas"] for m in serie_filtrada), Decimal("0")))
    total_sal = _q2(sum((m["salidas"] for m in serie_filtrada), Decimal("0")))
    total_trad = _q2(sum((m["volumen_trading"] for m in serie_filtrada), Decimal("0")))
    balance_cierre = serie_filtrada[-1]["balance_acumulado"] if serie_filtrada else Decimal("0.00")
    balance_inicial_periodo = (
        prev_anio_bal.get(anio, Decimal("0.00")) if anio is not None else Decimal("0.00")
    )
    inc_periodo = _q2(balance_cierre - balance_inicial_periodo)

    return {
        "divisa": div,
        "simbolo": simbolo,
        "tiene_cierres_mensuales": tiene_cierres_1m,
        "anclado_a_api": tiene_snapshot_api,
        "monedas_descuadre_ancladas": monedas_descuadre_ancladas,
        "kpis": {
            "balance_cierre": balance_cierre,
            "total_entradas": total_ent,
            "total_salidas": total_sal,
            "total_trading": total_trad,
            "incremento_periodo": inc_periodo,
            "total_operaciones": sum(m["num_ops"] for m in serie_filtrada),
            "total_meses": len(serie_filtrada),
        },
        "datos_grafica": datos_grafica,
        "resumen_anual": resumen_anual,
        "detalle_mensual": list(reversed(serie_filtrada)),
    }
