"""Pruebas de reconciliación API+CSV sin duplicados y valoración histórica en EUR."""

from datetime import datetime
from decimal import Decimal
import json

import httpx
from sqlalchemy import select

from app.models.fiscal import ResumenCuadreActivo
from app.models.transacciones import EventoApiCrudo, TransaccionUnificada
from app.services.cliente_binance import ClienteBinance
from app.services.cotizador_eur import valorar_transacciones_eur
from app.services.importador_csv import importar_archivo_extracto
from app.services.reconciliador import ejecutar_reconciliacion


def test_reconciliacion_hibrida_sin_duplicados_y_cuadre(db_session, entorno_aislado: dict[str, object]) -> None:
    # 1. Evento API Spot BTCEUR + otro SOLO_API (Simple Earn)
    ev_spot = EventoApiCrudo(
        dominio="SPOT_TRADES",
        clave_unica_nativa="SPOT:BTCEUR:555",
        fecha_utc=datetime(2024, 3, 10, 11, 0, 2),
        datos_json=json.dumps(
            {
                "symbol": "BTCEUR",
                "id": 555,
                "orderId": 7777,
                "price": "62500.00",
                "qty": "0.00800000",
                "quoteQty": "500.00000000",
                "commission": "0.00100000",
                "commissionAsset": "BNB",
                "isBuyer": True,
            }
        ),
        creado_en_madrid="2024-03-10T12:00:00+01:00",
    )
    db_session.add(ev_spot)
    db_session.commit()

    # 2. CSV con ese mismo trade (sin orderId) + un depósito EUR + un airdrop histórico SOLO_CSV
    csv_texto = (
        "User_ID,UTC_Time,Account,Operation,Coin,Change,Remark\n"
        "1,2024-03-10 10:00:00,Spot,Deposit,EUR,500,SEPA\n"
        "1,2024-03-10 11:00:00,Spot,Transaction Spend,EUR,-500,\n"
        "1,2024-03-10 11:00:00,Spot,Transaction Buy,BTC,0.008,\n"
        "1,2024-03-10 11:00:00,Spot,Transaction Fee,BNB,-0.001,\n"
        "1,2024-03-15 08:00:00,Spot,Distribution,ETH,0.05,Airdrop antiguo\n"
    ).encode("utf-8")
    importar_archivo_extracto(db_session, "mayor_2024.csv", csv_texto)

    res = ejecutar_reconciliacion(db_session)
    assert res["total_unificadas"] == 3
    assert res["conciliadas_api_csv"] == 1
    assert res["solo_csv"] == 2
    assert res["solo_api"] == 0

    tx_spot = db_session.scalar(
        select(TransaccionUnificada).where(TransaccionUnificada.tipo_evento == "COMPRA")
    )
    assert tx_spot is not None
    assert tx_spot.origen_dato == "CONCILIADO_API_CSV"
    assert tx_spot.order_id == "7777"

    cuadre_btc = db_session.scalar(
        select(ResumenCuadreActivo).where(ResumenCuadreActivo.moneda == "BTC")
    )
    assert cuadre_btc is not None
    assert cuadre_btc.saldo_libro_maestro == Decimal("0.008")
    assert cuadre_btc.saldo_csv_neto == Decimal("0.008")


def test_cotizador_triangulado_eur_con_mock(db_session, entorno_aislado: dict[str, object]) -> None:
    tx = TransaccionUnificada(
        clave_idempotencia="TEST:AIRDROP:1",
        fecha_utc=datetime(2024, 5, 1, 12, 0, 0),
        fecha_madrid="2024-05-01T14:00:00+02:00",
        anio_fiscal=2024,
        tipo_evento="INGRESO_AIRDROP",
        categoria_origen="Airdrop",
        moneda_entrada="SOL",
        cantidad_entrada=Decimal("2"),
        origen_dato="SOLO_CSV",
        es_traspaso_propio=False,
    )
    db_session.add(tx)
    db_session.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        simbolo = request.url.params.get("symbol")
        if simbolo == "SOLEUR":
            return httpx.Response(400, json={"code": -1121, "msg": "Invalid symbol"})
        if simbolo == "SOLUSDT":
            return httpx.Response(200, json=[[0, "150.0", "151", "149", "150.0"]])
        if simbolo == "EURUSDT":
            return httpx.Response(200, json=[[0, "1.10", "1.10", "1.10", "1.10"]])
        return httpx.Response(404, json={})

    with ClienteBinance(transport=httpx.MockTransport(handler)) as cli:
        res_val = valorar_transacciones_eur(db_session, cliente_binance=cli, permitir_red=True)

    assert res_val["valoradas_eur"] == 1
    db_session.refresh(tx)
    # 2 SOL * 150 USDT / 1.10 EURUSDT = 272.72727273 EUR
    assert tx.valor_eur_operacion == Decimal("272.72727273")
    assert "TRIANGULADO_SOLUSDT" in (tx.fuente_cotizacion_eur or "")
