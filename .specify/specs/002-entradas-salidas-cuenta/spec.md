# Especificación Funcional: Pestaña de Entradas y Salidas de la Cuenta Binance

## 1. Contexto e Historia de Usuario

**Como** titular de una cuenta de Binance residente en España que prepara el cierre operativo de la cuenta y necesita trazabilidad completa de capital entrante y saliente,  
**quiero** disponer de una pestaña específica de **Entradas y Salidas** donde consultar de forma estructurada, por un lado, todo lo que ha entrado a mi cuenta (cargas de dinero fiat, compras directas con tarjeta/SEPA, depósitos cripto y opcionalmente airdrops/Earn) y, por otro, todo lo que ha salido (retiros fiat, ventas a banco/tarjeta y retiros cripto a otras cuentas o blockchains),  
**para** auditar fácilmente el flujo real de fondos, verificar direcciones de origen y destino, redes blockchain, identificadores de transacción (TxID), comisiones y contravalor en EUR, así como exportarlo en CSV o Excel.

El usuario opera en estación de trabajo con **monitor QHD de 32" (2560 × 1440)** a 70–90 cm de distancia y requiere máxima ergonomía visual (modo oscuro mate antirreflejos, texto mínimo de 15 px, números tabulares y cero fatiga visual).

**Foco Principal:** Los KPIs comparativos de flujos arriba y la tabla estructurada con sub-pestañas alternables (`Todas`, `Entradas`, `Salidas`) dominan el ancho completo de la pantalla.

---

## 2. Criterios de Aceptación

### CA-01 — Sub-pestañas Alternables y KPIs Comparativos
- **Dado** que el usuario accede a la nueva pestaña `Entradas y Salidas` desde la navegación principal,
- **Cuando** se carga la vista o alterna entre las sub-pestañas `Todas`, `Entradas` y `Salidas`,
- **Entonces** se muestran 4 tarjetas KPI superiores comparando el capital total entrante en EUR, el capital total saliente en EUR, el flujo neto (entradas menos salidas), las comisiones acumuladas y el desglose de operaciones Fiat frente a Cripto, actualizándose según los filtros activos sin recargar toda la página.

### CA-02 — Alcance por Defecto y Filtro Opcional de Airdrops/Earn
- **Dado** que la cuenta contiene miles de apuntes internos o intereses pasivos diarios,
- **Cuando** el usuario abre la pestaña por defecto,
- **Entonces** se muestran únicamente los **movimientos externos reales** de entrada y salida (depósitos Fiat SEPA/transferencia, compras directas con Fiat externo excluyendo `Cash Balance`, depósitos cripto, retiros Fiat, ventas directas a Fiat externo y retiros cripto),
- **Y** existe un filtro explícito para incluir opcionalmente `Airdrops / Distribuciones` o `Airdrops y Simple Earn / Rebates`.

### CA-03 — Estructura Completa de Datos de Red, Direcciones y Comisiones
- **Dado** cualquier movimiento de entrada o salida en el historial,
- **Cuando** se muestra en la tabla o se exporta,
- **Entonces** incluye de forma clara y estructurada:
  1. Fecha y hora en `Europe/Madrid`.
  2. Sentido (`ENTRADA` o `SALIDA`), tipo de canal (`Fiat`, `Cripto On-Chain`, `Cripto Off-Chain`, `Airdrop/Earn`) y categoría de Binance.
  3. Moneda/token y cantidad exacta (hasta decimales completos sin pérdida de precisión).
  4. Comisión (`moneda_comision` + `cantidad_comision` y su equivalente en EUR).
  5. Valoración en EUR de la operación.
  6. Red blockchain (o canal SEPA / Tarjeta / Off-Chain) y Memo/Tag si aplica.
  7. Dirección de origen (salida) y dirección de destino (entrada), aprovechando tanto `direccion_destino` como los metadatos crudos de la API (`info` en retiros, `sourceAddress` si existe en depósitos, `addressTag`, `transferType`).
  8. Hash/TxID blockchain o Referencia de orden (`Order ID`).

### CA-04 — Exploradores Blockchain y Copia Rápida al Portapapeles
- **Dado** una dirección blockchain o un `TxID` on-chain en la tabla,
- **Cuando** el usuario lo visualiza,
- **Entonces** dispone de un botón accesible para copiar el valor completo al portapapeles con confirmación visual inmediata (`Copiado`),
- **Y** si la red dispone de explorador público conocido (`ETH`, `BSC`, `TRX`, `BTC`, `MATIC`/`POL`, `ADA`, `XRP`, `XLM`, `TON`, `HBAR`, `ROSE`, `CHZ`/`CHZ2`, `ARB`, `OP`, `SOL`, `AVAX`, `LTC`, `DOGE`, `IOTA`, etc.) y la transferencia no es off-chain, se muestra un enlace externo seguro (`rel="noopener noreferrer"`) al explorador para la transacción y/o dirección.

### CA-05 — Exportación Directa (CSV y Excel .xlsx)
- **Dado** el conjunto filtrado de Entradas y Salidas,
- **Cuando** el usuario pulsa `Exportar CSV` o `Exportar Excel (.xlsx)`,
- **Entonces** se descarga un fichero con las columnas estructuradas completas respetando los filtros activos (sentido, año, alcance, canal, moneda, red y búsqueda de texto).

### CA-06 — Ergonomía Visual Dark Mate QHD 32" (WCAG 2.2 AA)
- **Dado** el diseño de la nueva vista y sus fragmentos HTMX,
- **Cuando** se renderizan en navegador,
- **Entonces** ningún texto legible es inferior a `15 px`, las filas tienen altura mínima de `48 px`, botones/inputs alcanzan `44–48 px`, no se usa negro puro ni emojis, todos los números/fechas usan `tabular-nums`, se incluyen iconos SVG y Alpine.js se limita a estado local sin llamadas `fetch`/`axios`.

---

## 3. Límites y Casos Borde
- **Operaciones exclusivamente desde CSV (`SOLO_CSV`):** No disponen de `address`, `network` ni `txId` de API; la interfaz debe mostrar con claridad `No disponible en CSV` o el método deducido (`SEPA` / `Observación`) sin fallos ni valores `None`.
- **Transferencias internas de Binance (`Off-chain transfer` / `transferType == 1`):** Deben identificarse explícitamente como canal `Off-Chain Binance` y no generar enlaces rotos a exploradores blockchain públicos.
- **Dirección de origen en depósitos cripto:** La API estándar de Binance (`/sapi/v1/capital/deposit/hisrec`) normalmente solo facilita la dirección de depósito en Binance (`address`) y rara vez `sourceAddress`. Cuando no exista `sourceAddress`, se indicará `Externa (no facilitada por API)` manteniendo disponible el enlace al explorador del `TxID` para consultar el remitente on-chain.
- **Estado vacío y errores:** Si no hay registros para los filtros elegidos, mostrar un estado vacío sereno con icono SVG y acción para limpiar filtros o ir a sincronización.
