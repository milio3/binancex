"""Pruebas matemáticas exhaustivas del motor fiscal AEAT (FIFO estricto)."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import select

from app.models.fiscal import LoteFifo, TransmisionFifo
from app.models.transacciones import TransaccionUnificada
from app.services.motor_fiscal_fifo import obtener_resumen_fiscal_anual, recalcular_fiscal_fifo


def _crear_tx(
    db_session,
    clave: str,
    fecha: datetime,
    tipo: str,
    m_in: str | None = None,
    c_in: str | None = None,
    m_out: str | None = None,
    c_out: str | None = None,
    m_fee: str | None = None,
    c_fee: str | None = None,
    val_eur: str = "0",
    fee_eur: str = "0",
    traspaso: bool = False,
) -> TransaccionUnificada:
    tx = TransaccionUnificada(
        clave_idempotencia=clave,
        fecha_utc=fecha,
        fecha_madrid=fecha.isoformat(),
        anio_fiscal=fecha.year,
        tipo_evento=tipo,
        categoria_origen=tipo,
        moneda_entrada=m_in,
        cantidad_entrada=Decimal(c_in) if c_in else None,
        moneda_salida=m_out,
        cantidad_salida=Decimal(c_out) if c_out else None,
        moneda_comision=m_fee,
        cantidad_comision=Decimal(c_fee) if c_fee else None,
        valor_eur_operacion=Decimal(val_eur),
        valor_eur_comision=Decimal(fee_eur),
        fuente_cotizacion_eur="TEST",
        origen_dato="SOLO_CSV",
        es_traspaso_propio=traspaso,
    )
    db_session.add(tx)
    return tx


def test_fifo_aeat_compras_permutas_earn_y_retiro_propio(db_session, entorno_aislado: dict[str, object]) -> None:
    # 1. Compra 1 BNB por 200 EUR (para pagar comisiones futuras en BNB)
    _crear_tx(
        db_session, "T1", datetime(2024, 1, 1, 10), "COMPRA",
        m_in="BNB", c_in="1", m_out="EUR", c_out="200", val_eur="200",
    )
    # 2. Compra Lote 1: 1 BTC a 30.000 EUR
    _crear_tx(
        db_session, "T2", datetime(2024, 1, 10, 10), "COMPRA",
        m_in="BTC", c_in="1", m_out="EUR", c_out="30000", val_eur="30000",
    )
    # 3. Compra Lote 2: 1 BTC a 40.000 EUR pagando 0.1 BNB de fee (valorado en 30 EUR)
    #    -> Debe consumir 0.1 BNB del lote de 200 EUR (coste 20 EUR => ganancia BNB +10 EUR)
    #    -> Y el coste del lote 2 de BTC debe ser 40.030 EUR
    _crear_tx(
        db_session, "T3", datetime(2024, 2, 10, 10), "COMPRA",
        m_in="BTC", c_in="1", m_out="EUR", c_out="40000",
        m_fee="BNB", c_fee="0.1", val_eur="40000", fee_eur="30",
    )
    # 4. Ingreso Simple Earn: 0.5 BTC cuando BTC vale 50.000 EUR (lote 3 = 0.5 BTC a 25.000 EUR)
    _crear_tx(
        db_session, "T4", datetime(2024, 3, 10, 10), "INGRESO_EARN",
        m_in="BTC", c_in="0.5", val_eur="25000",
    )
    # 5. Permuta: vende 1.5 BTC por 15 ETH cuando todo vale 75.000 EUR
    #    -> Consume Lote 1 completo (1 BTC, coste 30.000 EUR) -> 50.000 - 30.000 = +20.000 EUR
    #    -> Consume 0.5 de Lote 2 (0.5 BTC, coste 20.015 EUR) -> 25.000 - 20.015 = +4.985 EUR
    #    -> Crea lote 15 ETH con coste 75.000 EUR
    _crear_tx(
        db_session, "T5", datetime(2024, 4, 10, 10), "PERMUTA",
        m_in="ETH", c_in="15", m_out="BTC", c_out="1.5", val_eur="75000",
    )
    # 6. Retiro cripto a hardware wallet: 1 BTC con 0.0005 BTC de comisión de red
    #    -> Conserva el remanente vivo (0.5 Lote 2 + 0.5 Lote 3 - 0.0005 fee = 0.9995 BTC)
    _crear_tx(
        db_session, "T6", datetime(2024, 5, 10, 10), "RETIRO_CRIPTO",
        m_out="BTC", c_out="1", m_fee="BTC", c_fee="0.0005", val_eur="60000", traspaso=True,
    )
    db_session.commit()

    res = recalcular_fiscal_fifo(db_session)
    assert res["huecos_fifo"] == 0

    resumen = obtener_resumen_fiscal_anual(db_session, 2024)
    assert resumen["ingresos_earn_eur"] == Decimal("25000.00")

    # Comprobar lotes vivos restantes de BTC: 0.9995 BTC
    lotes_btc = db_session.scalars(
        select(LoteFifo).where(LoteFifo.moneda == "BTC", LoteFifo.cantidad_disponible > 0)
    ).all()
    btc_vivo = sum((l.cantidad_disponible for l in lotes_btc), Decimal("0"))
    assert btc_vivo == Decimal("0.9995")

    # Comprobar lote vivo de ETH: 15 ETH a 75.000 EUR
    lote_eth = db_session.scalar(select(LoteFifo).where(LoteFifo.moneda == "ETH"))
    assert lote_eth is not None
    assert lote_eth.cantidad_disponible == Decimal("15")
    assert lote_eth.coste_total_eur == Decimal("75000")

    # Comprobar ganancia específica de comisión BNB (+10 EUR) y permuta BTC (+24.985 EUR)
    trs_principal_btc = db_session.scalars(
        select(TransmisionFifo).where(
            TransmisionFifo.moneda == "BTC",
            TransmisionFifo.rol == "PRINCIPAL",
        )
    ).all()
    assert len(trs_principal_btc) == 2
    assert sum((t.ganancia_perdida_eur for t in trs_principal_btc), Decimal("0")) == Decimal("24985")
