# BinanceX — Bóveda Documental y Motor Fiscal AEAT (FIFO)

Herramienta local y soberana para extraer, conciliar, auditar y custodiar el 100 % del historial de una cuenta de Binance en tu propio equipo, generando la documentación contable y fiscal bajo normativa **AEAT (FIFO en EUR)**.

> **Privacidad por diseño:** BinanceX se ejecuta al 100 % en tu ordenador (`http://127.0.0.1:8050`). Tus claves API de solo lectura, extractos CSV, base de datos SQLite y ficheros de Datos Personales nunca salen de tu equipo. El repositorio y la release se distribuyen completamente limpios de datos.

---

## Características Principales

- **Doble Blindaje (API + CSV):** combina la extracción por **API Read-Only** de Binance (metadatos completos: `orderId`, `tradeId`, `txId` blockchain, red y dirección) con la ingesta de **extractos anuales CSV / `.zip` / `.tar.gz`** (*Generar todos los extractos*) para cubrir años antiguos y pares deslistados.
- **Cápsula del Tiempo Inmutable:** archiva los JSON crudos de la API, extractos CSV y el Excel de Datos Personales junto con su huella criptográfica `SHA-256` en `data/boveda_cruda/`.
- **Motor Fiscal AEAT (FIFO Estricto):** cálculo con precisión decimal exacta (`Decimal`) por activo homogéneo, permutas cripto-cripto, comisiones en tercera moneda (`BNB`), rendimientos `Simple Earn / Staking / Launchpool / Airdrops` y conservación de **Lotes FIFO Vivos** tras retirar los fondos.
- **Interfaz Web Dark Mate (`http://127.0.0.1:8050`):**
  - **Panel Fiscal:** flujo guiado en 3 pasos (API Read-Only, CSV opcional y recálculo FIFO) + Bóveda SHA-256.
  - **Libro Maestro:** explorador filtrable con clasificación fiscal y alternancia de traspasos propios.
  - **Entradas y Salidas:** trazabilidad Fiat/On-Chain/Off-Chain con exploradores blockchain y notas manuales.
  - **Balance y Analítica:** evolución mensual, resultados FIFO, saldos actuales y movimientos Fiat en EUR.
  - **Informes AEAT:** 10 informes descargables en Excel (`.xlsx`), CSV (`.zip` o individuales) y HTML imprimible.
  - **Auditoría y Lotes:** integridad SQLite WAL, bóveda SHA-256, comparativa de saldos, lotes vivos y huecos FIFO.
  - **Datos Personales:** visor e informe simplificado para el fichero Excel de Datos Personales de Binance.
  - **Modo Privacidad:** botón en cabecera para difuminar saldos, direcciones y datos sensibles al instante.
- **CLI integrada (`app/cli.py`):** sincronización, importación, recálculo, verificación de bóveda y exportación masiva desde terminal.

---

## Instalación en Windows

### Opción 1: Descarga rápida desde Releases (Recomendada)

1. **Instalar `uv` (gestor de entornos Python ultrarrápido):**
   Abre **PowerShell** y ejecuta uno de estos dos comandos (solo la primera vez; `uv` descarga automáticamente Python 3.12+ si no lo tienes instalado):

   ```powershell
   winget install --id=astral-sh.uv -e
   ```

   *(Alternativa sin `winget`)*:
   ```powershell
   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
   ```

   Cierra y vuelve a abrir la terminal tras instalar `uv`.

2. **Descargar y descomprimir BinanceX:**
   - Ve a la sección [**Releases**](https://github.com/milio3/binancex/releases) y descarga `binancex-v1.0.0-windows.zip`.
   - Descomprime el archivo en una carpeta local (por ejemplo, `C:\BinanceX`).

3. **Arrancar la aplicación:**
   - Haz **doble clic en `iniciar.bat`** dentro de la carpeta descomprimida.
   - La primera ejecución creará el entorno virtual automáticamente, generará tu archivo `.env` local a partir de `.env.example` y abrirá tu navegador en **`http://127.0.0.1:8050`**.

4. **Cargar tus datos de Binance:**
   - **Vía API Read-Only:** pulsa el botón **Claves API** en el Panel Fiscal para guardar tu `BINANCE_API_KEY` y `BINANCE_API_SECRET` (solo permisos de lectura, sin trading ni retiros) directamente en tu `.env` local.
   - **Vía CSV (opcional o complementaria):** sube tus extractos de Binance (`.csv`, `.zip` o `.tar.gz`) desde el Paso 2 del Panel Fiscal.
   - Pulsa **Recalcular Libro Maestro y FIFO** (Paso 3) y explora tus informes.

---

### Opción 2: Instalación desde código fuente (Git)

Requisitos: **Windows 10/11**, **Git** y **`uv`** (o Python 3.12+).

```powershell
# 1. Clonar el repositorio
git clone https://github.com/milio3/binancex.git
cd binancex

# 2. Instalar dependencias (si trabajas dentro de OneDrive, UV_LINK_MODE=copy evita errores de hardlinks)
$env:UV_LINK_MODE = "copy"
uv sync

# 3. Preparar configuración local (opcional; el lanzador lo crea automáticamente si no existe)
copy .env.example .env

# 4. Iniciar la interfaz Web (abre automáticamente http://127.0.0.1:8050)
.\iniciar.bat
```

También puedes arrancar la aplicación manualmente o usar la CLI:

```powershell
# Interfaz Web
uv run python -m app.lanzador

# Comandos de línea de órdenes (CLI)
uv run python -m app.cli --help
```

### Opción 3: Sin `uv` (usando Python 3.12+ estándar y `venv`)

Si prefieres no instalar `uv` y ya tienes Python 3.12 o superior instalado en Windows:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
python -m app.lanzador
```

---

## Pruebas Automatizadas (Matriz Dual Python 3.15 + 3.12)

Todas las pruebas se ejecutan sobre bases de datos SQLite efímeras completamente aisladas:

```powershell
uv run --python 3.15 pytest -v
uv run --python 3.12 pytest -v
```

---

## Estructura del Proyecto

```text
binancex/
├── app/
│   ├── core/          # Configuración tipada (.env), versión y conexión SQLite WAL
│   ├── models/        # Modelos SQLAlchemy (bóveda, transacciones, lotes FIFO)
│   ├── schemas/       # Esquemas Pydantic de entrada y salida
│   ├── services/      # Cliente API Binance, importador CSV, cotizador EUR, FIFO y exportadores
│   ├── api/v1/        # Endpoints REST y fragmentos HTMX
│   ├── web/           # Vistas Jinja2, CSS dark mate y rutas HTML
│   ├── cli.py         # Interfaz de línea de órdenes
│   └── lanzador.py    # Arranque local con apertura automática del navegador
├── tests/             # Suite de pruebas unitarias e integración aisladas
├── iniciar.bat        # Lanzador directo con doble clic en Windows
├── .env.example       # Plantilla limpia de variables de entorno
├── pyproject.toml     # Definición del proyecto y dependencias (v1.0.0)
└── requirements.txt   # Dependencias fijadas para Docker / instalación estándar
```
