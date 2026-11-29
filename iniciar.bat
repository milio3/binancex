@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "UV_LINK_MODE=copy"
title BinanceX - Lanzador

where uv >nul 2>&1
if not errorlevel 1 (
    uv run python -m app.lanzador --recargar %*
    goto :fin
)

if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m app.lanzador --recargar %*
    goto :fin
)

where py >nul 2>&1
if not errorlevel 1 (
    py -3.15 -m app.lanzador --recargar %*
    goto :fin
)

python -m app.lanzador --recargar %*

:fin
set "CODIGO=%ERRORLEVEL%"
if %CODIGO% neq 0 (
    echo.
    echo [ERROR] El lanzador finalizó con código de error %CODIGO%.
    pause
)
exit /b %CODIGO%
