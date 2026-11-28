# BinanceX — Bóveda Documental y Motor Fiscal AEAT (FIFO)

Herramienta local soberana para extraer, conciliar, auditar y custodiar el 100 % del historial de una cuenta de Binance antes de su cierre en España/UE (31/12/2026), generando la documentación contable y fiscal equivalente a plataformas comerciales bajo normativa **AEAT (FIFO en EUR)**.

## Características Principales

- **Doble Blindaje:** combina extracción por **API Read-Only** de Binance (metadatos completos: `orderId`, `tradeId`, `txId` blockchain, red y dirección) con la ingesta de **extractos anuales CSV / `.tar.gz`** (*Generar todos los extractos*) para cubrir el 100 % sin huecos históricos.
- **Cápsula del Tiempo Inmutable:** guarda los JSON crudos de la API y los CSV originales junto con un manifiesto criptográfico `SHA-256` en `data/boveda_cruda/`.
- **Motor Fiscal AEAT (FIFO Estricto):** cálculo con precisión decimal exacta (`Decimal`) por activo homogéneo, permutas cripto-cripto, comisiones en tercera moneda (`BNB`), rendimientos `Simple Earn / Staking / Launchpool / Airdrops` y conservación de **Lotes FIFO Vivos** tras retirar los fondos.
- **Doble Interfaz sobre un Único Núcleo:**
  - **CLI (`app/cli.py`)**: sincronización, importación, recálculo, verificación de bóveda y exportación masiva.
  - **Web UI Dark Mate QHD 32" (`http://localhost:8050`)**: explorador filtrable de operaciones, auditoría de cuadre de saldos y descarga de informes.

## Puesta en Marcha Rápida

```powershell
# 1. Instalar dependencias con uv (en carpetas de OneDrive usar UV_LINK_MODE=copy)
$env:UV_LINK_MODE="copy"
uv sync

# 2. Configurar credenciales Read-Only (opcional si usas solo CSV)
copy .env.example .env

# 3. Arrancar la interfaz Web (puerto 8050) con el lanzador (abre el navegador)
.\iniciar.bat
# o directamente con uv:
uv run python -m app.lanzador

# 4. O usar directamente la CLI
uv run python -m app.cli --help
```

## Pruebas (Matriz Dual Python 3.15 + 3.12)

```powershell
uv run --python 3.15 pytest -v
uv run --python 3.12 pytest -v
```
