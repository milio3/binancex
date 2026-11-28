"""Cliente HTTP firmado para la API REST Read-Only de Binance con control de peso."""

from collections.abc import Callable
import hashlib
import hmac
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from app.core.config import obtener_configuracion


class ErrorApiBinance(RuntimeError):
    """Excepción controlada ante fallos o rechazos de la API de Binance."""

    def __init__(self, mensaje: str, codigo_http: int | None = None, codigo_binance: int | None = None) -> None:
        super().__init__(mensaje)
        self.codigo_http = codigo_http
        self.codigo_binance = codigo_binance


class ClienteBinance:
    """Cliente síncrono de solo lectura con firma HMAC-SHA256 y control de rate-limit."""

    def __init__(
        self,
        api_key: str | None = None,
        api_secret: str | None = None,
        base_url: str | None = None,
        timeout: float | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        cfg = obtener_configuracion()
        self.api_key = (api_key if api_key is not None else cfg.BINANCE_API_KEY).strip()
        self.api_secret = (api_secret if api_secret is not None else cfg.BINANCE_API_SECRET).strip()
        self.base_url = (base_url or cfg.BINANCE_BASE_URL).rstrip("/")
        self.timeout = timeout or cfg.HTTP_TIMEOUT_SECONDS
        self._desfase_ms = 0
        self._es_mock = transport is not None
        self.ultimo_peso_1m: int | None = None
        self.ultimo_peso_uid_1m: int | None = None
        self._inicio_ventana_uid_mono: float | None = None
        self.total_peticiones: int = 0
        self.on_espera: Callable[[str], None] | None = None
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=self.timeout,
            transport=transport,
        )

    def __enter__(self) -> "ClienteBinance":
        return self

    def __exit__(self, *_args: object) -> None:
        self.cerrar()

    def cerrar(self) -> None:
        """Cierra la sesión HTTP subyacente."""
        self._client.close()

    def validar_credenciales_configuradas(self) -> None:
        """Comprueba que existan clave y secreto antes de llamar endpoints privados."""
        if not self.api_key or not self.api_secret:
            raise ErrorApiBinance(
                "Faltan BINANCE_API_KEY o BINANCE_API_SECRET en el entorno (.env). "
                "Crea una API Key de solo lectura o utiliza únicamente los extractos CSV."
            )

    def sincronizar_reloj_servidor(self) -> int:
        """Calcula el desfase en milisegundos respecto al servidor de Binance."""
        datos = self.solicitar_publico("/api/v3/time")
        tiempo_srv = int(datos.get("serverTime", int(time.time() * 1000)))
        self._desfase_ms = tiempo_srv - int(time.time() * 1000)
        return self._desfase_ms

    def _firmar_parametros(self, params: dict[str, Any]) -> str:
        limpios = {k: v for k, v in params.items() if v is not None}
        limpios["timestamp"] = int(time.time() * 1000) + self._desfase_ms
        limpios.setdefault("recvWindow", 20000)
        query = urlencode(limpios, doseq=True)
        firma = hmac.new(
            self.api_secret.encode("utf-8"),
            query.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return f"{query}&signature={firma}"

    def _esperar_con_aviso(self, segundos: float, motivo: str) -> None:
        if self.on_espera is not None:
            self.on_espera(motivo)
        if not self._es_mock and segundos > 0:
            time.sleep(segundos)

    def _respetar_peso_api(self, response: httpx.Response) -> None:
        """Registra el peso IP/UID consumido y aplica pausa preventiva antes del límite."""
        peso_ip = response.headers.get("X-MBX-USED-WEIGHT-1M") or response.headers.get("X-SAPI-USED-IP-WEIGHT-1M")
        if peso_ip and peso_ip.isdigit():
            self.ultimo_peso_1m = int(peso_ip)

        peso_uid = response.headers.get("X-SAPI-USED-UID-WEIGHT-1M")
        if peso_uid and peso_uid.isdigit():
            nuevo_uid = int(peso_uid)
            ahora = time.monotonic()
            if (
                self._inicio_ventana_uid_mono is None
                or (self.ultimo_peso_uid_1m is not None and nuevo_uid < self.ultimo_peso_uid_1m)
                or (ahora - self._inicio_ventana_uid_mono) >= 62.0
            ):
                self._inicio_ventana_uid_mono = ahora
            self.ultimo_peso_uid_1m = nuevo_uid

        if self._es_mock:
            return

        if self.ultimo_peso_uid_1m is not None and self.ultimo_peso_uid_1m >= 150_000:
            if self.ultimo_peso_uid_1m >= 165_000:
                transcurrido_uid = (
                    time.monotonic() - self._inicio_ventana_uid_mono
                    if self._inicio_ventana_uid_mono is not None
                    else 0.0
                )
                espera_uid = max(15.0, min(62.0, 62.0 - transcurrido_uid))
                self._inicio_ventana_uid_mono = None
            else:
                espera_uid = 15.0
            self._esperar_con_aviso(
                espera_uid,
                f"Pausa preventiva por peso UID ({self.ultimo_peso_uid_1m}/180000): esperando {int(espera_uid)} s...",
            )
            return

        if self.ultimo_peso_1m is not None and self.ultimo_peso_1m >= 950:
            espera_ip = 8.0 if self.ultimo_peso_1m >= 1100 else 2.5
            self._esperar_con_aviso(
                espera_ip,
                f"Pausa preventiva por peso IP ({self.ultimo_peso_1m}/1200): esperando {espera_ip:.1f} s...",
            )

    def _ejecutar_con_reintentos(
        self,
        metodo: str,
        ruta: str,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        query_firmada: str | None = None,
    ) -> Any:
        reintentos_max = 5
        esperas_429 = (15.0, 30.0, 45.0, 62.0)
        for intento in range(reintentos_max):
            url = f"{ruta}?{query_firmada}" if query_firmada else ruta
            try:
                respuesta = self._client.request(
                    metodo,
                    url,
                    headers=headers,
                    params=None if query_firmada else params,
                )
            except httpx.HTTPError as exc:
                if intento == reintentos_max - 1:
                    raise ErrorApiBinance(f"Error de red consultando {ruta}: {exc}") from exc
                self._esperar_con_aviso(
                    1.5 * (2**intento),
                    f"Error de red en {ruta}, reintentando...",
                )
                continue

            if respuesta.status_code in {429, 418} or respuesta.status_code >= 500:
                if intento == reintentos_max - 1:
                    raise ErrorApiBinance(
                        f"Límite o fallo temporal en {ruta} (HTTP {respuesta.status_code}): {respuesta.text}",
                        codigo_http=respuesta.status_code,
                    )
                espera_hdr = respuesta.headers.get("Retry-After")
                suelo_429 = esperas_429[min(intento, len(esperas_429) - 1)]
                if respuesta.status_code in {429, 418}:
                    hdr_val = float(espera_hdr) if espera_hdr and espera_hdr.isdigit() else 0.0
                    espera = min(max(hdr_val, suelo_429), 65.0)
                    self._inicio_ventana_uid_mono = None
                elif espera_hdr and espera_hdr.isdigit():
                    espera = min(float(espera_hdr), 65.0)
                else:
                    espera = float(2 ** (intento + 1))

                self._esperar_con_aviso(
                    espera,
                    f"Límite temporal API (HTTP {respuesta.status_code}) en {ruta}: esperando {int(espera)} s (intento {intento + 1}/{reintentos_max - 1})...",
                )
                continue

            try:
                cuerpo = respuesta.json()
            except ValueError as exc:
                raise ErrorApiBinance(
                    f"Respuesta no JSON en {ruta} (HTTP {respuesta.status_code})",
                    codigo_http=respuesta.status_code,
                ) from exc

            if respuesta.status_code >= 400:
                codigo_b = cuerpo.get("code") if isinstance(cuerpo, dict) else None
                msg_b = cuerpo.get("msg") if isinstance(cuerpo, dict) else str(cuerpo)
                if codigo_b == -1021 and intento < reintentos_max - 1 and not self._es_mock:
                    self.sincronizar_reloj_servidor()
                    continue
                raise ErrorApiBinance(
                    f"Error Binance en {ruta} ({codigo_b}): {msg_b}",
                    codigo_http=respuesta.status_code,
                    codigo_binance=codigo_b,
                )

            self.total_peticiones += 1
            self._respetar_peso_api(respuesta)
            return cuerpo

        raise ErrorApiBinance(f"No se pudo completar la petición a {ruta}")

    def solicitar_publico(self, ruta: str, params: dict[str, Any] | None = None) -> Any:
        """Ejecuta una llamada GET pública sin firma."""
        return self._ejecutar_con_reintentos("GET", ruta, params=params)

    def solicitar_firmado(
        self,
        metodo: str,
        ruta: str,
        params: dict[str, Any] | None = None,
    ) -> Any:
        """Ejecuta una llamada privada firmada con HMAC-SHA256."""
        self.validar_credenciales_configuradas()
        query = self._firmar_parametros(params or {})
        headers = {"X-MBX-APIKEY": self.api_key}
        return self._ejecutar_con_reintentos(
            metodo,
            ruta,
            headers=headers,
            query_firmada=query,
        )

    def obtener_exchange_info(self) -> dict[str, Any]:
        """Obtiene el catálogo completo de pares disponibles (activos e históricos en exchangeInfo)."""
        datos = self.solicitar_publico("/api/v3/exchangeInfo")
        return datos if isinstance(datos, dict) else {}

    def obtener_klines(
        self,
        simbolo: str,
        intervalo: str,
        start_time_ms: int,
        end_time_ms: int,
        limit: int = 5,
    ) -> list[list[Any]]:
        """Consulta velas históricas públicas OHLCV."""
        datos = self.solicitar_publico(
            "/api/v3/klines",
            params={
                "symbol": simbolo,
                "interval": intervalo,
                "startTime": start_time_ms,
                "endTime": end_time_ms,
                "limit": limit,
            },
        )
        return datos if isinstance(datos, list) else []
