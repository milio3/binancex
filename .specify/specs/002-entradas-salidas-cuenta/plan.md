# Plan de Arquitectura Técnica: Pestaña de Entradas y Salidas

## 1. Impacto en Arquitectura y Datos

No es necesario alterar el esquema de tablas SQLite (`ALTER TABLE`), preservando compatibilidad 100 % con bases de datos existentes sin migraciones destructivas.
En su lugar, se crea un servicio dedicado de lectura y enriquecimiento **`app/services/flujos_cuenta.py`** que combina:
- `TransaccionUnificada` (Libro Maestro ya conciliado y valorado en EUR).
- `EventoApiCrudo` (cruce por `clave_idempotencia == clave_unica_nativa`) para extraer metadatos granulares del JSON crudo de Binance sin duplicar almacenamiento:
  - `WITHDRAW_CRIPTO`: `address` (destino), `addressTag` (memo/tag destino), `info` (extracción limpia de la dirección hot-wallet de origen de Binance, descartando textos no dirección como `"risk control"`), `transferType` (`0` on-chain vs `1` off-chain), `network`, `txId`, `confirmNo`.
  - `DEPOSIT_CRIPTO`: `address` (dirección de depósito en Binance), `addressTag` (memo/tag entrada), `sourceAddress` (si viene en el JSON), `transferType`, `network`, `txId`, `confirmTimes`.
  - `FIAT_ORDERS_DEP` / `FIAT_ORDERS_WIT` / `FIAT_PAY_BUY` / `FIAT_PAY_SELL`: `method` / `paymentMethod`, `orderNo`, `fiatCurrency`, `cryptoCurrency`.

### Clasificación Determinista de Flujos
- **Entradas (`sentido = "ENTRADA"`):**
  - `DEPOSITO_FIAT`: Carga fiat a Binance.
  - `COMPRA` con `categoria_origen` iniciada por `"Pago Fiat "` y sin `"Cash Balance"`, o `"Buy Crypto With Fiat"`: Entrada directa de dinero fiat externo convertido a cripto.
  - `DEPOSITO_CRIPTO`: Entrada de criptomoneda (On-Chain o Off-Chain).
  - *(Opcionales según alcance)*: `INGRESO_AIRDROP` (`CON_AIRDROPS` / `TODOS_INCL_EARN`), `INGRESO_EARN` y `REEMBOLSO_FEE` (`TODOS_INCL_EARN`).
- **Salidas (`sentido = "SALIDA"`):**
  - `RETIRO_FIAT`: Retiro fiat fuera de Binance.
  - `VENTA` con `categoria_origen` iniciada por `"Pago Fiat "` y sin `"Cash Balance"`: Salida directa de cripto vendida a cuenta/tarjeta externa.
  - `RETIRO_CRIPTO`: Retiro de criptomoneda (On-Chain a blockchain o Off-Chain a otra cuenta Binance).

### Catálogo de Exploradores Blockchain
Módulo/diccionario puro en `app/services/flujos_cuenta.py` con rutas HTTPS de solo lectura para `tx` y `address` por red normalizada (`ETH`, `BSC`, `TRX`, `BTC`, `MATIC`/`POL`, `ADA`, `XRP`, `XLM`, `TON`, `HBAR`, `ROSE`, `CHZ`/`CHZ2`, `IOTA`, `ARB`, `OP`, `BASE`, `AVAXC`, `SOL`, `LTC`, `DOGE`, `BNB`), ignorando `txId` que comiencen por `"Off-chain"` o `transferType == 1`.

---

## 2. Contratos de API, Exportación y Vistas Web

### Vistas Web (`app/web/routes.py`)
- `GET /flujos` (`pagina_activa = "flujos"`): Renderiza `pages/flujos.html` con años disponibles, redes detectadas, filtros iniciales, resumen KPI y tabla inicial.
- Enlace añadido en `templates/layouts/base.html`: `('/flujos', 'flujos', 'Entradas y Salidas')`.

### Endpoints API v1 (`app/api/v1/flujos.py`, registrado en `app/main.py`)
- `GET /api/v1/flujos`: Respuesta JSON paginada (`PaginaFlujos`) con `kpis` y `items` (`FlujoCuentaOut`).
- `GET /api/v1/flujos/tabla`: Fragmento HTML HTMX (`fragments/panel_flujos.html`) que incluye tarjetas KPI actualizadas + tabla paginada según sub-pestaña (`TODAS`, `ENTRADA`, `SALIDA`), `anio`, `alcance`, `canal`, `moneda`, `red`, `q`, `pagina`, `tamano`.
- `GET /api/v1/flujos/exportar/{formato}` (`csv` o `xlsx`): Descarga directa con los mismos filtros activos.
- `POST /api/v1/flujos/{tx_id}/alternar-traspaso`: Reutiliza o delega el alternado de traspaso propio en retiros cripto devolviendo la fila actualizada en `fragments/fila_flujo.html`.

### Esquemas Pydantic (`app/schemas/flujos.py`)
- `FlujoCuentaOut`, `KpisFlujos`, `PaginaFlujos`.

---

## 3. Diseño UI/UX (7 Estados y Ergonomía QHD 32")

- **Templates:**
  - `app/web/templates/pages/flujos.html`: Cabecera, sub-pestañas (`Todas`, `Entradas`, `Salidas`), barra de filtros HTMX (controles `h-11`/`h-12`, texto `>=15px`), botones de exportación (`CSV` / `Excel .xlsx`) sincronizados con los filtros, y contenedor `#panel-flujos`.
  - `app/web/templates/fragments/panel_flujos.html`: 4 tarjetas KPI comparativas + controles de paginación + tabla desahogada (`min-h-[56px]`, texto `15-16px`, `tabular-nums`) + estado vacío sereno.
  - `app/web/templates/fragments/fila_flujo.html`: Fila con fecha Madrid, badge de sentido (`ENTRADA` salvia / `SALIDA` coral) + canal, moneda/token y cantidad, comisión, valor EUR, red + memo/tag, origen -> destino con copia rápida Alpine (`x-data="{ copiado: false }"`) y enlaces a exploradores, y `TxID` / `Order ID`.
- **7 Estados:**
  1. Reposo: paleta `#171A1F` / `#20252C` / `#1A1D23`.
  2. Hover: `hover:bg-[#303844]/40`.
  3. Activo: `active:scale-[0.98]`.
  4. Foco: anillo `:focus-visible` de `binancex.css`.
  5. Carga: `hx-indicator` discreto en barra de filtros/sub-pestañas.
  6. Vacío: panel sereno con icono SVG y botón para restablecer filtros.
  7. Error: tolerancia ante parámetros vacíos (`anio=""`) sin 422.

---

## 4. Estrategia de Pruebas (`tests/test_flujos.py`)

Pruebas aisladas con `entorno_aislado` y `db_session` (SQLite temporal):
1. Clasificación correcta de `DEPOSITO_FIAT`, `COMPRA` con `Pago Fiat Bank Transfer (SEPA)` (incluida como ENTRADA), `COMPRA` con `Pago Fiat Cash Balance` (excluida de flujos externos), `DEPOSITO_CRIPTO`, `RETIRO_CRIPTO` y `RETIRO_FIAT`.
2. Extracción de direcciones origen/destino (`info` con formatos `broadcast:...`, `addr,block`, `addr` directa; `addressTag`; `sourceAddress`; detección `Off-chain`).
3. Generación de URLs de exploradores blockchain y omisión en `Off-chain`.
4. Filtro opcional de `CON_AIRDROPS` y `TODOS_INCL_EARN`.
5. Endpoints HTTP `/flujos`, `/api/v1/flujos`, `/api/v1/flujos/tabla`, `/api/v1/flujos/exportar/csv`, `/api/v1/flujos/exportar/xlsx` y verificación de reglas UI (`15px`, cero `fetch` en Alpine, altura controles).
