# Especificación: Compactación de Pestañas, Informes AEAT Individuales y Unificación Visual

## 1. Contexto
Tras incorporar la pestaña de Entradas y Salidas, la aplicación necesita compactar su navegación y pantallas para operar con menos clics, distinguir inequívocamente botones de badges informativos, colorear el Libro Maestro por naturaleza operativa y permitir descargar cada informe AEAT por separado en HTML mejorado o CSV.

## 2. Criterios de Aceptación
1. **Panel Fiscal (`/`) unificado:** Sustituye la tabla de Actividad Reciente por la extracción API Read-Only, el recálculo FIFO, la subida visible de CSV complementario y la Bóveda SHA-256, eliminando la pestaña independiente de extracción y los botones redundantes (`Actualizar` / `Estado`).
2. **Libro Maestro (`/transacciones`):** Muestra 25 registros por defecto, coloca un paginador completo en la parte inferior y colorea semánticamente cada operación (Entradas, Salidas, Intercambios Binance, Ganancias Earn/Airdrops, Internos) con leyenda visible.
3. **Balance y Analítica (`/balance`):** Une Balance Mensual e Informe Visual en una única vista con filtros compartidos.
4. **Informes AEAT (`/informes`):** Renombra "Informes Summ" a "Informes AEAT", presenta los 10 informes en lista vertical de una línea por informe con botones individuales de descarga en HTML (diseño mejorado imprimible) y CSV, además del paquete completo.
5. **Coherencia Visual:** Unificación de tokens cromáticos (`#7DD9A5`, `#FF9292`, `#8AB4F8`, `#F2CC7D`) y diferenciación estricta entre botones clicables y badges pasivos.
