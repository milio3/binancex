"""Servicio de valoración histórica en EUR con caché SQLite, precarga 1h en bloque y BCE."""

from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import obtener_configuracion
from app.models.fiscal import CotizacionHistoricaEur
from app.models.transacciones import TransaccionUnificada
from app.services.cliente_binance import ClienteBinance, ErrorApiBinance

STABLECOINS_USD = {"USDT", "USDC", "BUSD", "FDUSD", "TUSD", "USDP", "DAI"}
TIPOS_PRECIO_HORARIO = {"INGRESO_EARN", "INGRESO_AIRDROP", "REEMBOLSO_FEE"}
HORA_MS = 3_600_000


def _minuto_clave(fecha_utc: datetime) -> str:
    return fecha_utc.strftime("%Y-%m-%d %H:%M")


def _hora_clave(fecha_utc: datetime) -> str:
    return fecha_utc.strftime("%Y-%m-%d %H:00")


def _hora_open_ms(fecha_utc: datetime) -> int:
    return int(fecha_utc.replace(minute=0, second=0, microsecond=0, tzinfo=UTC).timestamp() * 1000)


def _agrupar_ventanas_horarias(horas_ms: list[int], max_velas: int = 1000) -> list[tuple[int, int]]:
    """Agrupa timestamps horarios en ventanas contiguas de hasta max_velas horas."""
    ordenadas = sorted(set(horas_ms))
    if not ordenadas:
        return []
    ventanas: list[tuple[int, int]] = []
    inicio = ordenadas[0]
    fin = ordenadas[0]
    limite_span = max_velas * HORA_MS
    for ts in ordenadas[1:]:
        if ts - inicio < limite_span:
            fin = ts
        else:
            ventanas.append((inicio, fin))
            inicio = ts
            fin = ts
    ventanas.append((inicio, fin))
    return ventanas


def _precio_vela_medio(klines: list[list[object]]) -> Decimal | None:
    if not klines:
        return None
    vela = klines[0]
    apertura = Decimal(str(vela[1]))
    cierre = Decimal(str(vela[4]))
    return (apertura + cierre) / Decimal("2")


class CotizadorEur:
    """Resuelve y cachea precios históricos en EUR para activos y comisiones."""

    def __init__(
        self,
        db: Session,
        cliente_binance: ClienteBinance | None = None,
        permitir_red: bool = True,
        bce_transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.db = db
        self.cliente = cliente_binance
        self.permitir_red = permitir_red
        self._bce_transport = bce_transport
        self._cache_memoria: dict[tuple[str, str], tuple[Decimal, str]] = {}
        self._sin_cotizacion_cache: set[tuple[str, str]] = set()
        self._simbolos_validos: set[str] | None = None
        self._simbolos_invalidos: set[str] = set()
        self._cache_klines_1h: dict[tuple[str, int], Decimal] = {}
        self._horas_1h_consultadas: set[tuple[str, int]] = set()
        self._cache_bce_dia: dict[str, Decimal | None] = {}
        self.consultas_red: int = 0
        self.aciertos_cache: int = 0
        self._nuevos_cache: int = 0
        self._cargar_cache_bd()

    def _cargar_cache_bd(self) -> None:
        filas = self.db.scalars(select(CotizacionHistoricaEur)).all()
        for f in filas:
            self._cache_memoria[(f.moneda, f.minuto_utc)] = (f.precio_eur, f.fuente)

    def cargar_catalogo_simbolos(self) -> None:
        """Descarga el catálogo exchangeInfo una sola vez para omitir pares inexistentes."""
        if not self.permitir_red or self.cliente is None or self._simbolos_validos is not None:
            return
        try:
            datos = self.cliente.obtener_exchange_info()
        except ErrorApiBinance:
            return
        symbols = datos.get("symbols")
        if isinstance(symbols, list) and symbols:
            self._simbolos_validos = {
                str(s["symbol"]).upper()
                for s in symbols
                if isinstance(s, dict) and s.get("symbol")
            }

    def simbolo_disponible(self, simbolo: str) -> bool:
        """Indica si un par existe según exchangeInfo o errores -1121 previos."""
        sim = simbolo.upper()
        if sim in self._simbolos_invalidos:
            return False
        if self._simbolos_validos is not None:
            return sim in self._simbolos_validos
        return True

    def guardar_en_cache(
        self,
        moneda: str,
        fecha_utc: datetime,
        precio_eur: Decimal,
        fuente: str,
        clave_tiempo: str | None = None,
    ) -> None:
        mon = moneda.upper()
        min_str = clave_tiempo or _minuto_clave(fecha_utc)
        if (mon, min_str) in self._cache_memoria:
            return
        fuente_limpia = fuente[:64]
        self._cache_memoria[(mon, min_str)] = (precio_eur, fuente_limpia)
        self._nuevos_cache += 1
        existente = self.db.scalar(
            select(CotizacionHistoricaEur).where(
                CotizacionHistoricaEur.moneda == mon,
                CotizacionHistoricaEur.minuto_utc == min_str,
            )
        )
        if existente is None:
            self.db.add(
                CotizacionHistoricaEur(
                    moneda=mon,
                    minuto_utc=min_str,
                    precio_eur=precio_eur,
                    fuente=fuente_limpia,
                )
            )

    def _consultar_kline_precio(
        self,
        simbolo: str,
        fecha_utc: datetime,
        intervalos: list[tuple[str, int]] | None = None,
    ) -> Decimal | None:
        if not self.permitir_red or self.cliente is None or not self.simbolo_disponible(simbolo):
            return None
        ts_ms = int(fecha_utc.replace(tzinfo=UTC).timestamp() * 1000)
        lista_intervalos = intervalos or [("1m", 120_000), ("1h", 3_600_000), ("1d", 86_400_000)]
        for intervalo, margen_ms in lista_intervalos:
            try:
                self.consultas_red += 1
                velas = self.cliente.obtener_klines(
                    simbolo=simbolo,
                    intervalo=intervalo,
                    start_time_ms=ts_ms - margen_ms,
                    end_time_ms=ts_ms + margen_ms,
                    limit=3,
                )
                precio = _precio_vela_medio(velas)
                if precio is not None and precio > 0:
                    return precio
            except ErrorApiBinance as exc:
                if exc.codigo_binance == -1121:
                    self._simbolos_invalidos.add(simbolo.upper())
                    break
                continue
        return None

    def _consultar_eur_usd_bce(self, fecha_utc: datetime) -> Decimal | None:
        """Consulta tipo oficial EUR por 1 USD histórico vía Frankfurter (BCE) cacheado por día."""
        if not self.permitir_red and self._bce_transport is None:
            return None
        fecha_str = fecha_utc.strftime("%Y-%m-%d")
        if fecha_str in self._cache_bce_dia:
            return self._cache_bce_dia[fecha_str]

        cfg = obtener_configuracion()
        try:
            self.consultas_red += 1
            with httpx.Client(
                timeout=cfg.HTTP_TIMEOUT_SECONDS,
                transport=self._bce_transport,
                follow_redirects=True,
            ) as http:
                resp = http.get(
                    f"https://api.frankfurter.app/{fecha_str}",
                    params={"from": "USD", "to": "EUR"},
                )
                if resp.status_code == 200:
                    tasa = resp.json().get("rates", {}).get("EUR")
                    if tasa is not None:
                        tasa_dec = Decimal(str(tasa))
                        self._cache_bce_dia[fecha_str] = tasa_dec
                        return tasa_dec
        except (httpx.HTTPError, ValueError, InvalidOperation):
            self._cache_bce_dia[fecha_str] = None
            return None
        self._cache_bce_dia[fecha_str] = None
        return None

    def _descargar_bloques_1h(
        self,
        simbolo: str,
        horas_ms: list[int],
        on_bloque: Callable[[str], None] | None = None,
    ) -> set[int]:
        """Descarga velas 1h en bloques de hasta 1000 horas por petición."""
        sim = simbolo.upper()
        if not self.permitir_red or self.cliente is None or not self.simbolo_disponible(sim) or not horas_ms:
            return set()

        horas_unicas = sorted(set(horas_ms))
        ventanas = _agrupar_ventanas_horarias(horas_unicas, max_velas=1000)
        for inicio, fin in ventanas:
            try:
                self.consultas_red += 1
                velas = self.cliente.obtener_klines(
                    simbolo=sim,
                    intervalo="1h",
                    start_time_ms=inicio,
                    end_time_ms=fin + HORA_MS - 1,
                    limit=1000,
                )
                for vela in velas:
                    open_ms_trunc = (int(vela[0]) // HORA_MS) * HORA_MS
                    apertura = Decimal(str(vela[1]))
                    cierre = Decimal(str(vela[4]))
                    precio = (apertura + cierre) / Decimal("2")
                    if precio > 0:
                        self._cache_klines_1h[(sim, open_ms_trunc)] = precio
                for h in horas_unicas:
                    if inicio <= h <= fin:
                        self._horas_1h_consultadas.add((sim, h))
            except ErrorApiBinance as exc:
                if exc.codigo_binance == -1121:
                    self._simbolos_invalidos.add(sim)
                    if on_bloque is not None:
                        on_bloque(sim)
                    break
            if on_bloque is not None:
                on_bloque(sim)

        return {h for h in horas_unicas if (sim, h) in self._cache_klines_1h}

    def precargar_velas_horarias(
        self,
        transacciones: list[TransaccionUnificada],
        progreso_callback: Callable[[int, int, str], None] | None = None,
    ) -> bool:
        """Precarga en bloque velas 1h para ingresos pasivos y reembolsos antes de valorar."""
        if not self.permitir_red or self.cliente is None:
            return False

        horas_por_moneda: dict[str, set[int]] = defaultdict(set)

        def _registrar(moneda: str | None, fecha: datetime) -> None:
            if not moneda:
                return
            mon = moneda.upper()
            if mon == "EUR":
                return
            if (mon, _minuto_clave(fecha)) in self._cache_memoria or (mon, _hora_clave(fecha)) in self._cache_memoria:
                return
            horas_por_moneda[mon].add(_hora_open_ms(fecha))

        for tx in transacciones:
            if tx.tipo_evento not in TIPOS_PRECIO_HORARIO:
                continue
            tiene_pata_eur = (
                (tx.moneda_salida == "EUR" and tx.cantidad_salida is not None)
                or (tx.moneda_entrada == "EUR" and tx.cantidad_entrada is not None)
            )
            if not tiene_pata_eur:
                if tx.moneda_entrada and tx.cantidad_entrada and tx.cantidad_entrada > 0:
                    _registrar(tx.moneda_entrada, tx.fecha_utc)
                elif tx.moneda_salida and tx.cantidad_salida and tx.cantidad_salida > 0:
                    _registrar(tx.moneda_salida, tx.fecha_utc)
            if (
                tx.moneda_comision
                and tx.cantidad_comision
                and tx.cantidad_comision > 0
                and tx.moneda_comision not in {"EUR", tx.moneda_entrada, tx.moneda_salida}
            ):
                _registrar(tx.moneda_comision, tx.fecha_utc)

        pendientes = {m: set(hs) for m, hs in horas_por_moneda.items() if len(hs) >= 2}
        if not pendientes:
            return False

        bloques_estimados = sum(
            len(_agrupar_ventanas_horarias(list(hs), max_velas=1000))
            for hs in pendientes.values()
        )
        bloques_hechos = 0

        def _on_bloque(simbolo: str) -> None:
            nonlocal bloques_hechos
            bloques_hechos += 1
            if progreso_callback is not None:
                total_est = max(bloques_estimados, bloques_hechos, 1)
                avance = min(700, int(700 * bloques_hechos / total_est))
                progreso_callback(
                    avance,
                    1000,
                    f"Descargando histórico 1h ({simbolo}) · Caché: {self.aciertos_cache} · Red: {self.consultas_red}",
                )

        if progreso_callback is not None:
            progreso_callback(
                10,
                1000,
                f"Precargando velas 1h en bloque ({len(pendientes)} activos) · Red: {self.consultas_red}",
            )

        horas_eurusdt: set[int] = set()
        horas_btc: set[int] = set()
        no_stables = sorted(m for m in pendientes if m not in STABLECOINS_USD)

        # Pasada 1: pares directos {MON}EUR
        for mon in no_stables:
            sim = f"{mon}EUR"
            if pendientes[mon] and self.simbolo_disponible(sim):
                cubiertas = self._descargar_bloques_1h(sim, list(pendientes[mon]), on_bloque=_on_bloque)
                pendientes[mon] -= cubiertas

        # Pasada 2: triangulación {MON}USDT
        for mon in no_stables:
            sim = f"{mon}USDT"
            if pendientes[mon] and self.simbolo_disponible(sim):
                cubiertas = self._descargar_bloques_1h(sim, list(pendientes[mon]), on_bloque=_on_bloque)
                horas_eurusdt.update(cubiertas)
                pendientes[mon] -= cubiertas

        # Pasada 3: triangulación {MON}BTC
        for mon in no_stables:
            if mon == "BTC":
                continue
            sim = f"{mon}BTC"
            if pendientes[mon] and self.simbolo_disponible(sim):
                cubiertas = self._descargar_bloques_1h(sim, list(pendientes[mon]), on_bloque=_on_bloque)
                horas_btc.update(cubiertas)
                pendientes[mon] -= cubiertas

        # Pasada 4: anclas BTC y EURUSDT
        if horas_btc:
            cub_btceur = (
                self._descargar_bloques_1h("BTCEUR", list(horas_btc), on_bloque=_on_bloque)
                if self.simbolo_disponible("BTCEUR")
                else set()
            )
            faltan_btc = horas_btc - cub_btceur
            if faltan_btc and self.simbolo_disponible("BTCUSDT"):
                cub_btcusdt = self._descargar_bloques_1h("BTCUSDT", list(faltan_btc), on_bloque=_on_bloque)
                horas_eurusdt.update(cub_btcusdt)

        for mon in pendientes:
            if mon in STABLECOINS_USD:
                horas_eurusdt.update(pendientes[mon])

        if len(horas_eurusdt) >= 2 and self.simbolo_disponible("EURUSDT"):
            self._descargar_bloques_1h("EURUSDT", list(horas_eurusdt), on_bloque=_on_bloque)

        if progreso_callback is not None:
            progreso_callback(
                700,
                1000,
                f"Precarga 1h completada · Caché: {self.aciertos_cache} · Red: {self.consultas_red}",
            )
        return True

    def _obtener_precio_par(self, simbolo: str, fecha_utc: datetime, resolucion: str) -> Decimal | None:
        sim = simbolo.upper()
        if resolucion == "1h":
            h_ms = _hora_open_ms(fecha_utc)
            if (sim, h_ms) in self._cache_klines_1h:
                return self._cache_klines_1h[(sim, h_ms)]
            if (sim, h_ms) in self._horas_1h_consultadas:
                return None
            return self._consultar_kline_precio(
                sim,
                fecha_utc,
                intervalos=[("1h", 3_600_000), ("1d", 86_400_000)],
            )
        return self._consultar_kline_precio(sim, fecha_utc)

    def obtener_precio_eur(
        self,
        moneda: str,
        fecha_utc: datetime,
        resolucion: str = "1m",
    ) -> tuple[Decimal | None, str]:
        """Obtiene (precio_eur, fuente) priorizando caché, stablecoins, directo EUR, triangulación y BCE."""
        mon = moneda.upper()
        if mon == "EUR":
            return Decimal("1"), "FIAT_EUR"

        min_str = _minuto_clave(fecha_utc)
        if (mon, min_str) in self._cache_memoria:
            self.aciertos_cache += 1
            return self._cache_memoria[(mon, min_str)]

        hora_str = _hora_clave(fecha_utc)
        if resolucion == "1h" and (mon, hora_str) in self._cache_memoria:
            self.aciertos_cache += 1
            return self._cache_memoria[(mon, hora_str)]

        clave_destino = hora_str if resolucion == "1h" else min_str
        sufijo = "_1H" if resolucion == "1h" else ""

        if (mon, clave_destino) in self._sin_cotizacion_cache:
            return None, "SIN_COTIZACION"

        # 1. Stablecoins USD primero (evita consultar pares inexistentes como USDTEUR)
        if mon in STABLECOINS_USD:
            eur_usdt = self._obtener_precio_par("EURUSDT", fecha_utc, resolucion)
            if eur_usdt and eur_usdt > 0:
                precio_eur = Decimal("1") / eur_usdt
                fuente = f"BINANCE_EURUSDT_INV{sufijo}"
                self.guardar_en_cache(mon, fecha_utc, precio_eur, fuente, clave_tiempo=clave_destino)
                if mon != "USDT":
                    self.guardar_en_cache("USDT", fecha_utc, precio_eur, fuente, clave_tiempo=clave_destino)
                return precio_eur, fuente
            tasa_bce = self._consultar_eur_usd_bce(fecha_utc)
            if tasa_bce and tasa_bce > 0:
                self.guardar_en_cache(mon, fecha_utc, tasa_bce, "BCE_USD_EUR", clave_tiempo=clave_destino)
                return tasa_bce, "BCE_USD_EUR"
        else:
            # 2. Par directo {MON}EUR
            directo = self._obtener_precio_par(f"{mon}EUR", fecha_utc, resolucion)
            if directo is not None:
                fuente = f"BINANCE_{mon}EUR{sufijo}"
                self.guardar_en_cache(mon, fecha_utc, directo, fuente, clave_tiempo=clave_destino)
                return directo, fuente

            # 3. Triangulación vía USDT
            en_usdt = self._obtener_precio_par(f"{mon}USDT", fecha_utc, resolucion)
            if en_usdt is not None:
                precio_usdt_eur, fuente_usd = self.obtener_precio_eur("USDT", fecha_utc, resolucion=resolucion)
                if precio_usdt_eur is not None:
                    precio_eur = en_usdt * precio_usdt_eur
                    fuente = f"TRIANGULADO_{mon}USDT_{fuente_usd}"[:64]
                    self.guardar_en_cache(mon, fecha_utc, precio_eur, fuente, clave_tiempo=clave_destino)
                    return precio_eur, fuente

            # 4. Triangulación vía BTC
            if mon != "BTC":
                en_btc = self._obtener_precio_par(f"{mon}BTC", fecha_utc, resolucion)
                if en_btc is not None:
                    precio_btc_eur, fuente_btc = self.obtener_precio_eur("BTC", fecha_utc, resolucion=resolucion)
                    if precio_btc_eur is not None:
                        precio_eur = en_btc * precio_btc_eur
                        fuente = f"TRIANGULADO_{mon}BTC_{fuente_btc}"[:64]
                        self.guardar_en_cache(mon, fecha_utc, precio_eur, fuente, clave_tiempo=clave_destino)
                        return precio_eur, fuente

        # 5. Última cotización cercana cacheada en la misma fecha (+/- 24h)
        for delta_h in (-1, 1, -6, 6, -24, 24):
            dt_vecino = fecha_utc + timedelta(hours=delta_h)
            for clave_vecino in (_minuto_clave(dt_vecino), _hora_clave(dt_vecino)):
                if (mon, clave_vecino) in self._cache_memoria:
                    precio_v, fuente_v = self._cache_memoria[(mon, clave_vecino)]
                    return precio_v, f"CACHE_CERCANO_{fuente_v}"[:64]

        self._sin_cotizacion_cache.add((mon, clave_destino))
        return None, "SIN_COTIZACION"


def valorar_transacciones_eur(
    db: Session,
    cliente_binance: ClienteBinance | None = None,
    permitir_red: bool = True,
    bce_transport: httpx.BaseTransport | None = None,
    progreso_callback: Callable[[int, int, str], None] | None = None,
) -> dict[str, int]:
    """Valora en EUR todas las operaciones y comisiones del Libro Maestro."""
    cotizador = CotizadorEur(
        db=db,
        cliente_binance=cliente_binance,
        permitir_red=permitir_red,
        bce_transport=bce_transport,
    )
    transacciones = list(
        db.scalars(
            select(TransaccionUnificada).order_by(TransaccionUnificada.fecha_utc.asc(), TransaccionUnificada.id.asc())
        ).all()
    )

    cotizador.cargar_catalogo_simbolos()
    uso_precarga = cotizador.precargar_velas_horarias(transacciones, progreso_callback=progreso_callback)

    valoradas = 0
    sin_cotizacion = 0
    total_tx = len(transacciones)
    ultimo_commit_cache = 0

    for idx_tx, tx in enumerate(transacciones, start=1):
        if progreso_callback is not None and (idx_tx == 1 or idx_tx % 100 == 0 or idx_tx == total_tx):
            if uso_precarga:
                prog_actual = 700 + int(300 * idx_tx / max(total_tx, 1))
                prog_total = 1000
            else:
                prog_actual = idx_tx
                prog_total = max(total_tx, 1)
            progreso_callback(
                prog_actual,
                prog_total,
                f"Valorando EUR {idx_tx}/{total_tx} · Caché: {cotizador.aciertos_cache} · Red: {cotizador.consultas_red}",
            )
        if cotizador._nuevos_cache - ultimo_commit_cache >= 250:
            db.commit()
            ultimo_commit_cache = cotizador._nuevos_cache
        if tx.tipo_evento == "MOVIMIENTO_INTERNO":
            tx.valor_eur_operacion = Decimal("0")
            tx.valor_eur_comision = Decimal("0")
            tx.fuente_cotizacion_eur = "NO_APLICA_INTERNO"
            continue

        resolucion = "1h" if tx.tipo_evento in TIPOS_PRECIO_HORARIO else "1m"

        # Si una pata ya está en EUR, su valor en EUR es exacto y nutre la caché
        valor_op: Decimal | None = None
        fuente_op = "SIN_COTIZACION"

        if tx.moneda_salida == "EUR" and tx.cantidad_salida is not None:
            valor_op = tx.cantidad_salida
            fuente_op = "PATA_DIRECTA_EUR"
            if tx.moneda_entrada and tx.cantidad_entrada and tx.cantidad_entrada > 0:
                cotizador.guardar_en_cache(
                    tx.moneda_entrada,
                    tx.fecha_utc,
                    valor_op / tx.cantidad_entrada,
                    "IMPLICITO_OPERACION_EUR",
                )
        elif tx.moneda_entrada == "EUR" and tx.cantidad_entrada is not None:
            valor_op = tx.cantidad_entrada
            fuente_op = "PATA_DIRECTA_EUR"
            if tx.moneda_salida and tx.cantidad_salida and tx.cantidad_salida > 0:
                cotizador.guardar_en_cache(
                    tx.moneda_salida,
                    tx.fecha_utc,
                    valor_op / tx.cantidad_salida,
                    "IMPLICITO_OPERACION_EUR",
                )
        elif tx.moneda_entrada and tx.cantidad_entrada and tx.cantidad_entrada > 0:
            precio, fuente = cotizador.obtener_precio_eur(tx.moneda_entrada, tx.fecha_utc, resolucion=resolucion)
            if precio is not None:
                valor_op = tx.cantidad_entrada * precio
                fuente_op = fuente
        elif tx.moneda_salida and tx.cantidad_salida and tx.cantidad_salida > 0:
            precio, fuente = cotizador.obtener_precio_eur(tx.moneda_salida, tx.fecha_utc, resolucion=resolucion)
            if precio is not None:
                valor_op = tx.cantidad_salida * precio
                fuente_op = fuente

        # Fallback por pata de salida si la moneda de entrada era poco líquida (ej. airdrop/polvo)
        if valor_op is None and tx.moneda_salida and tx.cantidad_salida and tx.cantidad_salida > 0:
            precio_s, fuente_s = cotizador.obtener_precio_eur(tx.moneda_salida, tx.fecha_utc, resolucion=resolucion)
            if precio_s is not None:
                valor_op = tx.cantidad_salida * precio_s
                fuente_op = fuente_s

        # Valoración de comisión
        valor_com = Decimal("0")
        if tx.moneda_comision and tx.cantidad_comision and tx.cantidad_comision > 0:
            if tx.moneda_comision == "EUR":
                valor_com = tx.cantidad_comision
            elif tx.moneda_comision == tx.moneda_entrada and valor_op is not None and tx.cantidad_entrada:
                valor_com = (valor_op / tx.cantidad_entrada) * tx.cantidad_comision
            elif tx.moneda_comision == tx.moneda_salida and valor_op is not None and tx.cantidad_salida:
                valor_com = (valor_op / tx.cantidad_salida) * tx.cantidad_comision
            else:
                p_com, _ = cotizador.obtener_precio_eur(tx.moneda_comision, tx.fecha_utc, resolucion=resolucion)
                if p_com is not None:
                    valor_com = tx.cantidad_comision * p_com

        tx.valor_eur_operacion = valor_op.quantize(Decimal("0.00000001")) if valor_op is not None else None
        tx.valor_eur_comision = valor_com.quantize(Decimal("0.00000001"))
        tx.fuente_cotizacion_eur = fuente_op
        if valor_op is not None:
            valoradas += 1
        else:
            sin_cotizacion += 1

    db.commit()
    return {
        "total_evaluadas": len(transacciones),
        "valoradas_eur": valoradas,
        "sin_cotizacion": sin_cotizacion,
    }


def _iterar_meses_rango(ym_inicio: str, ym_fin: str) -> list[str]:
    """Genera todos los meses YYYY-MM entre ym_inicio y ym_fin inclusive."""
    y, m = int(ym_inicio[:4]), int(ym_inicio[5:7])
    yf, mf = int(ym_fin[:4]), int(ym_fin[5:7])
    meses: list[str] = []
    while (y, m) <= (yf, mf):
        meses.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            m = 1
            y += 1
    return meses


def sincronizar_cierres_mensuales_eur(
    db: Session,
    cliente_binance: ClienteBinance | None = None,
    permitir_red: bool = True,
    bce_transport: httpx.BaseTransport | None = None,
) -> dict[str, int]:
    """Descarga y cachea en bloque (velas 1M + BCE) los precios de cierre de cada mes para activos en cartera."""
    from app.core.config import ahora_madrid

    txs = list(
        db.scalars(
            select(TransaccionUnificada).order_by(
                TransaccionUnificada.fecha_utc.asc(),
                TransaccionUnificada.id.asc(),
            )
        ).all()
    )
    if not txs:
        return {"meses": 0, "activos": 0, "cierres_guardados": 0, "tx_revaloradas": 0}

    ym_inicio = txs[0].fecha_madrid[:7]
    ym_hoy = ahora_madrid().strftime("%Y-%m")
    ym_fin = max(txs[-1].fecha_madrid[:7], ym_hoy)
    todos_meses = _iterar_meses_rango(ym_inicio, ym_fin)

    txs_por_mes: dict[str, list[TransaccionUnificada]] = defaultdict(list)
    for tx in txs:
        if tx.tipo_evento != "MOVIMIENTO_INTERNO":
            txs_por_mes[tx.fecha_madrid[:7]].append(tx)

    saldos: dict[str, Decimal] = defaultdict(Decimal)
    meses_por_moneda: dict[str, set[str]] = defaultdict(set)
    for ym in todos_meses:
        for tx in txs_por_mes.get(ym, []):
            if tx.moneda_entrada and tx.cantidad_entrada:
                saldos[tx.moneda_entrada] += tx.cantidad_entrada
            if tx.moneda_salida and tx.cantidad_salida:
                saldos[tx.moneda_salida] -= tx.cantidad_salida
            if tx.moneda_comision and tx.cantidad_comision:
                saldos[tx.moneda_comision] -= tx.cantidad_comision
        for mon, cant in saldos.items():
            if cant > Decimal("0") and mon != "EUR":
                meses_por_moneda[mon.upper()].add(ym)

    if not meses_por_moneda:
        return {"meses": len(todos_meses), "activos": 0, "cierres_guardados": 0, "tx_revaloradas": 0}

    cotizador = CotizadorEur(
        db=db,
        cliente_binance=cliente_binance or (ClienteBinance() if permitir_red else None),
        permitir_red=permitir_red,
        bce_transport=bce_transport,
    )

    # 1. Cierres mensuales USD -> EUR (BCE Frankfurter en una petición)
    usd_eur_mes: dict[str, Decimal] = {}
    for ym in todos_meses:
        clave = f"{ym}-CIERRE"
        if ("USDT", clave) in cotizador._cache_memoria:
            usd_eur_mes[ym] = cotizador._cache_memoria[("USDT", clave)][0]

    faltan_usd_mes = [ym for ym in todos_meses if ym not in usd_eur_mes]
    if faltan_usd_mes and (permitir_red or bce_transport is not None):
        cfg = obtener_configuracion()
        f_ini = f"{ym_inicio}-01"
        f_fin = datetime.now(UTC).strftime("%Y-%m-%d")
        try:
            with httpx.Client(
                timeout=max(cfg.HTTP_TIMEOUT_SECONDS, 20.0),
                transport=bce_transport,
                follow_redirects=True,
            ) as http:
                resp = http.get(
                    f"https://api.frankfurter.app/{f_ini}..{f_fin}",
                    params={"from": "USD", "to": "EUR"},
                )
                if resp.status_code == 200:
                    rates = resp.json().get("rates", {})
                    for fecha_str in sorted(rates.keys()):
                        tasa = rates[fecha_str].get("EUR")
                        if tasa is not None:
                            ym_r = fecha_str[:7]
                            usd_eur_mes[ym_r] = Decimal(str(tasa))
        except (httpx.HTTPError, ValueError, InvalidOperation):
            pass

        ultimo_usd = Decimal("0.92")
        for ym in todos_meses:
            if ym in usd_eur_mes:
                ultimo_usd = usd_eur_mes[ym]
            else:
                usd_eur_mes[ym] = ultimo_usd
            cotizador.guardar_en_cache(
                "USDT",
                datetime(int(ym[:4]), int(ym[5:7]), 1, tzinfo=UTC),
                usd_eur_mes[ym],
                "BCE_1M_CIERRE",
                clave_tiempo=f"{ym}-CIERRE",
            )

    # 2. Velas 1M de Binance para todas las monedas activas (BTC primero para triangular)
    cotizador.cargar_catalogo_simbolos()
    start_ms = int(datetime(int(ym_inicio[:4]), int(ym_inicio[5:7]), 1, tzinfo=UTC).timestamp() * 1000)
    end_ms = int(datetime.now(UTC).timestamp() * 1000)

    def _descargar_1m(simbolo: str) -> dict[str, Decimal]:
        if not permitir_red or cotizador.cliente is None or not cotizador.simbolo_disponible(simbolo):
            return {}
        try:
            velas = cotizador.cliente.obtener_klines(
                simbolo=simbolo,
                intervalo="1M",
                start_time_ms=start_ms,
                end_time_ms=end_ms,
                limit=1000,
            )
        except ErrorApiBinance as exc:
            if exc.codigo_binance == -1121:
                cotizador._simbolos_invalidos.add(simbolo.upper())
            return {}
        res: dict[str, Decimal] = {}
        for v in velas:
            dt_v = datetime.fromtimestamp(int(v[0]) / 1000, tz=UTC)
            ym_v = dt_v.strftime("%Y-%m")
            cierre = Decimal(str(v[4]))
            if cierre > 0:
                res[ym_v] = cierre
        return res

    # Asegurar cierres BTC primero
    btc_eur_mes: dict[str, Decimal] = {}
    for ym in todos_meses:
        if ("BTC", f"{ym}-CIERRE") in cotizador._cache_memoria:
            btc_eur_mes[ym] = cotizador._cache_memoria[("BTC", f"{ym}-CIERRE")][0]
    if len(btc_eur_mes) < len(todos_meses) and permitir_red:
        btc_eur_dir = _descargar_1m("BTCEUR")
        btc_usdt_dir = _descargar_1m("BTCUSDT")
        for ym in todos_meses:
            if ym in btc_eur_mes:
                continue
            if ym in btc_eur_dir:
                btc_eur_mes[ym] = btc_eur_dir[ym]
            elif ym in btc_usdt_dir and ym in usd_eur_mes:
                btc_eur_mes[ym] = btc_usdt_dir[ym] * usd_eur_mes[ym]

    orden_monedas = sorted(meses_por_moneda.keys(), key=lambda m: (0 if m == "BTC" else 1, m))
    for mon in orden_monedas:
        meses_obj = meses_por_moneda[mon]
        faltantes = sorted(ym for ym in meses_obj if (mon, f"{ym}-CIERRE") not in cotizador._cache_memoria)
        if not faltantes:
            continue

        if mon in STABLECOINS_USD:
            for ym in faltantes:
                if ym in usd_eur_mes:
                    cotizador.guardar_en_cache(
                        mon,
                        datetime(int(ym[:4]), int(ym[5:7]), 1, tzinfo=UTC),
                        usd_eur_mes[ym],
                        "BCE_1M_CIERRE",
                        clave_tiempo=f"{ym}-CIERRE",
                    )
            continue

        c_eur = _descargar_1m(f"{mon}EUR") if permitir_red else {}
        aun_faltan = [ym for ym in faltantes if ym not in c_eur]
        c_usdt = _descargar_1m(f"{mon}USDT") if (permitir_red and aun_faltan) else {}
        aun_faltan_btc = [ym for ym in aun_faltan if ym not in c_usdt]
        c_btc = _descargar_1m(f"{mon}BTC") if (permitir_red and aun_faltan_btc and mon != "BTC") else {}

        for ym in faltantes:
            precio_final: Decimal | None = None
            fuente_final = "BINANCE_1M_CIERRE"
            if ym in c_eur:
                precio_final = c_eur[ym]
            elif ym in c_usdt and ym in usd_eur_mes:
                precio_final = c_usdt[ym] * usd_eur_mes[ym]
            elif ym in c_btc and ym in btc_eur_mes:
                precio_final = c_btc[ym] * btc_eur_mes[ym]

            if precio_final is not None and precio_final > 0:
                cotizador.guardar_en_cache(
                    mon,
                    datetime(int(ym[:4]), int(ym[5:7]), 1, tzinfo=UTC),
                    precio_final,
                    fuente_final,
                    clave_tiempo=f"{ym}-CIERRE",
                )

    # 3. Revalorar transacciones que hubieran quedado con SIN_COTIZACION (ej. pre-2020 por redirect BCE)
    tx_revaloradas = 0
    if permitir_red:
        sin_cot = [tx for tx in txs if tx.valor_eur_operacion is None and tx.tipo_evento != "MOVIMIENTO_INTERNO"]
        for tx in sin_cot:
            res = "1h" if tx.tipo_evento in TIPOS_PRECIO_HORARIO else "1m"
            val_op: Decimal | None = None
            fuente_op = "SIN_COTIZACION"
            if tx.moneda_entrada and tx.cantidad_entrada and tx.cantidad_entrada > 0:
                p, f = cotizador.obtener_precio_eur(tx.moneda_entrada, tx.fecha_utc, resolucion=res)
                if p is not None:
                    val_op = tx.cantidad_entrada * p
                    fuente_op = f
            if val_op is None and tx.moneda_salida and tx.cantidad_salida and tx.cantidad_salida > 0:
                p, f = cotizador.obtener_precio_eur(tx.moneda_salida, tx.fecha_utc, resolucion=res)
                if p is not None:
                    val_op = tx.cantidad_salida * p
                    fuente_op = f
            if val_op is not None:
                tx.valor_eur_operacion = val_op.quantize(Decimal("0.00000001"))
                tx.fuente_cotizacion_eur = fuente_op
                tx_revaloradas += 1

    db.commit()
    return {
        "meses": len(todos_meses),
        "activos": len(meses_por_moneda),
        "cierres_guardados": cotizador._nuevos_cache,
        "tx_revaloradas": tx_revaloradas,
    }
