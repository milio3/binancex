# Plan Técnico de Arquitectura: BinanceX

## 1. Clasificación y Stack Tecnológico
- **Nivel de Proyecto (`GEMINI.md`):** Nivel 2 — Aplicación Estándar Modular (`app/core`, `app/models`, `app/schemas`, `app/services`, `app/api`, `app/web`, `app/cli.py`, `tests/`).
- **Backend y CLI Compartidos:** Python 3.12 / 3.15, FastAPI, SQLAlchemy 2.x (sesiones síncronas sobre SQLite WAL delegadas al threadpool de Starlette), Pydantic v2 + Pydantic Settings, `httpx`, `openpyxl`, `typer` / `rich` (CLI legible).
- **Frontend Desacoplado:** Jinja2 + HTMX + Alpine.js (exclusivamente estado efímero de UI, sin `fetch`) + Tailwind CSS (CDN/utilidades directas o CSS modular sin negro puro) + SVG en línea.
- **Puerto asignado:** `8050` (registrado en `GEMINI.md`).

## 2. Esquema de Persistencia SQLite WAL
- Pragmas obligatorios al conectar: `PRAGMA journal_mode=WAL;`, `PRAGMA synchronous=NORMAL;`, `PRAGMA foreign_keys=ON;`, `busy_timeout=10000`.
- Todas las cantidades monetarias y cripto se almacenan con tipo `TypeDecorator` sobre `TEXT` que serializa y deserializa `decimal.Decimal` exacto (preservando hasta 18 decimales sin pérdida binaria).

### Tablas Principales
1. `archivos_boveda`: inventario inmutable con `sha256`, tipo (`API_JSON`, `CSV_MAYOR`), ruta, rango temporal y timestamp Madrid.
2. `estados_sincronizacion`: cursores por `(dominio, clave_curso)` para reanudación incremental.
3. `eventos_api_crudos`: eventos normalizados desde endpoints REST (`/api/v3/myTrades`, `/sapi/v1/convert/tradeFlow`, `/sapi/v1/capital/deposit/hisrec`, `/sapi/v1/capital/withdraw/history`, `/sapi/v1/fiat/orders`, `/sapi/v1/fiat/payments`, `/sapi/v1/simple-earn/*`, `/sapi/v1/asset/assetDividend`, `/sapi/v1/asset/dribblet`, `/sapi/v1/rebate/taxQuery`).
4. `apuntes_csv_mayor`: filas individuales de *Generate all statements* con `id_grupo_mayor` asignado por el agrupador.
5. `transacciones_unificadas`: libro maestro conciliado y enriquecido con valoración EUR (`valor_eur_operacion`, `valor_eur_comision`, `fuente_cotizacion_eur`), `tx_id_blockchain`, `order_id`, `trade_id`, `origen_dato` y bandera `es_traspaso_propio`.
6. `cotizaciones_historicas_eur`: caché local `(moneda, minuto_utc)` -> `precio_eur`, `fuente`.
7. `lotes_fifo` y `transmisiones_fifo`: trazabilidad lote a lote para AEAT y saldo vivo post-Binance.
8. `instantaneas_saldo`: saldos reales consultados a la API para auditoría de cuadre.

## 3. Contratos de API REST y Rutas Web
- `GET /health` -> `200 {"status": "ok", "version": "..."}`
- `GET /ready` -> `200 {"status": "ready", "db": "ok"}` (ejecuta `SELECT 1`)
- **Web UI (HTML Jinja2):**
  - `GET /` -> Panel Principal y Resumen Fiscal por ejercicio.
  - `GET /ingesta` -> Centro de Ingesta Doble Blindaje (subida CSV/TAR.GZ + disparo sincronización API + estado bóveda).
  - `GET /transacciones` -> Explorador Maestro paginado y filtrable por año, tipo, moneda, origen y búsqueda.
  - `GET /informes` -> Centro de Informes Estilo Summ (descarga individual o paquete completo `.xlsx`/`.csv`/`.html`).
  - `GET /auditoria` -> Cuadre de saldos por activo, advertencias FIFO y tabla de Lotes Vivos.
- **API v1 (JSON / HTMX):**
  - `POST /api/v1/ingesta/csv` (subida multipart `.csv`/`.zip`/`.tar.gz`, retorna fragmento HTML o JSON).
  - `POST /api/v1/ingesta/sincronizar` (lanza tarea en segundo plano con progreso).
  - `GET /api/v1/ingesta/estado` (fragmento HTMX de progreso y última sincronización).
  - `POST /api/v1/proceso/recalcular` (reconcilia + cotiza EUR + recalcula FIFO).
  - `GET /api/v1/transacciones/tabla` (fragmento HTMX paginado de filas).
  - `PATCH /api/v1/transacciones/{id}/traspaso` (alternar si un retiro es traspaso propio o disposición gravable y recalcular).
  - `GET /api/v1/informes/descargar/{formato}` (`xlsx`, `csv-zip`, `html`, filtrado por `anio`).
  - `GET /api/v1/auditoria/boveda` (verificación SHA-256 + `PRAGMA integrity_check`).

## 4. Estrategia de Tests y Validación
- Base de datos aislada en `tests/conftest.py` mediante `tmp_path` y `app.dependency_overrides[get_db]`.
- Mocks deterministas de Binance API con `httpx.MockTransport` (sin llamadas reales en tests).
- Verificación obligatoria dual antes de finalizar:
  - `uv run --python 3.15 pytest -v`
  - `uv run --python 3.12 pytest -v`
