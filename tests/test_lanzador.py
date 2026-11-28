"""Pruebas unitarias aisladas para el lanzador de BinanceX."""

from pathlib import Path
import pytest

from app import lanzador


def test_asegurar_archivo_env_crea_y_respeta_existente(tmp_path: Path) -> None:
    ejemplo = tmp_path / ".env.example"
    ejemplo.write_text("PUERTO_APP=8050\n", encoding="utf-8")

    assert lanzador.asegurar_archivo_env(tmp_path) is True
    archivo_env = tmp_path / ".env"
    assert archivo_env.read_text(encoding="utf-8") == "PUERTO_APP=8050\n"

    archivo_env.write_text("PUERTO_APP=9090\n", encoding="utf-8")
    assert lanzador.asegurar_archivo_env(tmp_path) is False
    assert archivo_env.read_text(encoding="utf-8") == "PUERTO_APP=9090\n"


def test_construir_url_local() -> None:
    assert lanzador.construir_url_local("127.0.0.1", 8050) == "http://127.0.0.1:8050"
    assert lanzador.construir_url_local("0.0.0.0", 8050) == "http://127.0.0.1:8050"
    assert lanzador.construir_url_local("::", 9000) == "http://127.0.0.1:9000"


def test_parsear_argumentos() -> None:
    por_defecto = lanzador.parsear_argumentos([])
    assert por_defecto.host == "127.0.0.1"
    assert por_defecto.puerto is None
    assert por_defecto.sin_navegador is False
    assert por_defecto.recargar is False

    personalizados = lanzador.parsear_argumentos(
        ["--host", "0.0.0.0", "--puerto", "8060", "--sin-navegador", "--recargar"]
    )
    assert personalizados.host == "0.0.0.0"
    assert personalizados.puerto == 8060
    assert personalizados.sin_navegador is True
    assert personalizados.recargar is True


def test_lanzar_aplicacion_arranca_uvicorn_y_hilo_navegador(
    entorno_aislado: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    llamadas_uvicorn: list[dict[str, object]] = []
    hilos_iniciados: list[tuple[object, tuple[object, ...]]] = []

    class HiloFalso:
        def __init__(self, target=None, args=(), daemon=None) -> None:
            self.target = target
            self.args = args
            self.daemon = daemon

        def start(self) -> None:
            hilos_iniciados.append((self.target, self.args))

    monkeypatch.setattr(lanzador, "puerto_en_uso", lambda _h, _p: False)
    monkeypatch.setattr(lanzador.threading, "Thread", HiloFalso)
    monkeypatch.setattr(
        lanzador.uvicorn,
        "run",
        lambda app_path, host, port, reload: llamadas_uvicorn.append(
            {"app": app_path, "host": host, "port": port, "reload": reload}
        ),
    )

    codigo = lanzador.lanzar_aplicacion(
        host="127.0.0.1",
        puerto=8050,
        abrir_navegador=True,
        recargar=True,
        raiz=tmp_path,
    )

    assert codigo == 0
    assert llamadas_uvicorn == [
        {"app": "app.main:app", "host": "127.0.0.1", "port": 8050, "reload": True}
    ]
    assert len(hilos_iniciados) == 1
    assert hilos_iniciados[0][1] == ("http://127.0.0.1:8050",)


def test_lanzar_aplicacion_reutiliza_instancia_activa(
    entorno_aislado: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    urls_abiertas: list[str] = []
    uvicorn_invocado = False

    def _uvicorn_falso(*_args: object, **_kwargs: object) -> None:
        nonlocal uvicorn_invocado
        uvicorn_invocado = True

    monkeypatch.setattr(lanzador, "puerto_en_uso", lambda _h, _p: True)
    monkeypatch.setattr(lanzador, "comprobar_servidor_activo", lambda _u: True)
    monkeypatch.setattr(lanzador.webbrowser, "open", lambda url: urls_abiertas.append(url) or True)
    monkeypatch.setattr(lanzador.uvicorn, "run", _uvicorn_falso)

    codigo = lanzador.lanzar_aplicacion(puerto=8050, abrir_navegador=True, raiz=tmp_path)

    assert codigo == 0
    assert uvicorn_invocado is False
    assert urls_abiertas == ["http://127.0.0.1:8050"]


def test_lanzar_aplicacion_falla_si_puerto_ocupado_por_otro_proceso(
    entorno_aislado: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(lanzador, "puerto_en_uso", lambda _h, _p: True)
    monkeypatch.setattr(lanzador, "comprobar_servidor_activo", lambda _u: False)

    codigo = lanzador.lanzar_aplicacion(puerto=8050, abrir_navegador=False, raiz=tmp_path)

    assert codigo == 1
