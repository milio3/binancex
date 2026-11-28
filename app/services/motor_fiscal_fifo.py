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
) -> dict[str, Any]:
    """Genera series agregadas y KPIs para el informe visual con gráficas SVG."""
    mon_filtro = moneda.strip().upper() if moneda and moneda.strip() else None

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

    txs = list(db.scalars(q_tx).all())
    trs = list(db.scalars(q_tr).all())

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
    """Calcula entradas, salidas, incremento neto y balance acumulado por año y mes en EUR o USD."""
    div = "USD" if (divisa or "").strip().upper() == "USD" else "EUR"
    simbolo = "$" if div == "USD" else "€"

    # Tipo de cambio mensual EUR por 1 USD basado en cotizaciones históricas de USDT
    tc_mes_suma: dict[str, Decimal] = defaultdict(Decimal)
    tc_mes_cnt: dict[str, int] = defaultdict(int)
    if div == "USD":
        for cot in db.scalars(
            select(CotizacionHistoricaEur).where(CotizacionHistoricaEur.moneda == "USDT")
        ).all():
            if cot.precio_eur and cot.precio_eur > 0:
                ym = cot.minuto_utc[:7]
                tc_mes_suma[ym] += cot.precio_eur
                tc_mes_cnt[ym] += 1

    tc_global_usd = Decimal("0.92")
    if tc_mes_cnt:
        suma_total = sum(tc_mes_suma.values(), Decimal("0"))
        cnt_total = sum(tc_mes_cnt.values())
        if cnt_total > 0 and suma_total > 0:
            tc_global_usd = suma_total / Decimal(cnt_total)

    def _factor_divisa(ym: str) -> Decimal:
        if div == "EUR":
            return Decimal("1")
        if tc_mes_cnt.get(ym, 0) > 0:
            precio_usd_eur = tc_mes_suma[ym] / Decimal(tc_mes_cnt[ym])
            if precio_usd_eur > 0:
                return Decimal("1") / precio_usd_eur
        return Decimal("1") / tc_global_usd

    txs = list(
        db.scalars(
            select(TransaccionUnificada).order_by(
                TransaccionUnificada.fecha_utc.asc(),
                TransaccionUnificada.id.asc(),
            )
        ).all()
    )

    cubos_mes: dict[str, dict[str, Any]] = {}
    tipos_solo_entrada = {
        "DEPOSITO_FIAT",
        "DEPOSITO_CRIPTO",
        "INGRESO_EARN",
        "INGRESO_AIRDROP",
        "REEMBOLSO_FEE",
    }
    tipos_solo_salida = {"RETIRO_FIAT", "RETIRO_CRIPTO"}
    tipos_intercambio = {"COMPRA", "VENTA", "PERMUTA", "CONVERSION_POLVO"}

    for tx in txs:
        if tx.tipo_evento == "MOVIMIENTO_INTERNO":
            continue
        ym = tx.fecha_madrid[:7]
        anio_tx = tx.anio_fiscal
        mes_num = int(ym[5:7]) if len(ym) >= 7 and ym[5:7].isdigit() else tx.fecha_utc.month
        if ym not in cubos_mes:
            cubos_mes[ym] = {
                "clave_mes": ym,
                "anio": anio_tx,
                "mes_num": mes_num,
                "mes_nombre": _MESES_LARGOS[mes_num - 1],
                "num_ops": 0,
                "entradas_eur": Decimal("0"),
                "salidas_eur": Decimal("0"),
            }
        cubo = cubos_mes[ym]
        cubo["num_ops"] += 1
        val_op = tx.valor_eur_operacion or Decimal("0")
        val_fee = tx.valor_eur_comision or Decimal("0")

        if tx.tipo_evento in tipos_solo_entrada:
            cubo["entradas_eur"] += val_op
            cubo["salidas_eur"] += val_fee
        elif tx.tipo_evento in tipos_solo_salida:
            cubo["salidas_eur"] += val_op + val_fee
        elif tx.tipo_evento in tipos_intercambio:
            cubo["entradas_eur"] += val_op
            cubo["salidas_eur"] += val_op + val_fee
        else:
            if tx.moneda_entrada and not tx.moneda_salida:
                cubo["entradas_eur"] += val_op
                cubo["salidas_eur"] += val_fee
            elif tx.moneda_salida and not tx.moneda_entrada:
                cubo["salidas_eur"] += val_op + val_fee
            else:
                cubo["entradas_eur"] += val_op
                cubo["salidas_eur"] += val_op + val_fee

    # Calcular balance acumulado cronológico completo para no perder el saldo previo al filtrar por año
    serie_completa: list[dict[str, Any]] = []
    acumulado_div = Decimal("0")
    for ym in sorted(cubos_mes.keys()):
        c = cubos_mes[ym]
        fac = _factor_divisa(ym)
        ent = _q2(c["entradas_eur"] * fac)
        sal = _q2(c["salidas_eur"] * fac)
        inc = _q2(ent - sal)
        acumulado_div = _q2(acumulado_div + inc)
        serie_completa.append(
            {
                "clave_mes": ym,
                "anio": c["anio"],
                "mes_num": c["mes_num"],
                "mes_nombre": c["mes_nombre"],
                "etiqueta": f"{MESES_CORTOS[c['mes_num'] - 1]} {str(c['anio'])[2:]}",
                "num_ops": c["num_ops"],
                "entradas": ent,
                "salidas": sal,
                "incremento": inc,
                "balance_acumulado": acumulado_div,
            }
        )

    serie_filtrada = [m for m in serie_completa if anio is None or m["anio"] == anio]

    # Resumen por año (sobre la serie completa o filtrada)
    anios_agg: dict[int, dict[str, Any]] = {}
    for m in serie_filtrada:
        a = m["anio"]
        if a not in anios_agg:
            anios_agg[a] = {
                "anio": a,
                "num_ops": 0,
                "entradas": Decimal("0"),
                "salidas": Decimal("0"),
                "incremento": Decimal("0"),
                "balance_cierre": Decimal("0"),
            }
        ag = anios_agg[a]
        ag["num_ops"] += m["num_ops"]
        ag["entradas"] += m["entradas"]
        ag["salidas"] += m["salidas"]
        ag["incremento"] += m["incremento"]
        ag["balance_cierre"] = m["balance_acumulado"]

    resumen_anual = [
        {
            "anio": ag["anio"],
            "num_ops": ag["num_ops"],
            "entradas": _q2(ag["entradas"]),
            "salidas": _q2(ag["salidas"]),
            "incremento": _q2(ag["incremento"]),
            "balance_cierre": _q2(ag["balance_cierre"]),
        }
        for ag in sorted(anios_agg.values(), key=lambda x: x["anio"], reverse=True)
    ]

    # Alturas relativas para la gráfica (anual si histórico, mensual si hay año seleccionado o <= 18 meses)
    datos_grafica = serie_filtrada if (anio is not None or len(serie_filtrada) <= 18) else [
        {
            "etiqueta": str(ag["anio"]),
            "entradas": ag["entradas"],
            "salidas": ag["salidas"],
            "incremento": ag["incremento"],
            "balance_acumulado": ag["balance_cierre"],
        }
        for ag in sorted(anios_agg.values(), key=lambda x: x["anio"])
    ]
    max_graf = max(
        [max(d["entradas"], d["salidas"]) for d in datos_grafica] or [Decimal("1")]
    )
    if max_graf <= 0:
        max_graf = Decimal("1")
    for d in datos_grafica:
        d["alt_entradas_pct"] = round(float(d["entradas"] / max_graf * Decimal("100")), 1)
        d["alt_salidas_pct"] = round(float(d["salidas"] / max_graf * Decimal("100")), 1)

    total_ent = _q2(sum((m["entradas"] for m in serie_filtrada), Decimal("0")))
    total_sal = _q2(sum((m["salidas"] for m in serie_filtrada), Decimal("0")))
    inc_periodo = _q2(total_ent - total_sal)
    balance_cierre = serie_filtrada[-1]["balance_acumulado"] if serie_filtrada else Decimal("0.00")

    return {
        "divisa": div,
        "simbolo": simbolo,
        "kpis": {
            "balance_cierre": balance_cierre,
            "total_entradas": total_ent,
            "total_salidas": total_sal,
            "incremento_periodo": inc_periodo,
            "total_operaciones": sum(m["num_ops"] for m in serie_filtrada),
            "total_meses": len(serie_filtrada),
        },
        "datos_grafica": datos_grafica,
        "resumen_anual": resumen_anual,
        "detalle_mensual": list(reversed(serie_filtrada)),
    }
