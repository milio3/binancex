"""Servicio de valoración histórica en EUR con caché SQLite, triangulación y BCE."""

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


def _minuto_clave(fecha_utc: datetime) -> str:
    return fecha_utc.strftime("%Y-%m-%d %H:%M")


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
        self.consultas_red: int = 0
        self.aciertos_cache: int = 0
        self._nuevos_cache: int = 0
        self._cargar_cache_bd()

    def _cargar_cache_bd(self) -> None:
        filas = self.db.scalars(select(CotizacionHistoricaEur)).all()
        for f in filas:
            self._cache_memoria[(f.moneda, f.minuto_utc)] = (f.precio_eur, f.fuente)

    def guardar_en_cache(self, moneda: str, fecha_utc: datetime, precio_eur: Decimal, fuente: str) -> None:
        mon = moneda.upper()
        min_str = _minuto_clave(fecha_utc)
        if (mon, min_str) in self._cache_memoria:
            return
        self._cache_memoria[(mon, min_str)] = (precio_eur, fuente)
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
                    fuente=fuente,
                )
            )

    def _consultar_kline_precio(self, simbolo: str, fecha_utc: datetime) -> Decimal | None:
        if not self.permitir_red or self.cliente is None:
            return None
        ts_ms = int(fecha_utc.replace(tzinfo=UTC).timestamp() * 1000)
        for intervalo, margen_ms in [("1m", 120_000), ("1h", 3_600_000), ("1d", 86_400_000)]:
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
            except ErrorApiBinance:
                continue
        return None

    def _consultar_eur_usd_bce(self, fecha_utc: datetime) -> Decimal | None:
        """Consulta tipo oficial EUR por 1 USD histórico vía Frankfurter (BCE) para pre-2020."""
        if not self.permitir_red and self._bce_transport is None:
            return None
        cfg = obtener_configuracion()
        fecha_str = fecha_utc.strftime("%Y-%m-%d")
        try:
            with httpx.Client(timeout=cfg.HTTP_TIMEOUT_SECONDS, transport=self._bce_transport) as http:
                resp = http.get(
                    f"https://api.frankfurter.app/{fecha_str}",
                    params={"from": "USD", "to": "EUR"},
                )
                if resp.status_code == 200:
                    tasa = resp.json().get("rates", {}).get("EUR")
                    if tasa is not None:
                        return Decimal(str(tasa))
        except (httpx.HTTPError, ValueError, InvalidOperation):
            return None
        return None

    def obtener_precio_eur(self, moneda: str, fecha_utc: datetime) -> tuple[Decimal | None, str]:
        """Obtiene (precio_eur, fuente) intentando directo EUR, triangulación y BCE."""
        mon = moneda.upper()
        if mon == "EUR":
            return Decimal("1"), "FIAT_EUR"

        min_str = _minuto_clave(fecha_utc)
        if (mon, min_str) in self._cache_memoria:
            self.aciertos_cache += 1
            return self._cache_memoria[(mon, min_str)]
        if (mon, min_str) in self._sin_cotizacion_cache:
            return None, "SIN_COTIZACION"

        # 1. Par directo {MON}EUR
        directo = self._consultar_kline_precio(f"{mon}EUR", fecha_utc)
        if directo is not None:
            self.guardar_en_cache(mon, fecha_utc, directo, f"BINANCE_{mon}EUR")
            return directo, f"BINANCE_{mon}EUR"

        # 2. Tasa EUR/USDT (1 EUR = X USDT -> 1 USDT = 1/X EUR)
        if mon in STABLECOINS_USD:
            eur_usdt = self._consultar_kline_precio("EURUSDT", fecha_utc)
            if eur_usdt and eur_usdt > 0:
                precio_eur = Decimal("1") / eur_usdt
                self.guardar_en_cache(mon, fecha_utc, precio_eur, "BINANCE_EURUSDT_INV")
                return precio_eur, "BINANCE_EURUSDT_INV"
            tasa_bce = self._consultar_eur_usd_bce(fecha_utc)
            if tasa_bce and tasa_bce > 0:
                self.guardar_en_cache(mon, fecha_utc, tasa_bce, "BCE_USD_EUR")
                return tasa_bce, "BCE_USD_EUR"

        # 3. Triangulación vía USDT
        en_usdt = self._consultar_kline_precio(f"{mon}USDT", fecha_utc)
        if en_usdt is not None:
            precio_usdt_eur, fuente_usd = self.obtener_precio_eur("USDT", fecha_utc)
            if precio_usdt_eur is not None:
                precio_eur = en_usdt * precio_usdt_eur
                fuente = f"TRIANGULADO_{mon}USDT_{fuente_usd}"
                self.guardar_en_cache(mon, fecha_utc, precio_eur, fuente)
                return precio_eur, fuente

        # 4. Triangulación vía BTC
        if mon != "BTC":
            en_btc = self._consultar_kline_precio(f"{mon}BTC", fecha_utc)
            if en_btc is not None:
                precio_btc_eur, fuente_btc = self.obtener_precio_eur("BTC", fecha_utc)
                if precio_btc_eur is not None:
                    precio_eur = en_btc * precio_btc_eur
                    fuente = f"TRIANGULADO_{mon}BTC_{fuente_btc}"
                    self.guardar_en_cache(mon, fecha_utc, precio_eur, fuente)
                    return precio_eur, fuente

        # 5. Última cotización cercana cacheada en la misma fecha (+/- 24h)
        for delta_h in (-1, 1, -6, 6, -24, 24):
            vecino = _minuto_clave(fecha_utc + timedelta(hours=delta_h))
            if (mon, vecino) in self._cache_memoria:
                precio_v, fuente_v = self._cache_memoria[(mon, vecino)]
                return precio_v, f"CACHE_CERCANO_{fuente_v}"

        self._sin_cotizacion_cache.add((mon, min_str))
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
    transacciones = db.scalars(
        select(TransaccionUnificada).order_by(TransaccionUnificada.fecha_utc.asc(), TransaccionUnificada.id.asc())
    ).all()

    valoradas = 0
    sin_cotizacion = 0
    total_tx = len(transacciones)
    ultimo_commit_cache = 0

    for idx_tx, tx in enumerate(transacciones, start=1):
        if progreso_callback is not None and (idx_tx == 1 or idx_tx % 100 == 0 or idx_tx == total_tx):
            progreso_callback(
                idx_tx,
                max(total_tx, 1),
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
            precio, fuente = cotizador.obtener_precio_eur(tx.moneda_entrada, tx.fecha_utc)
            if precio is not None:
                valor_op = tx.cantidad_entrada * precio
                fuente_op = fuente
        elif tx.moneda_salida and tx.cantidad_salida and tx.cantidad_salida > 0:
            precio, fuente = cotizador.obtener_precio_eur(tx.moneda_salida, tx.fecha_utc)
            if precio is not None:
                valor_op = tx.cantidad_salida * precio
                fuente_op = fuente

        # Fallback por pata de salida si la moneda de entrada era poco líquida (ej. airdrop/polvo)
        if valor_op is None and tx.moneda_salida and tx.cantidad_salida and tx.cantidad_salida > 0:
            precio_s, fuente_s = cotizador.obtener_precio_eur(tx.moneda_salida, tx.fecha_utc)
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
                p_com, _ = cotizador.obtener_precio_eur(tx.moneda_comision, tx.fecha_utc)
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
