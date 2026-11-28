"""Interfaz de línea de comandos (CLI) de BinanceX compartiendo los servicios del backend."""

from pathlib import Path
from typing import Optional

import typer

from app.core.config import obtener_configuracion
from app.core.database import SessionLocal, inicializar_bd, verificar_integridad_sqlite
from app.services.boveda_documental import verificar_integridad_boveda
from app.services.cliente_binance import ClienteBinance
from app.services.cotizador_eur import valorar_transacciones_eur
from app.services.exportador_informes import exportar_paquete_completo_en_disco
from app.services.importador_csv import importar_archivo_extracto
from app.services.motor_fiscal_fifo import obtener_resumen_fiscal_anual, recalcular_fiscal_fifo
from app.services.reconciliador import ejecutar_reconciliacion
from app.services.sincronizador_api import ejecutar_sincronizacion_completa

cli = typer.Typer(
    name="binancex",
    help="Bóveda documental inmutable y motor fiscal AEAT (FIFO) para Binance.",
    no_args_is_help=True,
)


@cli.command("sincronizar-api")
def cmd_sincronizar_api(
    desde: Optional[str] = typer.Option(None, "--desde", help="Fecha inicial YYYY-MM-DD (por defecto .env)."),
    sin_spot: bool = typer.Option(False, "--sin-spot", help="Omitir descarga de myTrades Spot."),
    sin_earn: bool = typer.Option(False, "--sin-earn", help="Omitir historial Simple Earn."),
    sin_fiat: bool = typer.Option(False, "--sin-fiat", help="Omitir pedidos y pagos Fiat."),
) -> None:
    """Extrae el historial completo mediante API Key Read-Only de Binance."""
    inicializar_bd()
    with SessionLocal() as db, ClienteBinance() as cliente:
        res = ejecutar_sincronizacion_completa(
            db,
            cliente,
            fecha_inicio=desde,
            incluir_spot=not sin_spot,
            incluir_earn=not sin_earn,
            incluir_fiat=not sin_fiat,
        )
    typer.echo(f"Sincronización finalizada. Eventos nuevos: {res['total_nuevos']}")
    for dom, cant in res["resumen_por_dominio"].items():
        typer.echo(f"  - {dom}: {cant}")
    for adv in res["advertencias"]:
        typer.echo(f"  [AVISO] {adv}")


@cli.command("importar-csv")
def cmd_importar_csv(
    ruta: Path = typer.Argument(..., exists=True, help="Archivo .csv/.zip/.tar.gz o carpeta con extractos."),
) -> None:
    """Ingesta extractos anuales ('Generar todos los extractos') en la bóveda y SQLite."""
    inicializar_bd()
    archivos = (
        sorted(p for p in ruta.rglob("*") if p.is_file() and p.suffix.lower() in {".csv", ".zip", ".gz", ".tgz"})
        if ruta.is_dir()
        else [ruta]
    )
    if not archivos:
        typer.echo("No se encontraron archivos .csv, .zip o .tar.gz en la ruta indicada.")
        raise typer.Exit(code=1)

    total_filas = 0
    with SessionLocal() as db:
        for fichero in archivos:
            res = importar_archivo_extracto(db, fichero.name, fichero.read_bytes())
            total_filas += res["filas_nuevas"]
            typer.echo(
                f"{fichero.name}: {res['filas_nuevas']} filas nuevas, "
                f"{res['filas_duplicadas_omitidas']} omitidas."
            )
    typer.echo(f"Importación completada. Total filas nuevas: {total_filas}")


@cli.command("procesar-todo")
def cmd_procesar_todo(
    sin_red: bool = typer.Option(False, "--sin-red", help="Usar únicamente caché local y pares EUR directos."),
) -> None:
    """Reconcilia API+CSV, valora en EUR, recalcula FIFO AEAT y verifica el cuadre."""
    inicializar_bd()
    with SessionLocal() as db:
        rec = ejecutar_reconciliacion(db)
        typer.echo(
            f"Reconciliación: {rec['total_unificadas']} unificadas "
            f"(conciliadas={rec['conciliadas_api_csv']}, solo_api={rec['solo_api']}, solo_csv={rec['solo_csv']})."
        )
        with ClienteBinance() as cliente:
            val = valorar_transacciones_eur(db, cliente_binance=cliente, permitir_red=not sin_red)
        typer.echo(f"Valoración EUR: {val['valoradas_eur']} valoradas, {val['sin_cotizacion']} sin cotización.")
        fifo = recalcular_fiscal_fifo(db)
        typer.echo(
            f"Motor FIFO AEAT: {fifo['total_transmisiones_fifo']} transmisiones, "
            f"{fifo['huecos_fifo']} huecos FIFO."
        )
        resumen = obtener_resumen_fiscal_anual(db)
        typer.echo(
            f"Resultado neto histórico: {resumen['ganancia_patrimonial_neta_eur']} EUR | "
            f"Earn: {resumen['ingresos_earn_eur']} EUR | Fees: {resumen['comisiones_totales_eur']} EUR"
        )


@cli.command("exportar")
def cmd_exportar(
    anio: Optional[int] = typer.Option(None, "--anio", help="Año fiscal específico (ej. 2025)."),
    destino: Optional[Path] = typer.Option(None, "--destino", help="Carpeta de salida."),
) -> None:
    """Genera los 10 informes equivalentes a Summ en XLSX, ZIP de CSVs y HTML."""
    inicializar_bd()
    with SessionLocal() as db:
        rutas = exportar_paquete_completo_en_disco(db, destino=destino, anio=anio)
    for clave, path in rutas.items():
        typer.echo(f"Generado [{clave}]: {path}")


@cli.command("verificar-boveda")
def cmd_verificar_boveda() -> None:
    """Comprueba integridad SQLite WAL (PRAGMA integrity_check) y hashes SHA-256."""
    cfg = obtener_configuracion()
    inicializar_bd()
    with SessionLocal() as db:
        sql_ok = verificar_integridad_sqlite(db)
        boveda_ok = verificar_integridad_boveda(db)
    typer.echo(f"SQLite ({cfg.DATABASE_URL}): {sql_ok}")
    typer.echo(f"Bóveda SHA-256 ({cfg.RUTA_BOVEDA}): {boveda_ok}")
    if not (sql_ok["ok"] and boveda_ok["ok"]):
        raise typer.Exit(code=1)


if __name__ == "__main__":
    cli()
