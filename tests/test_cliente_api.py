"""Pruebas del cliente HTTP firmado de Binance y paginación fromId=0 usando MockTransport."""

import json

import httpx
from sqlalchemy import select

from app.models.boveda import EstadoSincronizacion
from app.models.fiscal import InstantaneaSaldo
from app.models.transacciones import EventoApiCrudo
from app.services.cliente_binance import ClienteBinance
from app.services.sincronizador_api import ejecutar_sincronizacion_completa


def test_sincronizacion_api_mock_con_paginacion_from_id(db_session, entorno_aislado: dict[str, object]) -> None:
    llamadas: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        ruta = request.url.path
        query = request.url.query.decode("utf-8")
        llamadas.append((ruta, query))

        if ruta == "/api/v3/time":
            return httpx.Response(200, json={"serverTime": 1730000000000})

        if ruta == "/api/v3/account":
            assert "signature=" in query
            assert request.headers.get("X-MBX-APIKEY") == "clave_prueba"
            return httpx.Response(
                200,
                json={"balances": [{"asset": "BTC", "free": "0.5", "locked": "0"}]},
            )

        if ruta == "/sapi/v1/asset/get-funding-asset":
            return httpx.Response(200, json=[])

        if ruta in {
            "/sapi/v1/simple-earn/flexible/position",
            "/sapi/v1/simple-earn/locked/position",
            "/sapi/v1/simple-earn/flexible/history/rewardsRecord",
            "/sapi/v1/simple-earn/locked/history/rewardsRecord",
        }:
            return httpx.Response(200, json={"rows": []})

        if ruta == "/api/v3/exchangeInfo":
            return httpx.Response(
                200,
                json={
                    "symbols": [
                        {"symbol": "BTCEUR", "baseAsset": "BTC", "quoteAsset": "EUR"},
                    ]
                },
            )

        if ruta == "/api/v3/myTrades":
            if "symbol=BTCEUR" in query and "fromId=0" in query:
                return httpx.Response(
                    200,
                    json=[
                        {
                            "symbol": "BTCEUR",
                            "id": 101,
                            "orderId": 9001,
                            "price": "50000.00",
                            "qty": "0.5",
                            "quoteQty": "25000.00",
                            "commission": "0.0005",
                            "commissionAsset": "BNB",
                            "time": 1710000000000,
                            "isBuyer": True,
                        }
                    ],
                )
            return httpx.Response(200, json=[])

        if ruta == "/sapi/v1/capital/deposit/hisrec":
            return httpx.Response(200, json=[])

        if ruta == "/sapi/v1/capital/withdraw/history":
            return httpx.Response(200, json=[])

        if ruta == "/sapi/v1/asset/assetDividend":
            return httpx.Response(200, json={"rows": []})

        if ruta == "/sapi/v1/asset/dribblet":
            return httpx.Response(200, json={"userAssetDribblets": []})

        if ruta == "/sapi/v1/convert/tradeFlow":
            return httpx.Response(200, json={"list": []})

        if ruta == "/sapi/v1/rebate/taxQuery":
            return httpx.Response(200, json={"data": {"data": []}})

        if ruta in {"/sapi/v1/fiat/orders", "/sapi/v1/fiat/payments"}:
            return httpx.Response(200, json={"data": []})

        return httpx.Response(404, json={"code": -1, "msg": "No mockeado"})

    transporte = httpx.MockTransport(handler)
    with ClienteBinance(
        api_key="clave_prueba",
        api_secret="secreto_prueba",
        transport=transporte,
    ) as cliente:
        resultado = ejecutar_sincronizacion_completa(
            db_session,
            cliente,
            fecha_inicio="2026-10-01",
            incluir_fiat=True,
            incluir_earn=True,
            incluir_spot=True,
        )

    assert resultado["total_nuevos"] == 1
    assert resultado["resumen_por_dominio"]["SPOT_TRADES"] == 1

    eventos = db_session.scalars(select(EventoApiCrudo)).all()
    assert len(eventos) == 1
    datos_ev = json.loads(eventos[0].datos_json)
    assert datos_ev["orderId"] == 9001

    saldo_btc = db_session.scalar(select(InstantaneaSaldo).where(InstantaneaSaldo.moneda == "BTC"))
    assert saldo_btc is not None
    assert str(saldo_btc.saldo_total_api) == "0.5"

    estado_btceur = db_session.scalar(
        select(EstadoSincronizacion).where(
            EstadoSincronizacion.dominio == "SPOT_TRADES",
            EstadoSincronizacion.clave_curso == "BTCEUR",
        )
    )
    assert estado_btceur is not None
    assert estado_btceur.ultimo_id == 101
    assert estado_btceur.completado is True
