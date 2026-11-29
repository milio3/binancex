"""Lanzador unificado de BinanceX para inicio local y apertura en navegador."""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import socket
import threading
import time
import urllib.error
import urllib.request
import webbrowser

import uvicorn

from app.core.config import obtener_configuracion
from app.core.logging_config import construir_log_config_uvicorn


def asegurar_archivo_env(raiz: Path | None = None) -> bool:
    """Crea un archivo .env inicial a partir de .env.example si todavía no existe."""
    base = raiz or Path.cwd()
    archivo_env = base / ".env"
    archivo_ejemplo = base / ".env.example"
    if not archivo_env.exists() and archivo_ejemplo.exists():
        shutil.copyfile(archivo_ejemplo, archivo_env)
        return True
    return False


def construir_url_local(host: str, puerto: int) -> str:
    """Construye la URL navegable local evitando direcciones comodín."""
    host_navegador = "127.0.0.1" if host in {"0.0.0.0", "::", ""} else host
    return f"http://{host_navegador}:{puerto}"


def comprobar_servidor_activo(url_base: str, timeout: float = 1.0) -> bool:
    """Comprueba si la aplicación responde correctamente en /health."""
    try:
        with urllib.request.urlopen(f"{url_base}/health", timeout=timeout) as respuesta:
            return int(getattr(respuesta, "status", 0)) == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def puerto_en_uso(host: str, puerto: int) -> bool:
    """Detecta si el puerto TCP indicado ya está escuchando en el host local."""
    host_prueba = "127.0.0.1" if host in {"0.0.0.0", "::", ""} else host
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host_prueba, puerto)) == 0


def abrir_navegador_cuando_listo(
    url_base: str,
    espera_maxima: float = 15.0,
    intervalo: float = 0.25,
) -> bool:
    """Espera a que /health responda y abre la interfaz web en el navegador."""
    limite = time.monotonic() + espera_maxima
    while time.monotonic() < limite:
        if comprobar_servidor_activo(url_base, timeout=0.5):
            webbrowser.open(url_base)
            return True
        time.sleep(intervalo)
    return False


def lanzar_aplicacion(
    host: str = "127.0.0.1",
    puerto: int | None = None,
    abrir_navegador: bool = True,
    recargar: bool = False,
    raiz: Path | None = None,
) -> int:
    """Prepara el entorno local, verifica el puerto y arranca el servidor web."""
    if asegurar_archivo_env(raiz):
        print("Se ha creado el fichero .env inicial desde .env.example.")
        obtener_configuracion.cache_clear()

    cfg = obtener_configuracion()
    puerto_efectivo = puerto if puerto is not None else cfg.PUERTO_APP
    url_base = construir_url_local(host, puerto_efectivo)

    if puerto_en_uso(host, puerto_efectivo):
        if comprobar_servidor_activo(url_base):
            print(f"{cfg.NOMBRE_APP} v{cfg.VERSION} ya está en ejecución en {url_base}.")
            if abrir_navegador:
                webbrowser.open(url_base)
            return 0
        print(f"Error: el puerto {puerto_efectivo} ya está ocupado por otro proceso.")
        return 1

    modo_recarga = " · autorecarga activa" if recargar else ""
    print(f"Iniciando {cfg.NOMBRE_APP} v{cfg.VERSION} en {url_base} (entorno: {cfg.ENTORNO}{modo_recarga})...")
    print("Pulsa Ctrl+C para detener el servidor.")

    if abrir_navegador:
        hilo = threading.Thread(
            target=abrir_navegador_cuando_listo,
            args=(url_base,),
            daemon=True,
        )
        hilo.start()

    uvicorn.run(
        "app.main:app",
        host=host,
        port=puerto_efectivo,
        reload=recargar,
        log_config=construir_log_config_uvicorn(),
    )
    return 0


def parsear_argumentos(argv: list[str] | None = None) -> argparse.Namespace:
    """Procesa los argumentos opcionales de línea de comandos del lanzador."""
    parser = argparse.ArgumentParser(
        prog="app.lanzador",
        description="Lanzador local de BinanceX (servidor FastAPI + apertura automática del navegador).",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Dirección de escucha (por defecto: 127.0.0.1).",
    )
    parser.add_argument(
        "--puerto",
        "--port",
        dest="puerto",
        type=int,
        default=None,
        help="Puerto HTTP de escucha (por defecto: PUERTO_APP en configuración).",
    )
    parser.add_argument(
        "--sin-navegador",
        action="store_true",
        help="Inicia el servidor sin abrir automáticamente el navegador.",
    )
    parser.add_argument(
        "--recargar",
        "--reload",
        dest="recargar",
        action="store_true",
        help="Activa la recarga automática de uvicorn para desarrollo.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Punto de entrada ejecutable del lanzador."""
    args = parsear_argumentos(argv)
    return lanzar_aplicacion(
        host=args.host,
        puerto=args.puerto,
        abrir_navegador=not args.sin_navegador,
        recargar=args.recargar,
    )


if __name__ == "__main__":
    raise SystemExit(main())
