@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "UV_LINK_MODE=copy"
set "PATH=%USERPROFILE%\.local\bin;%USERPROFILE%\.cargo\bin;%PATH%"
title BinanceX - Lanzador

echo ==========================================================
echo   BinanceX - Boveda Documental y Motor Fiscal AEAT (FIFO)
echo ==========================================================
echo.

where uv >nul 2>&1
if not errorlevel 1 goto :arrancar_uv

echo [INFO] Preparando entorno automatico (uv + Python)...
echo [INFO] La primera ejecucion descargara Python y las dependencias necesarias.
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
set "PATH=%USERPROFILE%\.local\bin;%USERPROFILE%\.cargo\bin;%PATH%"

where uv >nul 2>&1
if not errorlevel 1 goto :arrancar_uv

echo [AVISO] No se pudo instalar uv automaticamente. Buscando Python local...
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m app.lanzador --recargar %*
    goto :fin
)

set "PY_CMD="
where py >nul 2>&1
if not errorlevel 1 set "PY_CMD=py -3"
if not defined PY_CMD (
    where python >nul 2>&1
    if not errorlevel 1 set "PY_CMD=python"
)

if not defined PY_CMD (
    echo.
    echo [ERROR] No se encontro Python 3.12+ ni conexion para instalar uv automaticamente.
    echo         Instala Python 3.12+ desde https://www.python.org/downloads/ marcando "Add python.exe to PATH"
    echo         o ejecuta en PowerShell: winget install --id=astral-sh.uv -e
    set "CODIGO=1"
    goto :error_pausa
)

echo [INFO] Creando entorno virtual local (.venv) e instalando dependencias...
%PY_CMD% -m venv .venv
if errorlevel 1 goto :fin
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul 2>&1
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :fin
".venv\Scripts\python.exe" -m app.lanzador --recargar %*
goto :fin

:arrancar_uv
uv run python -m app.lanzador --recargar %*

:fin
set "CODIGO=%ERRORLEVEL%"
:error_pausa
if %CODIGO% neq 0 (
    echo.
    echo [ERROR] El lanzador finalizo con codigo de error %CODIGO%.
    pause
)
exit /b %CODIGO%
