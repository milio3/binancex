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


def test_cotizador_precarga_1h_en_bloque_y_1m_en_compras(
    db_session,
    entorno_aislado: dict[str, object],
) -> None:
    """Ingresos pasivos usan precarga 1h en bloque, trades usan 1m y no se consultan pares inexistentes."""
    from datetime import UTC

    fechas_earn = [
        datetime(2024, 6, 1, 0, 15, 0),
        datetime(2024, 6, 2, 1, 20, 0),
        datetime(2024, 6, 3, 2, 30, 0),
    ]
    txs: list[TransaccionUnificada] = []
    for idx, f in enumerate(fechas_earn):
        txs.append(
            TransaccionUnificada(
                clave_idempotencia=f"TEST:EARN:ADA:{idx}",
                fecha_utc=f,
                fecha_madrid=f.isoformat(),
                anio_fiscal=2024,
                tipo_evento="INGRESO_EARN",
                categoria_origen="Simple Earn",
                moneda_entrada="ADA",
                cantidad_entrada=Decimal("10"),
                origen_dato="SOLO_API",
                es_traspaso_propio=False,
            )
        )
        txs.append(
            TransaccionUnificada(
                clave_idempotencia=f"TEST:EARN:ROSE:{idx}",
                fecha_utc=f,
                fecha_madrid=f.isoformat(),
                anio_fiscal=2024,
                tipo_evento="INGRESO_EARN",
                categoria_origen="Simple Earn",
                moneda_entrada="ROSE",
                cantidad_entrada=Decimal("100"),
                origen_dato="SOLO_API",
                es_traspaso_propio=False,
            )
        )
    for idx, f in enumerate(fechas_earn[:2]):
        txs.append(
            TransaccionUnificada(
                clave_idempotencia=f"TEST:REBATE:USDT:{idx}",
                fecha_utc=f.replace(minute=45),
                fecha_madrid=f.isoformat(),
                anio_fiscal=2024,
                tipo_evento="REEMBOLSO_FEE",
                categoria_origen="Rebate",
                moneda_entrada="USDT",
                cantidad_entrada=Decimal("1.1"),
                origen_dato="SOLO_API",
                es_traspaso_propio=False,
            )
        )

    tx_permuta = TransaccionUnificada(
        clave_idempotencia="TEST:PERMUTA:BTC:1",
        fecha_utc=datetime(2024, 6, 5, 15, 23, 10),
        fecha_madrid="2024-06-05T17:23:10+02:00",
        anio_fiscal=2024,
        tipo_evento="PERMUTA",
        categoria_origen="Spot BTCUSDT",
        moneda_entrada="BTC",
        cantidad_entrada=Decimal("0.01"),
        moneda_salida="USDT",
        cantidad_salida=Decimal("660"),
        origen_dato="SOLO_API",
        es_traspaso_propio=False,
    )
    txs.append(tx_permuta)
    db_session.add_all(txs)
    db_session.commit()

    horas_velas_ms = [int(f.replace(minute=0, second=0, tzinfo=UTC).timestamp() * 1000) for f in fechas_earn]
    peticiones_klines: list[tuple[str, str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v3/exchangeInfo":
            return httpx.Response(
                200,
                json={
                    "symbols": [
                        {"symbol": "ADAEUR"},
                        {"symbol": "ROSEUSDT"},
                        {"symbol": "EURUSDT"},
                        {"symbol": "BTCEUR"},
                    ]
                },
            )
        if request.url.path == "/api/v3/klines":
            simbolo = request.url.params.get("symbol", "")
            intervalo = request.url.params.get("interval", "")
            limit = request.url.params.get("limit")
            peticiones_klines.append((simbolo, intervalo, limit))

            if intervalo == "1h" and simbolo == "ADAEUR":
                return httpx.Response(200, json=[[h, "0.50", "0.51", "0.49", "0.50"] for h in horas_velas_ms])
            if intervalo == "1h" and simbolo == "ROSEUSDT":
                return httpx.Response(200, json=[[h, "0.11", "0.12", "0.10", "0.11"] for h in horas_velas_ms])
            if intervalo == "1h" and simbolo == "EURUSDT":
                return httpx.Response(200, json=[[h, "1.10", "1.10", "1.10", "1.10"] for h in horas_velas_ms])
            if intervalo == "1m" and simbolo == "BTCEUR":
                return httpx.Response(200, json=[[0, "60000.0", "60000.0", "60000.0", "60000.0"]])
            return httpx.Response(200, json=[])
        return httpx.Response(404, json={})

    progreso: list[tuple[int, int, str]] = []
    with ClienteBinance(transport=httpx.MockTransport(handler)) as cli:
        res1 = valorar_transacciones_eur(
            db_session,
            cliente_binance=cli,
            permitir_red=True,
            progreso_callback=lambda a, t, d: progreso.append((a, t, d)),
        )

    assert res1["valoradas_eur"] == 9
    assert res1["sin_cotizacion"] == 0

    simbolos_pedidos = {s for s, _i, _l in peticiones_klines}
    assert "USDTEUR" not in simbolos_pedidos
    assert "ROSEEUR" not in simbolos_pedidos
    assert peticiones_klines.count(("ADAEUR", "1h", "1000")) == 1
    assert peticiones_klines.count(("ROSEUSDT", "1h", "1000")) == 1
    assert peticiones_klines.count(("EURUSDT", "1h", "1000")) == 1
    assert ("BTCEUR", "1m", "3") in peticiones_klines
    assert len(progreso) > 0

    db_session.refresh(txs[0])  # ADA Earn
    db_session.refresh(txs[1])  # ROSE Earn: 100 * 0.11 / 1.10 = 10 EUR
    db_session.refresh(txs[6])  # USDT Rebate: 1.1 / 1.10 = 1 EUR
    db_session.refresh(tx_permuta)
    assert txs[0].valor_eur_operacion == Decimal("5.00000000")
    assert txs[0].fuente_cotizacion_eur == "BINANCE_ADAEUR_1H"
    assert txs[1].valor_eur_operacion == Decimal("10.00000000")
    assert txs[1].fuente_cotizacion_eur == "TRIANGULADO_ROSEUSDT_BINANCE_EURUSDT_INV_1H"
    assert txs[6].valor_eur_operacion == Decimal("1.00000000")
    assert txs[6].fuente_cotizacion_eur == "BINANCE_EURUSDT_INV_1H"
    assert tx_permuta.valor_eur_operacion == Decimal("600.00000000")
    assert tx_permuta.fuente_cotizacion_eur == "BINANCE_BTCEUR"

    # Segunda ejecución debe resolverse íntegramente desde la caché SQLite sin peticiones klines
    peticiones_klines.clear()
    with ClienteBinance(transport=httpx.MockTransport(handler)) as cli2:
        res2 = valorar_transacciones_eur(db_session, cliente_binance=cli2, permitir_red=True)
    assert res2["valoradas_eur"] == 9
    assert peticiones_klines == []


def test_cotizador_cachea_simbolo_invalido_1121_y_bce_diario(
    db_session,
    entorno_aislado: dict[str, object],
) -> None:
    """Tras recibir -1121 no reintenta intervalos ni repite el par; BCE se consulta una vez por día."""
    txs = [
        TransaccionUnificada(
            clave_idempotencia="TEST:BCE:1",
            fecha_utc=datetime(2019, 5, 10, 10, 0, 0),
            fecha_madrid="2019-05-10T12:00:00+02:00",
            anio_fiscal=2019,
            tipo_evento="INGRESO_AIRDROP",
            categoria_origen="Airdrop",
            moneda_entrada="USDT",
            cantidad_entrada=Decimal("10"),
            origen_dato="SOLO_CSV",
            es_traspaso_propio=False,
        ),
        TransaccionUnificada(
            clave_idempotencia="TEST:BCE:2",
            fecha_utc=datetime(2019, 5, 10, 14, 0, 0),
            fecha_madrid="2019-05-10T16:00:00+02:00",
            anio_fiscal=2019,
            tipo_evento="INGRESO_AIRDROP",
            categoria_origen="Airdrop",
            moneda_entrada="USDT",
            cantidad_entrada=Decimal("20"),
            origen_dato="SOLO_CSV",
            es_traspaso_propio=False,
        ),
        TransaccionUnificada(
            clave_idempotencia="TEST:INV:1",
            fecha_utc=datetime(2024, 1, 10, 10, 0, 0),
            fecha_madrid="2024-01-10T11:00:00+01:00",
            anio_fiscal=2024,
            tipo_evento="COMPRA",
            categoria_origen="Compra",
            moneda_entrada="NOCOIN",
            cantidad_entrada=Decimal("5"),
            origen_dato="SOLO_CSV",
            es_traspaso_propio=False,
        ),
        TransaccionUnificada(
            clave_idempotencia="TEST:INV:2",
            fecha_utc=datetime(2024, 1, 11, 10, 0, 0),
            fecha_madrid="2024-01-11T11:00:00+01:00",
            anio_fiscal=2024,
            tipo_evento="COMPRA",
            categoria_origen="Compra",
            moneda_entrada="NOCOIN",
            cantidad_entrada=Decimal("5"),
            origen_dato="SOLO_CSV",
            es_traspaso_propio=False,
        ),
    ]
    db_session.add_all(txs)
    db_session.commit()

    llamadas_binance: list[tuple[str, str]] = []
    llamadas_bce: list[str] = []

    def handler_binance(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v3/exchangeInfo":
            return httpx.Response(404, json={})
        if request.url.path == "/api/v3/klines":
            sim = request.url.params.get("symbol", "")
            interv = request.url.params.get("interval", "")
            llamadas_binance.append((sim, interv))
            if sim.startswith("NOCOIN"):
                return httpx.Response(400, json={"code": -1121, "msg": "Invalid symbol."})
            return httpx.Response(200, json=[])
        return httpx.Response(404, json={})

    def handler_bce(request: httpx.Request) -> httpx.Response:
        llamadas_bce.append(request.url.path)
        return httpx.Response(200, json={"rates": {"EUR": 0.89}})

    with ClienteBinance(transport=httpx.MockTransport(handler_binance)) as cli:
        res = valorar_transacciones_eur(
            db_session,
            cliente_binance=cli,
            permitir_red=True,
            bce_transport=httpx.MockTransport(handler_bce),
        )

    assert res["valoradas_eur"] == 2
    assert res["sin_cotizacion"] == 2
    assert len(llamadas_bce) == 1
    assert all(sim != "USDTEUR" for sim, _ in llamadas_binance)
    # Cada par inválido NOCOIN{EUR,USDT,BTC} solo se intenta 1 vez (sin reintentar 1h/1d ni repetir en 2a tx)
    assert llamadas_binance.count(("NOCOINEUR", "1m")) == 1
    assert sum(1 for sim, _ in llamadas_binance if sim == "NOCOINEUR") == 1
    assert sum(1 for sim, _ in llamadas_binance if sim == "NOCOINUSDT") == 1
    assert sum(1 for sim, _ in llamadas_binance if sim == "NOCOINBTC") == 1

    db_session.refresh(txs[0])
    db_session.refresh(txs[1])
    assert txs[0].valor_eur_operacion == Decimal("8.90000000")
    assert txs[1].valor_eur_operacion == Decimal("17.80000000")
    assert txs[0].fuente_cotizacion_eur == "BCE_USD_EUR"


def test_reconciliacion_convert_multileg_leveraged_y_retiro_applytime(
    db_session,
    entorno_aislado: dict[str, object],
) -> None:
    """Verifica agrupación Convert 1s/multimoneda, Leveraged Redemption, Dust sin BNB y applyTime en retiros."""
    from app.models.fiscal import InstantaneaSaldo

    ev_wit = EventoApiCrudo(
        dominio="WITHDRAW_CRIPTO",
        clave_unica_nativa="WIT:123",
        fecha_utc=datetime(2021, 3, 12, 0, 0, 0),
        datos_json=json.dumps(
            {
                "id": "123",
                "coin": "BNB",
                "amount": "0.1",
                "transactionFee": "0.0008",
                "status": 6,
                "applyTime": "2021-03-16 10:00:00",
            }
        ),
        creado_en_madrid="2021-03-16T11:00:00+01:00",
    )
    db_session.add(ev_wit)
    db_session.add(
        InstantaneaSaldo(
            moneda="BNB",
            saldo_spot=Decimal("0"),
            saldo_funding=Decimal("0"),
            saldo_earn=Decimal("0"),
            saldo_total_api=Decimal("0"),
            capturado_en_madrid="2026-11-28T23:00:00+01:00",
        )
    )
    db_session.commit()

    csv_es = (
        "ID de usuario,Tiempo,Cuenta,Operación,Moneda,Cambio,Observación\n"
        "1,2021-03-10 10:00:00,Spot,Deposit,BNB,0.1008,\n"
        "1,2021-03-16 11:00:00,Spot,Withdraw,BNB,-0.1008,Withdraw fee is included\n"
        "1,2021-04-01 12:00:00,Spot,Leveraged Token Redemption,ADADOWN,-10,\n"
        "1,2021-04-01 12:00:00,Spot,Leveraged Token Redemption,USDT,2.5,\n"
        "1,2025-07-16 20:56:30,Spot,Binance Convert,SPK,-10,\n"
        "1,2025-07-16 20:56:30,Spot,Binance Convert,HOME,-20,\n"
        "1,2025-07-16 20:56:30,Spot,Binance Convert,BNB,0.002,\n"
        "1,2025-07-16 20:56:30,Spot,Binance Convert,BNB,-0.002,\n"
        "1,2025-07-16 21:00:00,Spot,Small Assets Exchange BNB,SC,-5,\n"
    ).encode("utf-8")

    importar_archivo_extracto(db_session, "extracto(UTC+1).csv", csv_es)
    res = ejecutar_reconciliacion(db_session)
    assert res["conciliadas_api_csv"] == 1

    txs = db_session.scalars(select(TransaccionUnificada)).all()
    tipos = [t.tipo_evento for t in txs]
    assert "CONVERSION_POLVO" in tipos
    assert any(t.tipo_evento == "PERMUTA" and t.moneda_salida == "ADADOWN" for t in txs)
    assert any(t.tipo_evento == "PERMUTA" and t.moneda_salida == "SPK" for t in txs)
    assert any(t.tipo_evento == "PERMUTA" and t.moneda_salida == "HOME" for t in txs)

    cuadre_bnb = db_session.scalar(
        select(ResumenCuadreActivo).where(ResumenCuadreActivo.moneda == "BNB")
    )
    assert cuadre_bnb is not None
    assert cuadre_bnb.estado == "CUADRADO"
