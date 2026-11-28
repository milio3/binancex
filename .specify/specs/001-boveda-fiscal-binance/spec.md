# Especificación Funcional: BinanceX — Bóveda Documental y Motor Fiscal AEAT (FIFO)

## 1. Contexto e Historia de Usuario

**Como** titular de una cuenta de Binance residente en España afectado por el cierre definitivo de cuentas el **31 de diciembre de 2026** (normativa europea MiCA),  
**quiero** extraer, consolidar, auditar y custodiar localmente el 100 % de mi historial operativo (~11.657+ transacciones entre Spot, Convert, Depósitos/Retiros Fiat y Cripto, Simple Earn/Staking/Launchpool/Airdrops y conversiones de polvo a BNB con sus comisiones),  
**para** no perder ninguna prueba documental tras el cierre de la cuenta y disponer de los mismos informes contables y fiscales AEAT (FIFO en EUR) que ofrece Summ, sin pagar licencias anuales recurrentes y manteniendo el control absoluto de mis datos en local.

Además, el usuario opera en estación de trabajo con **monitor QHD de 32" (2560 × 1440)** a 70–90 cm de distancia y requiere máxima ergonomía visual (modo oscuro mate antirreflejos, texto mínimo de 15 px, números tabulares y cero fatiga visual), así como automatización completa por **CLI** compartiendo un único núcleo de negocio.

---

## 2. Criterios de Aceptación

### CA-01 — Doble Blindaje Documental (API Read-Only + CSV Anuales)
- **Dado** que el usuario dispone de claves API de Binance de solo lectura y/o archivos de extracto anual (*"Generar todos los extractos"*) en formato `.tar.gz`, `.zip` o `.csv`,
- **Cuando** ejecuta la sincronización API o la ingesta de archivos (desde CLI o Web UI),
- **Entonces** toda respuesta JSON cruda de la API y todo archivo original subido se archivan intactos en la bóveda local (`data/boveda_cruda/`) junto con su hash criptográfico `SHA-256` en un manifiesto verificable fechado en `Europe/Madrid`.

### CA-02 — Conciliación Determinista sin Duplicados
- **Dado** que una misma operación (compra/venta Spot, depósito/retiro, conversión o recompensa Earn) puede llegar simultáneamente por API REST y por el Libro Mayor CSV,
- **Cuando** se ejecuta el motor de reconciliación,
- **Entonces** el sistema empareja ambos orígenes enriqueciendo cada operación con `order_id`, `trade_id`, `tx_id_blockchain`, `red_blockchain`, `direccion_destino` y desglose exacto de comisiones, sin generar apuntes duplicados y etiquetando el origen (`CONCILIADO_API_CSV`, `SOLO_API`, `SOLO_CSV`).

### CA-03 — Precisión Decimal Exacta y Valoración Histórica en EUR
- **Dado** cualquier movimiento cripto o comisión expresada hasta 18 decimales,
- **Cuando** se almacena, valora en EUR y procesa contablemente,
- **Entonces** todos los cálculos se realizan con aritmética decimal exacta (`Decimal`, nunca `float` binario), obteniendo el tipo de cambio histórico en EUR (pata directa EUR, triangulación Binance Klines EUR/USDT/BTC o respaldo BCE) con caché local persistente.

### CA-04 — Motor Fiscal AEAT (FIFO Estricto en EUR)
- **Dado** el libro maestro unificado ordenado cronológicamente por fecha UTC,
- **Cuando** se ejecuta el cálculo fiscal AEAT,
- **Entonces**:
  1. Cada activo cripto mantiene su propia cola FIFO independiente (disposición obligatoria de los lotes más antiguos).
  2. Las ventas contra fiat y las permutas cripto-cripto generan eventos de ganancia o pérdida patrimonial en la Base del Ahorro en EUR.
  3. Las comisiones pagadas en tercera moneda (ej. `BNB`) consumen su propio lote FIFO y ajustan adecuadamente el valor de adquisición o transmisión de la operación principal.
  4. Los rendimientos de Simple Earn, Staking, Launchpool, BNB Vault y Airdrops se contabilizan como ingresos por su valor de mercado en EUR al recibirlos y generan simultáneamente un lote FIFO con dicho coste para evitar doble tributación futura.
  5. Los retiros cripto marcados como traspaso a cartera propia conservan vivos sus lotes FIFO de origen (descontando únicamente la comisión de red) para mantener trazabilidad post-Binance.

### CA-05 — Suite Completa de 10 Informes y Auditoría de Cuadre
- **Dado** el cálculo fiscal y contable completado,
- **Cuando** el usuario solicita la exportación (por año fiscal o histórico completo, desde CLI o Web UI),
- **Entonces** se generan en `.xlsx` multi-hoja formateado, `.csv` UTF-8 y resumen `.html` imprimible los 10 informes equivalentes a Summ, incluyendo una hoja de auditoría matemática que contrasta `∑ movimientos` frente al snapshot real de la cuenta.

### CA-06 — Ergonomía Visual Dark Mate QHD 32"
- **Dado** que el usuario accede a la interfaz web en monitor QHD de 32",
- **Cuando** navega por cualquiera de las vistas,
- **Entonces** ningún texto legible tiene un tamaño inferior a 15 px, no existe negro puro (`#000000`) ni colores neón, las filas de tabla tienen al menos 48 px de altura, los botones e inputs tienen 44–48 px de altura, las cifras usan `tabular-nums` y toda comunicación asíncrona de UI recae en HTMX (cero `fetch`/`axios` en Alpine.js).

---

## 3. Límites y Casos Borde
- **Límites de ventana y peso de la API de Binance:** Bloques de 30 o 90 días según endpoint, lectura de cabecera `X-MBX-USED-WEIGHT-1M`, pausas preventivas, reintentos con *exponential backoff* y guardado de cursores para reanudar tras caídas de red.
- **Pares deslistados o antiguos (ej. `BUSD`):** Cuando la API `myTrades` no devuelva histórico o no exista vela directa EUR, el sistema cae limpiamente al Libro Mayor CSV y a triangulación histórica / tipo BCE sin abortar el cálculo.
- **Múltiples filas por operación en CSV:** Trades Spot divididos en 3+ filas (`Transaction Buy` + `Transaction Spend` + `Transaction Fee`) o conversiones de polvo (`Small Assets Exchange BNB` con N monedas en el mismo segundo) deben agruparse determinísticamente.
- **Saldos residuales negativos por redondeo o polvo previo:** Si un consumo FIFO supera ligeramente el saldo disponible por falta de histórico muy antiguo, se registra advertencia auditable explícita (`hueco_fifo`) en lugar de fallar silenciosamente.
