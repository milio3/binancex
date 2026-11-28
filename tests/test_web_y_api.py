"""Pruebas funcionales de endpoints REST v1, vistas Web Jinja2 y fragmentos HTMX."""

import io
import zipfile

from openpyxl import load_workbook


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

    # 3. Consultar vistas Web principales
    for ruta in ("/", "/ingesta", "/transacciones", "/informes", "/auditoria"):
        r = client.get(ruta)
        assert r.status_code == 200, f"Fallo en {ruta}"
        assert "BinanceX" in r.text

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
