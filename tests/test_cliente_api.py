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


def test_sincronizacion_rebates_identicos_en_misma_ventana_y_progreso(
    db_session,
    entorno_aislado: dict[str, object],
) -> None:
    """Verifica que rebates idénticos en la misma página/ventana no disparen IntegrityError y emitan progreso."""
    rebates_repetidos = [
        {"asset": "BNBDOWN", "type": 1, "amount": "1.949326", "updateTime": 1614182157000},
        {"asset": "BNBDOWN", "type": 1, "amount": "1.949326", "updateTime": 1614182157000},
    ]
    rebates_emitidos = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal rebates_emitidos
        ruta = request.url.path
        if ruta == "/api/v3/time":
            return httpx.Response(200, json={"serverTime": 1730000000000})
        if ruta == "/api/v3/account":
            return httpx.Response(200, json={"balances": [{"asset": "BNB", "free": "1.0", "locked": "0"}]})
        if ruta == "/sapi/v1/asset/get-funding-asset":
            return httpx.Response(200, json=[])
        if ruta in {
            "/sapi/v1/simple-earn/flexible/position",
            "/sapi/v1/simple-earn/locked/position",
        }:
            return httpx.Response(200, json={"rows": []})
        if ruta == "/sapi/v1/rebate/taxQuery":
            if not rebates_emitidos:
                rebates_emitidos = True
                return httpx.Response(
                    200,
                    headers={"X-SAPI-USED-IP-WEIGHT-1M": "42"},
                    json={"data": {"data": rebates_repetidos}},
                )
            return httpx.Response(200, json={"data": {"data": []}})
        if ruta in {"/sapi/v1/capital/deposit/hisrec", "/sapi/v1/capital/withdraw/history"}:
            return httpx.Response(200, json=[])
        if ruta == "/sapi/v1/asset/assetDividend":
            return httpx.Response(200, json={"rows": []})
        if ruta == "/sapi/v1/asset/dribblet":
            return httpx.Response(200, json={"userAssetDribblets": []})
        if ruta == "/sapi/v1/convert/tradeFlow":
            return httpx.Response(200, json={"list": []})
        return httpx.Response(404, json={"code": -1, "msg": "No mockeado"})

    eventos_progreso: list[dict[str, object]] = []
    with ClienteBinance(
        api_key="clave_prueba",
        api_secret="secreto_prueba",
        transport=httpx.MockTransport(handler),
    ) as cliente:
        resultado = ejecutar_sincronizacion_completa(
            db_session,
            cliente,
            fecha_inicio="2026-10-15",
            incluir_spot=False,
            incluir_earn=False,
            incluir_fiat=False,
            progreso_callback=eventos_progreso.append,
        )

    assert resultado["resumen_por_dominio"]["REBATES"] >= 2
    rebates_guardados = db_session.scalars(
        select(EventoApiCrudo).where(EventoApiCrudo.dominio == "REBATES")
    ).all()
    assert len(rebates_guardados) == resultado["resumen_por_dominio"]["REBATES"]
    assert len(eventos_progreso) > 0
    assert eventos_progreso[-1]["porcentaje"] == 100.0
    assert eventos_progreso[-1]["peso_api_1m"] == 42


def test_guardar_evento_api_evita_duplicados_pendientes_en_sesion(
    db_session,
    entorno_aislado: dict[str, object],
) -> None:
    """Incluso con autoflush=False, insertar la misma clave dos veces antes de commit es idempotente."""
    from datetime import datetime
    from app.services.sincronizador_api import _guardar_evento_api

    ts = datetime(2025, 1, 1, 12, 0, 0)
    primero = _guardar_evento_api(db_session, "REBATES", "CLAVE_UNICA_DUP", ts, {"a": 1}, None)
    segundo = _guardar_evento_api(db_session, "REBATES", "CLAVE_UNICA_DUP", ts, {"a": 1}, None)
    db_session.commit()

    assert primero is True
    assert segundo is False


def test_earn_locked_usa_ventanas_max_30_dias_y_recupera_http_429(
    db_session,
    entorno_aislado: dict[str, object],
) -> None:
    """Verifica ventana <= 30 días en Earn Locked, reintento ante HTTP 429 y lectura de peso UID."""
    from urllib.parse import parse_qs

    ventanas_locked: list[int] = []
    intentos_rebates = 0
    avisos_espera: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal intentos_rebates
        ruta = request.url.path
        qs = parse_qs(request.url.query.decode("utf-8"))

        if ruta == "/api/v3/time":
            return httpx.Response(200, json={"serverTime": 1730000000000})
        if ruta == "/api/v3/account":
            return httpx.Response(200, json={"balances": []})
        if ruta == "/sapi/v1/asset/get-funding-asset":
            return httpx.Response(200, json=[])
        if ruta in {
            "/sapi/v1/simple-earn/flexible/position",
            "/sapi/v1/simple-earn/locked/position",
            "/sapi/v1/simple-earn/flexible/history/rewardsRecord",
        }:
            return httpx.Response(200, json={"rows": []})
        if ruta == "/sapi/v1/simple-earn/locked/history/rewardsRecord":
            ini = int(qs["startTime"][0])
            fin = int(qs["endTime"][0])
            ventanas_locked.append(fin - ini)
            return httpx.Response(200, json={"rows": []})
        if ruta == "/sapi/v1/rebate/taxQuery":
            intentos_rebates += 1
            if intentos_rebates == 1:
                return httpx.Response(
                    429,
                    headers={"Retry-After": "12"},
                    json={"code": -1003, "msg": "Too many requests"},
                )
            return httpx.Response(
                200,
                headers={"X-SAPI-USED-UID-WEIGHT-1M": "12000"},
                json={"data": {"data": []}},
            )
        if ruta in {"/sapi/v1/capital/deposit/hisrec", "/sapi/v1/capital/withdraw/history"}:
            return httpx.Response(200, json=[])
        if ruta == "/sapi/v1/asset/assetDividend":
            return httpx.Response(200, json={"rows": []})
        if ruta == "/sapi/v1/asset/dribblet":
            return httpx.Response(200, json={"userAssetDribblets": []})
        if ruta == "/sapi/v1/convert/tradeFlow":
            return httpx.Response(200, json={"list": []})
        return httpx.Response(404, json={"code": -1, "msg": "No mockeado"})

    eventos_prog: list[dict[str, object]] = []
    with ClienteBinance(
        api_key="clave_prueba",
        api_secret="secreto_prueba",
        transport=httpx.MockTransport(handler),
    ) as cliente:
        cliente.on_espera = avisos_espera.append
        resultado = ejecutar_sincronizacion_completa(
            db_session,
            cliente,
            fecha_inicio="2026-10-01",
            incluir_spot=False,
            incluir_earn=True,
            incluir_fiat=False,
            progreso_callback=eventos_prog.append,
        )
        assert cliente.ultimo_peso_uid_1m == 12000

    assert resultado["advertencias"] == []
    assert len(ventanas_locked) >= 1
    assert all(delta <= 30 * 86_400_000 for delta in ventanas_locked)
    assert intentos_rebates >= 2
    assert any("429" in msg for msg in avisos_espera)
    assert any("429" in str(ev["detalle_actual"]) for ev in eventos_prog)


def test_cliente_espera_ciclo_uid_completo_y_respeta_suelo_429(monkeypatch) -> None:
    """Verifica pausa de ~62s al alcanzar 180000 UID y suelo >=15s en HTTP 429 con Retry-After corto."""
    import app.services.cliente_binance as modulo_cli

    pausas: list[float] = []
    monkeypatch.setattr(modulo_cli.time, "sleep", pausas.append)

    respuestas = [
        httpx.Response(429, headers={"Retry-After": "5"}, json={"code": -1003, "msg": "Too many requests"}),
        httpx.Response(200, headers={"X-SAPI-USED-UID-WEIGHT-1M": "180000"}, json={"data": []}),
    ]

    def handler(_request: httpx.Request) -> httpx.Response:
        return respuestas.pop(0)

    with ClienteBinance(
        api_key="clave_prueba",
        api_secret="secreto_prueba",
        transport=httpx.MockTransport(handler),
    ) as cliente:
        cliente._es_mock = False
        datos = cliente.solicitar_firmado("GET", "/sapi/v1/fiat/orders", {"transactionType": "0"})

    assert datos == {"data": []}
    assert len(pausas) == 2
    assert pausas[0] >= 15.0
    assert pausas[1] >= 60.0
