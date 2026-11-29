"""Pruebas funcionales de endpoints REST v1, vistas Web Jinja2 y fragmentos HTMX."""

import io
import zipfile

from openpyxl import load_workbook
import pytest


def test_flujo_completo_web_ingesta_recalculo_y_descarga(entorno_aislado: dict[str, object]) -> None:
    client = entorno_aislado["client"]

    # 1. Subir extracto CSV por multipart como HTMX
    csv_bytes = (
        "User_ID,UTC_Time,Account,Operation,Coin,Change,Remark\n"
        "1,2025-03-01 09:00:00,Spot,Deposit,EUR,2000,SEPA\n"
        "1,2025-03-01 09:10:00,Spot,Transaction Spend,EUR,-1000,\n"
        "1,2025-03-01 09:10:00,Spot,Transaction Buy,BTC,0.02,\n"
        "1,2025-04-01 12:00:00,Spot,Withdraw,BTC,-0.01,A Ledger\n"
    ).encode("utf-8")

    resp_csv = client.post(
        "/api/v1/ingesta/csv",
        files={"archivos": ("binance_2025.csv", csv_bytes, "text/csv")},
        headers={"HX-Request": "true"},
    )
    assert resp_csv.status_code == 200
    assert "Extractos archivados en la bóveda SHA-256" in resp_csv.text

    # 2. Ejecutar recálculo completo (en modo sin_red para test aislado)
    resp_calc = client.post(
        "/api/v1/proceso/recalcular",
        data={"sin_red": "true"},
        headers={"HX-Request": "true"},
    )
    assert resp_calc.status_code == 200
    assert "Transacciones unificadas: 3" in resp_calc.text

    # 3. Consultar vistas Web principales (incluyendo Informe Visual /graficas)
    for ruta in ("/", "/ingesta", "/transacciones", "/graficas", "/informes", "/auditoria"):
        r = client.get(ruta)
        assert r.status_code == 200, f"Fallo en {ruta}"
        assert "BinanceX" in r.text

    # 3b. Verificar filtros con anio vacío "" (evitar 422) en transacciones, gráficas y dashboard
    assert client.get("/?anio=").status_code == 200
    assert client.get("/informes?anio=").status_code == 200
    resp_tabla_vacio = client.get("/api/v1/transacciones/tabla?anio=&tamano=10")
    assert resp_tabla_vacio.status_code == 200
    assert "transacciones encontradas" in resp_tabla_vacio.text
    assert "Pág." in resp_tabla_vacio.text

    resp_graficas = client.get("/api/v1/informes/graficas?anio=&moneda=BTC")
    assert resp_graficas.status_code == 200
    assert "Resultado Neto FIFO" in resp_graficas.text
    assert "<svg" in resp_graficas.text

    # 3c. Verificar paginación de bóveda y auditoría
    assert client.get("/api/v1/ingesta/boveda?pagina=1&tamano=7").status_code == 200
    assert client.get("/api/v1/auditoria/cuadres-tabla?pagina=1&estado=CUADRADO").status_code == 200
    assert client.get("/api/v1/auditoria/lotes-tabla?pagina=1").status_code == 200

    # 4. Consultar API JSON y fragmento HTMX de transacciones
    resp_json = client.get("/api/v1/transacciones?anio=2025")
    assert resp_json.status_code == 200
    datos = resp_json.json()
    assert datos["total"] == 3

    resp_tabla = client.get("/api/v1/transacciones/tabla?moneda=BTC")
    assert resp_tabla.status_code == 200
    assert "RETIRO_CRIPTO" in resp_tabla.text

    # 5. Alternar traspaso propio en el retiro de BTC vía HTMX
    retiro = next(i for i in datos["items"] if i["tipo_evento"] == "RETIRO_CRIPTO")
    assert retiro["es_traspaso_propio"] is True
    resp_toggle = client.post(
        f"/api/v1/transacciones/{retiro['id']}/alternar-traspaso",
        headers={"HX-Request": "true"},
    )
    assert resp_toggle.status_code == 200
    assert "Pago a Tercero (Gravable)" in resp_toggle.text

    # 6. Descargar informes XLSX, CSV-ZIP y HTML
    r_xlsx = client.get("/api/v1/informes/descargar/xlsx?anio=2025")
    assert r_xlsx.status_code == 200
    wb = load_workbook(io.BytesIO(r_xlsx.content))
    assert len(wb.sheetnames) == 10

    r_zip = client.get("/api/v1/informes/descargar/csv-zip?anio=2025")
    assert r_zip.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r_zip.content), "r") as zf:
        assert len(zf.namelist()) == 10

    r_html = client.get("/api/v1/informes/descargar/html?anio=2025")
    assert r_html.status_code == 200
    assert "Informe Fiscal y Documental BinanceX" in r_html.text

    # 7. Verificar auditoría de bóveda y cuadre
    r_bov = client.get("/api/v1/auditoria/boveda")
    assert r_bov.status_code == 200
    assert r_bov.json()["sqlite"]["ok"] is True
    assert r_bov.json()["boveda"]["ok"] is True


def test_web_prioriza_api_y_muestra_progreso_detallado(
    entorno_aislado: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.api.v1 import ingesta as modulo_ingesta

    client = entorno_aislado["client"]

    # 1. En /ingesta los 3 pasos aparecen en orden API -> CSV -> Recálculo con progreso integrado
    resp_ingesta = client.get("/ingesta")
    assert resp_ingesta.status_code == 200
    pos_api = resp_ingesta.text.index("1. Extracción Automática vía API Read-Only")
    pos_csv = resp_ingesta.text.index("2. Complementar CSV de Transacciones")
    pos_rec = resp_ingesta.text.index("3. Recalcular Libro Maestro y FIFO")
    assert pos_api < pos_csv < pos_rec
    assert "Progreso y Cursores por Endpoint de Binance" in resp_ingesta.text
    assert 'id="estado-recalculo-panel"' in resp_ingesta.text

    # 2. Fragmento HTMX de estado en curso incluye polling cada 2s y barra de progreso
    with modulo_ingesta._lock_sync:
        snapshot_previo = dict(modulo_ingesta._estado_sync)
        modulo_ingesta._estado_sync["en_curso"] = True
        modulo_ingesta._estado_sync["ultimo_mensaje"] = "Extrayendo fase 7/14: Reembolsos de Comisiones (Rebates)"
        modulo_ingesta._estado_sync["progreso"] = {
            "porcentaje": 42.5,
            "fase_actual_indice": 7,
            "total_fases": 14,
            "fase_actual_clave": "REBATES",
            "fase_actual_nombre": "Reembolsos de Comisiones (Rebates)",
            "detalle_actual": "Ventana 12/79 (01/06/2021 -> 01/07/2021) · Pág. 1",
            "transcurrido_seg": 25,
            "restante_estimado_seg": 34,
            "peticiones_api": 88,
            "peso_api_1m": 120,
            "eventos_nuevos_sesion": 310,
            "fases": [
                {
                    "clave": "REBATES",
                    "nombre": "Reembolsos de Comisiones (Rebates)",
                    "estado": "en_curso",
                    "detalle": "Ventana 12/79 (01/06/2021 -> 01/07/2021) · Pág. 1",
                    "eventos_nuevos": 310,
                    "porcentaje_fase": 15.2,
                }
            ],
        }
    try:
        resp_estado = client.get("/api/v1/ingesta/estado", headers={"HX-Request": "true"})
        assert resp_estado.status_code == 200
        assert 'hx-trigger="every 2s"' in resp_estado.text
        assert "42.5 %" in resp_estado.text
        assert "Fase 7 / 14" in resp_estado.text
        assert "Ventana 12/79" in resp_estado.text
        assert "34 s" in resp_estado.text
        assert "120/1200" in resp_estado.text
    finally:
        with modulo_ingesta._lock_sync:
            modulo_ingesta._estado_sync.clear()
            modulo_ingesta._estado_sync.update(snapshot_previo)

    # 3. Checkboxes desmarcados en formulario_web=1 se interpretan como False
    llamadas_bg: list[tuple[str | None, bool, bool, bool]] = []

    def fake_tarea(fecha_inicio, incluir_spot, incluir_earn, incluir_fiat):
        llamadas_bg.append((fecha_inicio, incluir_spot, incluir_earn, incluir_fiat))
        with modulo_ingesta._lock_sync:
            modulo_ingesta._estado_sync["en_curso"] = False

    monkeypatch.setattr(modulo_ingesta, "_tarea_sincronizar_en_segundo_plano", fake_tarea)
    try:
        resp_post = client.post(
            "/api/v1/ingesta/sincronizar",
            data={"fecha_inicio": "2020-01-01", "formulario_web": "1", "incluir_earn": "true"},
            headers={"HX-Request": "true"},
        )
        assert resp_post.status_code == 200
        assert llamadas_bg == [("2020-01-01", False, True, False)]
    finally:
        with modulo_ingesta._lock_sync:
            modulo_ingesta._estado_sync.clear()
            modulo_ingesta._estado_sync.update(snapshot_previo)

    # 4. Progreso de consolidación/recálculo en segundo plano y fragmento HTMX /api/v1/proceso/estado
    with modulo_ingesta._lock_recalculo:
        snap_rec_previo = dict(modulo_ingesta._estado_recalculo)
        modulo_ingesta._estado_recalculo["en_curso"] = True
        modulo_ingesta._estado_recalculo["porcentaje"] = 58.0
        modulo_ingesta._estado_recalculo["fase_actual_indice"] = 2
        modulo_ingesta._estado_recalculo["fase_actual_nombre"] = "Valoración Histórica EUR"
        modulo_ingesta._estado_recalculo["detalle_actual"] = "Valorando EUR 600/1000"
    try:
        resp_rec_estado = client.get("/api/v1/proceso/estado", headers={"HX-Request": "true"})
        assert resp_rec_estado.status_code == 200
        assert 'hx-trigger="every 2s"' in resp_rec_estado.text
        assert "58.0 %" in resp_rec_estado.text
        assert "Fase 2/3" in resp_rec_estado.text
    finally:
        with modulo_ingesta._lock_recalculo:
            modulo_ingesta._estado_recalculo.clear()
            modulo_ingesta._estado_recalculo.update(snap_rec_previo)


def test_maquetacion_ui_boveda_graficas_e_informes(entorno_aislado: dict[str, object]) -> None:
    """Verifica que la bóveda no use tabla con scroll horizontal, gráficas no tengan h-64 rígido e informes use 2 columnas."""
    client = entorno_aislado["client"]

    csv_bytes = (
        "User_ID,UTC_Time,Account,Operation,Coin,Change,Remark\n"
        "1,2025-03-01 09:00:00,Spot,Deposit,EUR,1000,SEPA\n"
        "1,2025-03-01 09:10:00,Spot,Transaction Spend,EUR,-500,\n"
        "1,2025-03-01 09:10:00,Spot,Transaction Buy,BTC,0.01,\n"
    ).encode("utf-8")
    assert (
        client.post(
            "/api/v1/ingesta/csv",
            files={"archivos": ("archivo_largo_de_extracto_binance_2025_completo.csv", csv_bytes, "text/csv")},
        ).status_code
        == 200
    )
    assert client.post("/api/v1/proceso/recalcular", data={"sin_red": "true"}).status_code == 200

    resp_boveda = client.get("/api/v1/ingesta/boveda?pagina=1")
    assert resp_boveda.status_code == 200
    assert "overflow-x-auto" not in resp_boveda.text
    assert "<table" not in resp_boveda.text
    assert "truncate min-w-0" in resp_boveda.text

    resp_informes = client.get("/informes")
    assert resp_informes.status_code == 200
    assert "Informes AEAT" in resp_informes.text
    assert "Informes Summ" not in resp_informes.text
    assert "lg:grid-cols-2" not in resp_informes.text
    assert "xl:grid-cols-5" not in resp_informes.text
    assert "/api/v1/informes/descargar/individual/01/html" in resp_informes.text
    assert "/api/v1/informes/descargar/individual/01/csv" in resp_informes.text

    # Descarga individual en HTML y CSV (y 404 para ID inválido)
    r_ind_html = client.get("/api/v1/informes/descargar/individual/04/html")
    assert r_ind_html.status_code == 200
    assert "04 Libro Maestro" in r_ind_html.text
    r_ind_csv = client.get("/api/v1/informes/descargar/individual/04/csv")
    assert r_ind_csv.status_code == 200
    assert "Tipo Evento" in r_ind_csv.content.decode("utf-8-sig")
    assert client.get("/api/v1/informes/descargar/individual/99/csv").status_code == 404

    # Panel Fiscal en 3 pasos (API -> CSV -> Recálculo) + Bóveda SHA-256 sin botón Balance redundante ni detalle de 14 endpoints
    resp_dash = client.get("/")
    assert resp_dash.status_code == 200
    assert "1. Extracción Automática vía API Read-Only" in resp_dash.text
    assert "2. Complementar CSV de Transacciones" in resp_dash.text
    assert "3. Recalcular Libro Maestro y FIFO" in resp_dash.text
    assert "https://www.binance.com/es/my/download-center?type=asset-transaction-history" in resp_dash.text
    assert "/auditoria?tab=huecos" in resp_dash.text
    assert "Claves API" in resp_dash.text
    assert "Subir y Archivar CSV en Bóveda" in resp_dash.text
    assert "Progreso y Cursores por Endpoint de Binance" not in resp_dash.text
    assert "Actividad Reciente en el Libro Maestro" not in resp_dash.text
    cuerpo_main = resp_dash.text.split("<main", 1)[1]
    assert "Balance y Analítica" not in cuerpo_main

    # Balance y Analítica unificados en /balance y /graficas
    resp_graficas = client.get("/graficas")
    assert resp_graficas.status_code == 200
    assert "xl:grid-cols-2" in resp_graficas.text
    assert "h-64" not in resp_graficas.text

    resp_unificado = client.get("/api/v1/informes/balance-analitica?anio=&divisa=EUR&moneda=BTC")
    assert resp_unificado.status_code == 200
    assert "Valor Total Cuenta al Cierre (EUR)" in resp_unificado.text
    assert "Resultado Neto FIFO" in resp_unificado.text

    # Libro Maestro muestra 12 filas por defecto para evitar scroll vertical, paginador inferior y colores de tipo
    resp_tx_page = client.get("/transacciones")
    assert resp_tx_page.status_code == 200
    assert 'hx-get="/api/v1/transacciones/tabla?tamano=12"' in resp_tx_page.text
    resp_tx_tbl = client.get("/api/v1/transacciones/tabla")
    assert resp_tx_tbl.status_code == 200
    assert "Primera" in resp_tx_tbl.text
    assert "border-l-[#7DD9A5]" in resp_tx_tbl.text


def test_resumen_fiat_balances_y_diagnostico_descuadres(entorno_aislado: dict[str, object]) -> None:
    """Verifica el resumen Fiat, el balance por criptomoneda y el diagnóstico de descuadres."""
    from decimal import Decimal
    from app.models.fiscal import ResumenCuadreActivo
    from app.services.reconciliador import diagnosticar_descuadre

    client = entorno_aislado["client"]

    csv_bytes = (
        "User_ID,UTC_Time,Account,Operation,Coin,Change,Remark\n"
        "1,2025-03-01 09:00:00,Spot,Deposit,EUR,1000,SEPA\n"
        "1,2025-03-01 09:10:00,Spot,Transaction Spend,EUR,-500,\n"
        "1,2025-03-01 09:10:00,Spot,Transaction Buy,BTC,0.01,\n"
    ).encode("utf-8")
    assert (
        client.post(
            "/api/v1/ingesta/csv",
            files={"archivos": ("extracto_fiat_2025.csv", csv_bytes, "text/csv")},
        ).status_code
        == 200
    )
    assert client.post("/api/v1/proceso/recalcular", data={"sin_red": "true"}).status_code == 200

    resp_graficas = client.get("/graficas")
    assert resp_graficas.status_code == 200
    assert "Compras y Movimientos Fiat (EUR)" in resp_graficas.text
    assert "Balance Final por Criptomoneda" in resp_graficas.text
    assert "Movimientos por Año y Moneda" in resp_graficas.text
    assert "1000.00 €" in resp_graficas.text
    assert "500.00 €" in resp_graficas.text

    resp_tx_filtro = client.get("/transacciones?anio=2025&moneda=BTC")
    assert resp_tx_filtro.status_code == 200
    assert 'value="BTC"' in resp_tx_filtro.text

    resp_tabla_tx = client.get("/api/v1/transacciones/tabla?anio=2025&moneda=BTC")
    assert resp_tabla_tx.status_code == 200
    assert "Entra (+)" in resp_tabla_tx.text
    assert "Sale (-)" in resp_tabla_tx.text

    resp_informes = client.get("/informes")
    assert resp_informes.status_code == 200
    assert "Fiat Depositado / Comprado" in resp_informes.text
    assert "Balance Vivo (Coste FIFO)" in resp_informes.text

    resp_cuadres = client.get("/api/v1/auditoria/cuadres-tabla")
    assert resp_cuadres.status_code == 200
    assert "Motivo Probable / Solución" in resp_cuadres.text
    assert "bg-[#1E2A24]" in resp_cuadres.text

    c_neg = ResumenCuadreActivo(
        moneda="XRP",
        saldo_api=Decimal("0"),
        saldo_csv_neto=Decimal("0"),
        saldo_libro_maestro=Decimal("-50"),
        diferencia=Decimal("-50"),
        estado="DESCUADRE",
        actualizado_en_madrid="2026-11-28T21:00:00+01:00",
    )
    diag = diagnosticar_descuadre(c_neg, tiene_csv=False)
    assert diag["categoria"] == "FALTA_COMPRA_SPOT"

    c_mig = ResumenCuadreActivo(
        moneda="NPXS",
        saldo_api=Decimal("0"),
        saldo_csv_neto=Decimal("0"),
        saldo_libro_maestro=Decimal("612"),
        diferencia=Decimal("612"),
        estado="DESCUADRE",
        actualizado_en_madrid="2026-11-28T21:00:00+01:00",
    )
    assert diagnosticar_descuadre(c_mig, tiene_csv=False)["categoria"] == "MIGRACION_TOKEN"


def test_pestana_balance_mensual_eur_y_usd(entorno_aislado: dict[str, object]) -> None:
    """Verifica la nueva pestaña /balance y el fragmento HTMX en EUR y USD."""
    client = entorno_aislado["client"]

    csv_bytes = (
        "User_ID,UTC_Time,Account,Operation,Coin,Change,Remark\n"
        "1,2025-03-01 09:00:00,Spot,Deposit,EUR,1000,SEPA\n"
        "1,2025-04-01 10:00:00,Spot,Withdraw,EUR,-200,SEPA\n"
    ).encode("utf-8")
    assert (
        client.post(
            "/api/v1/ingesta/csv",
            files={"archivos": ("balance_2025.csv", csv_bytes, "text/csv")},
        ).status_code
        == 200
    )
    assert client.post("/api/v1/proceso/recalcular", data={"sin_red": "true"}).status_code == 200

    resp_pag = client.get("/balance")
    assert resp_pag.status_code == 200
    assert "Balance Mensual" in resp_pag.text
    assert "Balance Mensual y Analítica Fiscal" in resp_pag.text
    assert "800.00 €" in resp_pag.text

    resp_usd = client.get("/api/v1/informes/balance-mensual?anio=2025&divisa=USD")
    assert resp_usd.status_code == 200
    assert "Valor Total Cuenta al Cierre (USD)" in resp_usd.text
    assert "$" in resp_usd.text

    # Verificar valoración mark-to-market al precio de cierre de cada mes
    from datetime import UTC, datetime
    from decimal import Decimal
    from app.models.fiscal import CotizacionHistoricaEur

    SessionLocal = entorno_aislado["session_factory"]
    with SessionLocal() as db:
        db.add(
            CotizacionHistoricaEur(
                moneda="ETH",
                minuto_utc="2025-03-CIERRE",
                precio_eur=Decimal("2000"),
                fuente="BINANCE_1M_CIERRE",
            )
        )
        db.add(
            CotizacionHistoricaEur(
                moneda="ETH",
                minuto_utc="2025-04-CIERRE",
                precio_eur=Decimal("2500"),
                fuente="BINANCE_1M_CIERRE",
            )
        )
        db.commit()

    csv_eth = (
        "User_ID,UTC_Time,Account,Operation,Coin,Change,Remark\n"
        "1,2025-03-15 10:00:00,Spot,Deposit,ETH,2,Test\n"
    ).encode("utf-8")
    assert (
        client.post(
            "/api/v1/ingesta/csv",
            files={"archivos": ("eth_2025.csv", csv_eth, "text/csv")},
        ).status_code
        == 200
    )
    assert client.post("/api/v1/proceso/recalcular", data={"sin_red": "true"}).status_code == 200

    resp_mtm = client.get("/api/v1/informes/balance-mensual?anio=2025&divisa=EUR")
    assert resp_mtm.status_code == 200
    assert "5000.00 €" in resp_mtm.text
    assert "5800.00 €" in resp_mtm.text
    assert "ETH (5000.00 €)" in resp_mtm.text

    resp_upd = client.post(
        "/api/v1/informes/actualizar-cierres",
        data={"anio": "2025", "divisa": "EUR", "sin_red": "true"},
    )
    assert resp_upd.status_code == 200
    assert "5800.00 €" in resp_upd.text

    # Si existe instantánea real con saldo 0 tras el último movimiento, los meses posteriores deben cerrar en 0.00 €
    from app.models.fiscal import InstantaneaSaldo

    with SessionLocal() as db:
        db.add(
            InstantaneaSaldo(
                moneda="ETH",
                saldo_spot=Decimal("0"),
                saldo_funding=Decimal("0"),
                saldo_earn=Decimal("0"),
                saldo_total_api=Decimal("0"),
                capturado_en_madrid="2026-11-28T22:00:00+01:00",
            )
        )
        db.add(
            InstantaneaSaldo(
                moneda="EUR",
                saldo_spot=Decimal("0"),
                saldo_funding=Decimal("0"),
                saldo_earn=Decimal("0"),
                saldo_total_api=Decimal("0"),
                capturado_en_madrid="2026-11-28T22:00:00+01:00",
            )
        )
        db.commit()

    resp_anclado = client.get("/api/v1/informes/balance-analitica?anio=2026&divisa=EUR")
    assert resp_anclado.status_code == 200
    assert "0.00 €" in resp_anclado.text
    assert "anclados al saldo real actual de Binance" not in resp_anclado.text


def test_auditoria_huecos_fifo_paginacion_y_limpieza_ui(entorno_aislado: dict[str, object]) -> None:
    """Verifica Huecos FIFO paginados, eliminación de Europe/Madrid, barra en /informes y 4 pestañas en /balance."""
    from datetime import UTC, datetime
    from decimal import Decimal
    from app.models.fiscal import InstantaneaSaldo, TransmisionFifo
    from app.models.transacciones import TransaccionUnificada

    client = entorno_aislado["client"]
    SessionLocal = entorno_aislado["session_factory"]

    csv_hueco = (
        "User_ID,UTC_Time,Account,Operation,Coin,Change,Remark\n"
        "1,2025-02-01 10:00:00,Spot,Deposit,EUR,500,SEPA\n"
        "1,2025-02-01 11:00:00,Spot,Deposit,BNB,1,Inicial\n"
        "1,2025-02-02 10:00:00,Spot,Simple Earn Flexible Subscription,BNB,-1,\n"
        "1,2025-02-03 10:00:00,Spot,Simple Earn Flexible Redemption,BNB,1.05,Earn\n"
        "1,2025-02-04 12:00:00,Spot,Small Assets Exchange BNB,BNB,-1.05,Polvo\n"
    ).encode("utf-8")
    assert (
        client.post(
            "/api/v1/ingesta/csv",
            files={"archivos": ("huecos_2025.csv", csv_hueco, "text/csv")},
        ).status_code
        == 200
    )
    assert client.post("/api/v1/proceso/recalcular", data={"sin_red": "true"}).status_code == 200

    # 1. Cero menciones de Europe/Madrid / Hora oficial en rutas principales y exportaciones HTML
    for ruta in ["/", "/transacciones", "/balance", "/auditoria", "/informes", "/api/v1/informes/descargar/html"]:
        r = client.get(ruta)
        assert r.status_code == 200
        assert "Europe/Madrid" not in r.text
        assert "Hora oficial" not in r.text

    r_ind = client.get("/api/v1/informes/descargar/individual/01/html")
    assert r_ind.status_code == 200
    assert "Europe/Madrid" not in r_ind.text
    assert "Hora oficial" not in r_ind.text

    # 2. /informes sin botones redundantes y con barra completa sobre las filas
    r_inf = client.get("/informes")
    assert r_inf.status_code == 200
    assert "Auditoría y Causas" not in r_inf.text
    assert "Excel Completo (.xlsx)" in r_inf.text
    assert "CSV Completo (ZIP)" in r_inf.text
    assert "HTML Completo" in r_inf.text

    # 3. /balance con 4 pestañas, sin botón de Precios de Cierre ni mensaje confuso, y con paginación
    r_bal = client.get("/balance")
    assert r_bal.status_code == 200
    assert "Actualizar Precios de Cierre" not in r_bal.text
    assert "anclados al saldo real actual de Binance" not in r_bal.text
    for etiqueta in [
        "Evolución Mensual",
        "Mes a Mes",
        "Resultados FIFO",
        "Tipos y Top Activos",
        "Saldos Actuales",
        "Resumen por Año",
        "Movimientos Fiat (EUR)",
    ]:
        assert etiqueta in r_bal.text

    r_bal_pag = client.get("/api/v1/informes/balance-analitica?pag_meses=1&pag_activos=1&pag_anual=1&pag_fiat=1")
    assert r_bal_pag.status_code == 200

    # 4. /auditoria y /api/v1/auditoria/huecos-tabla muestran la pestaña y tabla paginada de Huecos FIFO
    with SessionLocal() as db:
        tx = (
            db.query(TransaccionUnificada)
            .filter(
                (TransaccionUnificada.moneda_entrada == "BNB")
                | (TransaccionUnificada.moneda_salida == "BNB")
            )
            .first()
        )
        assert tx is not None
        db.add(
            TransmisionFifo(
                transaccion_id=tx.id,
                lote_id=None,
                anio_fiscal=2025,
                moneda="BNB",
                rol="PRINCIPAL",
                fecha_adquisicion_utc=datetime(2025, 2, 4, 12, 0, tzinfo=UTC),
                fecha_transmision_utc=datetime(2025, 2, 4, 12, 0, tzinfo=UTC),
                dias_tenencia=0,
                cantidad_consumida=Decimal("1.05"),
                valor_transmision_eur=Decimal("300"),
                coste_adquisicion_eur=Decimal("0"),
                ganancia_perdida_eur=Decimal("300"),
                es_hueco_fifo=True,
            )
        )
        db.add(
            InstantaneaSaldo(
                moneda="BNB",
                saldo_spot=Decimal("0"),
                saldo_funding=Decimal("0"),
                saldo_earn=Decimal("0"),
                saldo_total_api=Decimal("0"),
                capturado_en_madrid="2026-11-29T12:00:00+01:00",
            )
        )
        db.add(
            InstantaneaSaldo(
                moneda="EUR",
                saldo_spot=Decimal("500"),
                saldo_funding=Decimal("0"),
                saldo_earn=Decimal("0"),
                saldo_total_api=Decimal("500"),
                capturado_en_madrid="2026-11-29T12:00:00+01:00",
            )
        )
        db.commit()

    r_aud = client.get("/auditoria")
    assert r_aud.status_code == 200
    assert "Huecos FIFO" in r_aud.text

    r_huecos = client.get("/api/v1/auditoria/huecos-tabla?pagina=1&moneda=BNB")
    assert r_huecos.status_code == 200
    assert "BNB" in r_huecos.text
    assert "Ver en Libro" in r_huecos.text

    # 5. Balance mensual incluye MOVIMIENTO_INTERNO neto, sin falsos descuadres frente a InstantaneaSaldo
    from app.services.motor_fiscal_fifo import obtener_balance_mensual

    with SessionLocal() as db:
        bal = obtener_balance_mensual(db, anio=2025, divisa="EUR")
        assert bal["monedas_descuadre_ancladas"] == 0


def test_formato_decimal_sin_notacion_cientifica_en_vistas(entorno_aislado: dict[str, object]) -> None:
    """Verifica que importes pequeños (< 1e-6) se muestren en formato decimal plano y no como 3.2E-7."""
    from datetime import UTC, datetime
    from decimal import Decimal
    from app.models.fiscal import TransmisionFifo
    from app.models.transacciones import TransaccionUnificada

    client = entorno_aislado["client"]
    SessionLocal = entorno_aislado["session_factory"]

    csv_micro = (
        "User_ID,UTC_Time,Account,Operation,Coin,Change,Remark\n"
        "1,2025-05-01 09:00:00,Spot,Commission Fee Shared With You,BTC,0.00000032,Rebate\n"
        "1,2025-05-01 10:00:00,Spot,Buy,ETH,0.00000016,\n"
        "1,2025-05-01 10:00:00,Spot,Fee,BNB,-0.00000070,\n"
    ).encode("utf-8")
    assert (
        client.post(
            "/api/v1/ingesta/csv",
            files={"archivos": ("micro_2025.csv", csv_micro, "text/csv")},
        ).status_code
        == 200
    )
    assert client.post("/api/v1/proceso/recalcular", data={"sin_red": "true"}).status_code == 200

    with SessionLocal() as db:
        tx = db.query(TransaccionUnificada).filter(TransaccionUnificada.moneda_entrada == "BTC").first()
        assert tx is not None
        db.add(
            TransmisionFifo(
                transaccion_id=tx.id,
                lote_id=None,
                anio_fiscal=2025,
                moneda="BTC",
                rol="PRINCIPAL",
                fecha_adquisicion_utc=datetime(2025, 5, 1, 9, 0, tzinfo=UTC),
                fecha_transmision_utc=datetime(2025, 5, 1, 9, 0, tzinfo=UTC),
                dias_tenencia=0,
                cantidad_consumida=Decimal("0.00000032"),
                valor_transmision_eur=Decimal("0.03"),
                coste_adquisicion_eur=Decimal("0"),
                ganancia_perdida_eur=Decimal("0.03"),
                es_hueco_fifo=True,
            )
        )
        db.commit()

    r_tx = client.get("/api/v1/transacciones/tabla?anio=2025")
    assert r_tx.status_code == 200
    assert "+0.00000032" in r_tx.text
    assert "+0.00000016" in r_tx.text
    assert "0.0000007 BNB" in r_tx.text
    assert "E-7" not in r_tx.text
    assert "E-8" not in r_tx.text

    for ruta in [
        "/api/v1/auditoria/cuadres-tabla",
        "/api/v1/auditoria/lotes-tabla",
        "/api/v1/auditoria/huecos-tabla",
        "/api/v1/informes/balance-analitica",
    ]:
        r = client.get(ruta)
        assert r.status_code == 200
        assert "E-7" not in r.text
        assert "E-8" not in r.text

    assert "0.00000032" in client.get("/api/v1/auditoria/cuadres-tabla").text
    assert "0.00000032" in client.get("/api/v1/auditoria/lotes-tabla").text
    assert "0.00000032" in client.get("/api/v1/auditoria/huecos-tabla").text


def test_claves_api_web_tab_huecos_y_balance_earn_y_trading(
    entorno_aislado: dict[str, object],
    tmp_path: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifica guardado de API Keys en .env desde web, /auditoria?tab=huecos y balance con Earn + trading."""
    from pathlib import Path
    from decimal import Decimal
    from app.api.v1 import ingesta as modulo_ingesta
    from app.core import config as modulo_config
    from app.models.fiscal import CotizacionHistoricaEur
    from app.services.motor_fiscal_fifo import obtener_balance_mensual

    client = entorno_aislado["client"]
    SessionLocal = entorno_aislado["session_factory"]

    # 1. Guardar claves API desde la web contra un .env temporal aislado
    env_tmp = Path(str(tmp_path)) / ".env"
    env_tmp.write_text("PUERTO_APP=8050\n", encoding="utf-8")

    def _guardar_en_tmp(api_key: str, api_secret: str) -> modulo_config.Configuracion:
        return modulo_config.guardar_credenciales_api_env(api_key, api_secret, ruta_env=env_tmp)

    monkeypatch.setattr(modulo_ingesta, "guardar_credenciales_api_env", _guardar_en_tmp)
    with modulo_ingesta._lock_sync:
        snap_sync = dict(modulo_ingesta._estado_sync)
    try:
        resp_keys = client.post(
            "/api/v1/config/api-keys",
            data={"api_key": "clave_demo_123", "api_secret": "secreto_ultra_privado"},
            headers={"HX-Request": "true"},
        )
        assert resp_keys.status_code == 200
        assert "Claves API guardadas en .env" in resp_keys.text
        assert "secreto_ultra_privado" not in resp_keys.text
        contenido_env = env_tmp.read_text(encoding="utf-8")
        assert "BINANCE_API_KEY=clave_demo_123" in contenido_env
        assert "BINANCE_API_SECRET=secreto_ultra_privado" in contenido_env
    finally:
        with modulo_ingesta._lock_sync:
            modulo_ingesta._estado_sync.clear()
            modulo_ingesta._estado_sync.update(snap_sync)
        modulo_config.obtener_configuracion.cache_clear()

    # 2. Enlace directo a ?tab=huecos en Auditoría
    r_huecos_tab = client.get("/auditoria?tab=huecos")
    assert r_huecos_tab.status_code == 200
    assert "tab: 'huecos'" in r_huecos_tab.text

    # 3. Balance mensual conserva activos suscritos a Simple Earn y separa trading interno de flujos reales
    with SessionLocal() as db:
        db.add(
            CotizacionHistoricaEur(
                moneda="ETH",
                minuto_utc="2025-02-CIERRE",
                precio_eur=Decimal("2000"),
                fuente="BINANCE_1M_CIERRE",
            )
        )
        db.add(
            CotizacionHistoricaEur(
                moneda="ETH",
                minuto_utc="2025-03-CIERRE",
                precio_eur=Decimal("2000"),
                fuente="BINANCE_1M_CIERRE",
            )
        )
        db.commit()

    csv_earn = (
        "User_ID,UTC_Time,Account,Operation,Coin,Change,Remark\n"
        "1,2025-02-01 10:00:00,Spot,Deposit,ETH,1,\n"
        "1,2025-02-02 10:00:00,Spot,Simple Earn Flexible Subscription,ETH,-1,\n"
        "1,2025-02-10 10:00:00,Spot,Transaction Sold,USDT,-500,\n"
        "1,2025-02-10 10:00:00,Spot,Transaction Buy,USDT,500,\n"
        "1,2025-03-15 10:00:00,Spot,Simple Earn Flexible Redemption,ETH,1,\n"
    ).encode("utf-8")
    assert (
        client.post(
            "/api/v1/ingesta/csv",
            files={"archivos": ("earn_mes_2025.csv", csv_earn, "text/csv")},
        ).status_code
        == 200
    )
    assert client.post("/api/v1/proceso/recalcular", data={"sin_red": "true"}).status_code == 200

    with SessionLocal() as db:
        bal = obtener_balance_mensual(db, anio=2025, divisa="EUR")
        por_mes = {m["mes_nombre"]: m for m in bal["detalle_mensual"]}
        # En febrero aunque ETH pasó a Earn sigue valiendo 2000.00 EUR dentro de Binance
        assert por_mes["Febrero"]["balance_acumulado"] == Decimal("2000.00")
        assert por_mes["Marzo"]["balance_acumulado"] == Decimal("2000.00")
        # Escala independiente: en febrero el valor de cierre (2000) alcanza 100.0%
        feb_graf = next(d for d in bal["datos_grafica"] if d["etiqueta"].startswith("Feb"))
        assert feb_graf["alt_balance_pct"] == 100.0

    # 4. Filtros útiles en /balance y /api/v1/informes/balance-analitica (tipo y solo_saldo, sin select de divisa y color ámbar)
    r_bal_page = client.get("/balance")
    assert r_bal_page.status_code == 200
    assert 'name="tipo"' in r_bal_page.text
    assert 'role="switch"' in r_bal_page.text
    assert "solo_saldo" in r_bal_page.text
    assert 'name="divisa"' not in r_bal_page.text
    assert "text-[#F2CC7D]" in r_bal_page.text
    assert "Limpiar filtros" in r_bal_page.text

    r_trading = client.get("/api/v1/informes/balance-analitica?anio=2025&tipo=TRADING&solo_saldo=true")
    assert r_trading.status_code == 200
    assert "Resultado Neto FIFO" in r_trading.text


def test_pestana_datos_personales_excel_multipestana_y_mes_a_mes_12_filas(
    entorno_aislado: dict[str, object],
) -> None:
    """Verifica /datos-personales con Excel multi-pestaña, descarga HTML simplificada y Mes a Mes a 12 filas."""
    import io
    from openpyxl import Workbook
    from app.api.v1.informes import construir_contexto_balance_analitica

    client = entorno_aislado["client"]
    SessionLocal = entorno_aislado["session_factory"]

    # 1. Mes a Mes pagina a 12 filas
    csv_13_meses = "\n".join(
        ["User_ID,UTC_Time,Account,Operation,Coin,Change,Remark"]
        + [f"1,2024-{m:02d}-10 10:00:00,Spot,Deposit,EUR,10,SEPA" for m in range(1, 13)]
        + ["1,2025-01-10 10:00:00,Spot,Deposit,EUR,10,SEPA"]
    ).encode("utf-8")
    assert (
        client.post(
            "/api/v1/ingesta/csv",
            files={"archivos": ("trece_meses.csv", csv_13_meses, "text/csv")},
        ).status_code
        == 200
    )
    assert client.post("/api/v1/proceso/recalcular", data={"sin_red": "true"}).status_code == 200
    with SessionLocal() as db:
        ctx_bal = construir_contexto_balance_analitica(db)
        assert ctx_bal["p_meses"]["tamano"] == 12
        assert len(ctx_bal["p_meses"]["registros"]) == 12
        assert ctx_bal["p_meses"]["total_paginas"] >= 2

    # 2. Vista /datos-personales en menú y estado vacío inicial
    r_vacio = client.get("/datos-personales")
    assert r_vacio.status_code == 200
    assert "Datos Personales" in r_vacio.text
    assert "Sube tu fichero Excel de Datos Personales" in r_vacio.text

    # 3. Subir archivo inválido devuelve aviso controlado en HTMX o 400 en API
    r_err = client.post(
        "/api/v1/datos-personales/subir",
        files={"archivo": ("invalido.xlsx", b"no-es-excel", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert r_err.status_code == 400

    # 4. Generar Excel multi-pestaña válido y subirlo por HTMX
    wb = Workbook()
    ws1 = wb.active
    ws1.title = "Perfil KYC"
    ws1.append(["Campo", "Valor", "Fecha Registro"])
    ws1.append(["Pais", "ES", "2021-03-10 12:00:00"])
    ws1.append(["Nivel KYC", "Verificado", "2021-03-11 09:30:00"])

    ws2 = wb.create_sheet("Actividad")
    ws2.append(["Fecha", "Moneda", "Cantidad", "IP"])
    ws2.append(["2024-05-01 08:00:00", "BTC", 0.00000032, "192.0.2.1"])
    ws2.append(["2024-06-15 18:10:00", "EUR", 500.0, "192.0.2.2"])

    buf = io.BytesIO()
    wb.save(buf)
    wb.close()

    r_up = client.post(
        "/api/v1/datos-personales/subir",
        files={
            "archivo": (
                "binance_datos_personales.xlsx",
                buf.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        headers={"HX-Request": "true"},
    )
    assert r_up.status_code == 200
    assert "binance_datos_personales.xlsx" in r_up.text
    assert "Resumen Simplificado" in r_up.text
    assert "Perfil KYC (2)" in r_up.text
    assert "Actividad (2)" in r_up.text

    # 5. Consultar pestaña Actividad con filtro y formato sin notación científica
    r_hoja = client.get("/api/v1/datos-personales/panel?hoja=Actividad&q=BTC&pagina=1")
    assert r_hoja.status_code == 200
    assert "0.00000032" in r_hoja.text
    assert "E-7" not in r_hoja.text

    # 6. Descargar Informe Simplificado HTML
    r_html = client.get("/api/v1/datos-personales/descargar/html")
    assert r_html.status_code == 200
    assert "Informe Simplificado · Datos Personales Binance" in r_html.text
    assert "Perfil KYC" in r_html.text
    assert "Europe/Madrid" not in r_html.text


def test_ux_privacidad_ojito_switches_y_enlaces_binance(
    entorno_aislado: dict[str, object],
) -> None:
    """Verifica el botón de privacidad (ojito), switches sin checkbox y enlaces oficiales Binance."""
    client = entorno_aislado["client"]

    # Páginas principales con botón de ojo, iconos SVG y cero checkbox clásicos
    rutas = ["/", "/balance", "/flujos", "/transacciones", "/auditoria", "/datos-personales"]
    for ruta in rutas:
        resp = client.get(ruta)
        assert resp.status_code == 200, f"Fallo en ruta {ruta}"
        assert 'id="btn-modo-privacidad"' in resp.text
        assert 'type="checkbox"' not in resp.text
        assert "<svg" in resp.text

    # Enlaces y avisos de solo lectura / privacidad en panel principal y datos personales
    r_home = client.get("/")
    assert 'role="switch"' in r_home.text
    assert "https://www.binance.com/es/my/settings/api-management" in r_home.text
    assert "solo lectura" in r_home.text.lower()
    assert "dato-sensible" in r_home.text

    r_dp = client.get("/datos-personales")
    assert "https://www.binance.com/es/my/settings/preference" in r_dp.text
    assert "Privacidad" in r_dp.text
    assert "Descargar datos personales" in r_dp.text


def test_excel_datos_personales_dimension_a1_notas_y_vertical(
    entorno_aislado: dict[str, object],
) -> None:
    """Verifica parseo de Excel Binance con dimension=A1, fila título, notación científica y hoja vertical."""
    import io
    import re
    import zipfile
    from openpyxl import Workbook

    client = entorno_aislado["client"]

    wb = Workbook()
    ws_bal = wb.active
    ws_bal.title = "Account Balance"
    ws_bal.append(["Spot"])
    ws_bal.append(["Currency Name", "All Positions", "Vacia"])
    ws_bal.append(["ADA", "7.3E-7", None])
    ws_bal.append(["EUR", "1250.5", None])

    ws_val = wb.create_sheet("Address Validate")
    ws_val.append(["Residence:", "ES"])
    ws_val.append(["KYC Level:", "2"])

    raw = io.BytesIO()
    wb.save(raw)
    wb.close()

    # Forzar <dimension ref="A1"/> dentro de los XML de las hojas como hace Binance
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw.getvalue()), "r") as zin, zipfile.ZipFile(
        out, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename.startswith("xl/worksheets/sheet") and item.filename.endswith(".xml"):
                txt = data.decode("utf-8")
                txt = re.sub(r'<dimension ref="[^"]+"\s*/?>', '<dimension ref="A1"/>', txt)
                data = txt.encode("utf-8")
            zout.writestr(item, data)

    r_up = client.post(
        "/api/v1/datos-personales/subir",
        files={
            "archivo": (
                "binance_dimension_a1.xlsx",
                out.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        headers={"HX-Request": "true"},
    )
    assert r_up.status_code == 200
    assert "Account Balance (2)" in r_up.text
    assert "Address Validate (2)" in r_up.text
    assert "dato-sensible" in r_up.text

    r_ab = client.get("/api/v1/datos-personales/panel?hoja=Account%20Balance&pagina=1")
    assert r_ab.status_code == 200
    assert "0.00000073" in r_ab.text
    assert "7.3E-7" not in r_ab.text
    assert "Vacia" not in r_ab.text

    r_val = client.get("/api/v1/datos-personales/panel?hoja=Address%20Validate&pagina=1")
    assert r_val.status_code == 200
    assert "Residence" in r_val.text
    assert "ES" in r_val.text
    assert "KYC Level" in r_val.text
    assert "Campo" in r_val.text
    assert "Valor" in r_val.text
