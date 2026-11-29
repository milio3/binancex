"""Pruebas unitarias y funcionales para la pestaña y API de Entradas y Salidas."""

from datetime import datetime
from decimal import Decimal
import io
import json

from openpyxl import load_workbook

from app.core.config import ahora_madrid
from app.models.transacciones import EventoApiCrudo, TransaccionUnificada
from app.services.flujos_cuenta import (
    _construir_urls_explorador,
    _extraer_direccion_origen_info,
)
from app.services.reconciliador import ejecutar_reconciliacion


def test_extraccion_direccion_origen_y_exploradores() -> None:
    """Verifica el parseo del campo info de Binance y la generación de enlaces on-chain."""
    assert (
        _extraer_direccion_origen_info("0x1fbe2acee135d991592f167ac371f3dd893a508b")
        == "0x1fbe2acee135d991592f167ac371f3dd893a508b"
    )
    assert (
        _extraer_direccion_origen_info("broadcast:bc1qm34lsc65zpw79lxes69zkqmk6ee3ewf0j77s3h")
        == "bc1qm34lsc65zpw79lxes69zkqmk6ee3ewf0j77s3h"
    )
    assert (
        _extraer_direccion_origen_info("0xe2fc31f816a9b94326492132018c3aecc4a93ae1,52883202")
        == "0xe2fc31f816a9b94326492132018c3aecc4a93ae1"
    )
    assert (
        _extraer_direccion_origen_info(
            "+FrJyiAzXILPgldu967yCMR8VSEL6VwqHyJlrILUSEI=,UQDKHZ7e70CzqdvZCC83Z4WVR8POC_ZB0J1Y4zo88G-zCSRH,277726761595"
        )
        == "UQDKHZ7e70CzqdvZCC83Z4WVR8POC_ZB0J1Y4zo88G-zCSRH"
    )
    assert _extraer_direccion_origen_info("risk control") is None
    assert _extraer_direccion_origen_info("") is None

    url_tx, url_orig, url_dest = _construir_urls_explorador(
        red="BSC",
        tx_id="0xabc123",
        dir_origen="0x11111",
        dir_destino="0x22222",
        es_offchain=False,
    )
    assert url_tx == "https://bscscan.com/tx/0xabc123"
    assert url_orig == "https://bscscan.com/address/0x11111"
    assert url_dest == "https://bscscan.com/address/0x22222"

    # Transferencias off-chain no deben generar enlaces rotos a exploradores
    assert _construir_urls_explorador("BNB", "Off-chain transfer 123", "0x1", "0x2", True) == (
        None,
        None,
        None,
    )


def _insertar_evento_api(
    db,
    dominio: str,
    clave: str,
    fecha_utc: datetime,
    payload: dict[str, object],
) -> None:
    db.add(
        EventoApiCrudo(
            dominio=dominio,
            clave_unica_nativa=clave,
            fecha_utc=fecha_utc,
            datos_json=json.dumps(payload),
            conciliado=False,
            creado_en_madrid=ahora_madrid().isoformat(),
        )
    )


def test_flujo_completo_entradas_salidas_api_web_y_exportacion(
    entorno_aislado: dict[str, object],
) -> None:
    """Valida clasificación externa, direcciones, filtros, HTMX y descarga CSV/XLSX."""
    client = entorno_aislado["client"]
    SessionLocal = entorno_aislado["session_factory"]

    with SessionLocal() as db:
        # 1. Entrada Fiat SEPA (1000 EUR)
        _insertar_evento_api(
            db,
            "FIAT_ORDERS_DEP",
            "FIAT_ORDERS_DEP:ord_fiat_dep_1",
            datetime(2025, 1, 10, 10, 0, 0),
            {
                "orderNo": "ord_fiat_dep_1",
                "fiatCurrency": "EUR",
                "indicatedAmount": "1000.00",
                "amount": "1000.00",
                "totalFee": "0",
                "method": "Bank Transfer",
                "status": "Successful",
                "createTime": 1736503200000,
            },
        )
        # 2. Entrada directa Fiat -> Cripto vía SEPA (500 EUR -> 540 USDT, fee 1 EUR) -> SÍ cuenta como entrada
        _insertar_evento_api(
            db,
            "FIAT_PAY_BUY",
            "FIAT_PAY_BUY:ord_pay_sepa",
            datetime(2025, 2, 1, 11, 0, 0),
            {
                "orderNo": "ord_pay_sepa",
                "sourceAmount": "500.0",
                "fiatCurrency": "EUR",
                "obtainAmount": "540.0",
                "cryptoCurrency": "USDT",
                "totalFee": "1.0",
                "status": "Completed",
                "paymentMethod": "Bank Transfer (SEPA)",
                "createTime": 1738407600000,
            },
        )
        # 3. Compra usando Cash Balance interno (50 EUR -> 90 ADA) -> NO es entrada externa
        _insertar_evento_api(
            db,
            "FIAT_PAY_BUY",
            "FIAT_PAY_BUY:ord_cash_bal",
            datetime(2025, 2, 2, 12, 0, 0),
            {
                "orderNo": "ord_cash_bal",
                "sourceAmount": "50.0",
                "fiatCurrency": "EUR",
                "obtainAmount": "90.0",
                "cryptoCurrency": "ADA",
                "totalFee": "0",
                "status": "Completed",
                "paymentMethod": "Cash Balance",
                "createTime": 1738497600000,
            },
        )
        # 4. Depósito Cripto con Tag/Memo (XLM)
        _insertar_evento_api(
            db,
            "DEPOSIT_CRIPTO",
            "DEPOSIT_CRIPTO:dep_xlm_1",
            datetime(2025, 3, 5, 9, 30, 0),
            {
                "id": "dep_xlm_1",
                "amount": "800.5",
                "coin": "XLM",
                "network": "XLM",
                "status": 1,
                "address": "GAHK7EEG2WWHVKDNT4CEQFZGKF2LGDSW2IVM4S5DP42RBW3K6BTODB4A",
                "addressTag": "100531006",
                "txId": "ac44c2abae3c111d45f4923baa68d9941c575cf2f94a4afc058d34e9311aa490",
                "insertTime": 1741167000000,
                "transferType": 0,
            },
        )
        # 5. Retiro Cripto On-Chain (BTC) con dirección origen en campo `info`
        _insertar_evento_api(
            db,
            "WITHDRAW_CRIPTO",
            "WITHDRAW_CRIPTO:wit_btc_1",
            datetime(2025, 4, 10, 15, 0, 0),
            {
                "id": "wit_btc_1",
                "amount": "0.025",
                "transactionFee": "0.00002",
                "coin": "BTC",
                "status": 6,
                "address": "bc1qyv0sz9mjsp3u78awnxftkycve3ltla4s5ckcam",
                "txId": "fd37a4c8400a5a341aab0e99f536ee0b89d3740d3fc0e2b520cdf722ff5b249f",
                "applyTime": "2025-04-10 15:00:00",
                "completeTime": "2025-04-10 15:05:00",
                "network": "BTC",
                "transferType": 0,
                "info": "broadcast:bc1qm34lsc65zpw79lxes69zkqmk6ee3ewf0j77s3h",
            },
        )
        # 6. Retiro Cripto Off-Chain a otra cuenta Binance
        _insertar_evento_api(
            db,
            "WITHDRAW_CRIPTO",
            "WITHDRAW_CRIPTO:wit_offchain_1",
            datetime(2025, 4, 11, 16, 0, 0),
            {
                "id": "wit_offchain_1",
                "amount": "49.25",
                "transactionFee": "0",
                "coin": "CHZ",
                "status": 6,
                "address": "bnb136ns6lfw4zs5hg4n85vdthaad7hq5m4gtkgf23",
                "addressTag": "104690699",
                "txId": "Off-chain transfer 83299402436",
                "applyTime": "2025-04-11 16:00:00",
                "completeTime": "2025-04-11 16:01:00",
                "network": "BNB",
                "transferType": 1,
            },
        )
        # 7. Retiro Fiat SEPA (200 EUR)
        _insertar_evento_api(
            db,
            "FIAT_ORDERS_WIT",
            "FIAT_ORDERS_WIT:ord_fiat_wit_1",
            datetime(2025, 5, 1, 10, 0, 0),
            {
                "orderNo": "ord_fiat_wit_1",
                "fiatCurrency": "EUR",
                "indicatedAmount": "200.00",
                "amount": "199.00",
                "totalFee": "1.00",
                "method": "Bank Transfer",
                "status": "Successful",
                "createTime": 1746093600000,
            },
        )
        # 8. Airdrop y Earn (excluidos por defecto en EXTERNO, visibles según alcance)
        _insertar_evento_api(
            db,
            "DIVIDENDOS",
            "DIVIDENDOS:air_1",
            datetime(2025, 6, 1, 8, 0, 0),
            {"tranId": "air_1", "asset": "ARB", "amount": "10", "enInfo": "Airdrop Portal"},
        )
        _insertar_evento_api(
            db,
            "EARN_FLEX_REWARDS",
            "EARN_FLEX_REWARDS:earn_1",
            datetime(2025, 6, 2, 8, 0, 0),
            {"asset": "USDT", "rewards": "0.5", "type": "BONUS"},
        )
        db.commit()

        ejecutar_reconciliacion(db)
        # Asignar valoración EUR determinista para comprobar KPIs sin red
        for tx in db.query(TransaccionUnificada).all():
            if tx.tipo_evento in {"DEPOSITO_FIAT", "RETIRO_FIAT"}:
                tx.valor_eur_operacion = tx.cantidad_entrada or tx.cantidad_salida
            elif tx.order_id == "ord_pay_sepa":
                tx.valor_eur_operacion = Decimal("500.00")
                tx.valor_eur_comision = Decimal("1.00")
            elif tx.moneda_entrada == "XLM":
                tx.valor_eur_operacion = Decimal("240.00")
            elif tx.moneda_salida == "BTC":
                tx.valor_eur_operacion = Decimal("1800.00")
                tx.valor_eur_comision = Decimal("1.50")
            elif tx.moneda_salida == "CHZ":
                tx.valor_eur_operacion = Decimal("12.00")
            if tx.tipo_evento == "RETIRO_FIAT":
                tx.valor_eur_comision = Decimal("1.00")
        db.commit()

    # 1. Comprobar vista HTML /flujos, modal de notas y cumplimiento de reglas UI
    resp_html = client.get("/flujos")
    assert resp_html.status_code == 200
    assert "Entradas y Salidas de la Cuenta Binance" in resp_html.text
    assert "Nota Manual de la Operación" in resp_html.text
    assert 'href="/flujos"' in resp_html.text
    assert "text-xs" not in resp_html.text
    assert "text-sm" not in resp_html.text
    assert "fetch(" not in resp_html.text

    # 2. Comprobar API JSON por defecto (alcance=EXTERNO): 3 entradas + 3 salidas = 6
    resp_json = client.get("/api/v1/flujos")
    assert resp_json.status_code == 200
    data = resp_json.json()
    assert data["total"] == 6
    assert data["kpis"]["total_entradas"] == 3
    assert data["kpis"]["total_salidas"] == 3
    assert Decimal(data["kpis"]["entradas_eur"]) == Decimal("1740.00")
    assert Decimal(data["kpis"]["salidas_eur"]) == Decimal("2012.00")
    assert Decimal(data["kpis"]["flujo_neto_eur"]) == Decimal("-272.00")
    assert Decimal(data["kpis"]["comisiones_eur"]) == Decimal("3.50")

    # Verificar que Cash Balance, Airdrop y Earn no están en EXTERNO
    ordenes = {it["order_id"] for it in data["items"] if it["order_id"]}
    assert "ord_pay_sepa" in ordenes
    assert "ord_cash_bal" not in ordenes

    # Verificar detalles de retiro BTC (dirección origen desde info + explorador)
    btc_ret = next(it for it in data["items"] if it["moneda"] == "BTC")
    assert btc_ret["sentido"] == "SALIDA"
    assert btc_ret["direccion_origen"] == "bc1qm34lsc65zpw79lxes69zkqmk6ee3ewf0j77s3h"
    assert btc_ret["direccion_destino"] == "bc1qyv0sz9mjsp3u78awnxftkycve3ltla4s5ckcam"
    assert btc_ret["url_explorador_tx"] == (
        "https://mempool.space/tx/fd37a4c8400a5a341aab0e99f536ee0b89d3740d3fc0e2b520cdf722ff5b249f"
    )

    # Verificar off-chain CHZ (sin URL de explorador y canal CRIPTO_OFFCHAIN)
    chz_ret = next(it for it in data["items"] if it["moneda"] == "CHZ")
    assert chz_ret["es_offchain"] is True
    assert chz_ret["canal"] == "CRIPTO_OFFCHAIN"
    assert chz_ret["memo_tag"] == "104690699"
    assert chz_ret["url_explorador_tx"] is None

    # Verificar depósito XLM con memo_tag
    xlm_dep = next(it for it in data["items"] if it["moneda"] == "XLM")
    assert xlm_dep["sentido"] == "ENTRADA"
    assert xlm_dep["memo_tag"] == "100531006"
    assert xlm_dep["url_explorador_destino"] is not None

    # 3. Comprobar filtros por sentido, alcance y texto
    resp_ent = client.get("/api/v1/flujos?sentido=ENTRADA")
    assert resp_ent.status_code == 200
    assert resp_ent.json()["total"] == 3
    assert all(i["sentido"] == "ENTRADA" for i in resp_ent.json()["items"])

    resp_air = client.get("/api/v1/flujos?alcance=CON_AIRDROPS")
    assert resp_air.json()["total"] == 7

    resp_earn = client.get("/api/v1/flujos?alcance=TODOS_INCL_EARN")
    assert resp_earn.json()["total"] == 8

    # 4. Comprobar fragmento HTMX con anio vacío y búsqueda por dirección
    resp_htmx = client.get("/api/v1/flujos/tabla?anio=&q=bc1qyv0sz")
    assert resp_htmx.status_code == 200
    assert "bc1qyv0sz" in resp_htmx.text
    assert "Ver Tx" in resp_htmx.text
    assert "https://mempool.space/tx/" in resp_htmx.text

    # 5. Alternar traspaso propio desde fila de flujos vía HTMX
    resp_toggle = client.post(
        f"/api/v1/flujos/{btc_ret['id']}/alternar-traspaso",
        headers={"HX-Request": "true"},
    )
    assert resp_toggle.status_code == 200
    assert "Pago a Tercero" in resp_toggle.text

    # 5b. Guardar, buscar y eliminar nota manual vía HTMX y JSON
    resp_nota = client.post(
        f"/api/v1/flujos/{btc_ret['id']}/nota",
        data={"nota": "Retiro a Ledger Nano X"},
        headers={"HX-Request": "true"},
    )
    assert resp_nota.status_code == 200
    assert "Con nota" in resp_nota.text
    assert "Retiro a Ledger Nano X" in resp_nota.text

    resp_busq_nota = client.get("/api/v1/flujos?q=Ledger")
    assert resp_busq_nota.status_code == 200
    assert resp_busq_nota.json()["total"] == 1

    resp_borrar_nota = client.post(
        f"/api/v1/flujos/{btc_ret['id']}/nota",
        data={"nota": "   "},
        headers={"HX-Request": "true"},
    )
    assert resp_borrar_nota.status_code == 200
    assert "Con nota" not in resp_borrar_nota.text

    assert (
        client.post(
            "/api/v1/flujos/999999/nota",
            data={"nota": "inexistente"},
        ).status_code
        == 404
    )

    # 6. Exportación CSV y Excel respetando filtro de sentido=SALIDA
    resp_csv = client.get("/api/v1/flujos/exportar/csv?sentido=SALIDA")
    assert resp_csv.status_code == 200
    csv_txt = resp_csv.content.decode("utf-8-sig")
    assert "Dirección Origen (Salida)" in csv_txt
    assert "bc1qm34lsc65zpw79lxes69zkqmk6ee3ewf0j77s3h" in csv_txt
    assert "XLM" not in csv_txt

    resp_xlsx = client.get("/api/v1/flujos/exportar/xlsx?sentido=ENTRADA")
    assert resp_xlsx.status_code == 200
    wb = load_workbook(io.BytesIO(resp_xlsx.content))
    ws = wb["Entradas y Salidas"]
    filas_xlsx = list(ws.iter_rows(values_only=True))
    assert len(filas_xlsx) == 4  # Cabecera + 3 entradas
