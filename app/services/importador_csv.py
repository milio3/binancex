"""Importador de extractos anuales CSV / ZIP / TAR.GZ ('Generar todos los extractos')."""

from collections import defaultdict
import csv
from datetime import UTC, datetime, timedelta
import hashlib
import io
import re
import tarfile
from typing import Iterable
import zipfile

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.transacciones import ApunteCsvMayor
from app.services.boveda_documental import actualizar_conteo_archivo, archivar_bytes_en_boveda


def _extraer_offset_utc_archivo(nombre_archivo: str) -> timedelta:
    """Detecta un offset fijo tipo '(UTC+2)' o '(UTC-5)' en el nombre del CSV exportado."""
    coinc = re.search(r"\(UTC([+-]\d{1,2})(?::(\d{2}))?\)", nombre_archivo, re.IGNORECASE)
    if not coinc:
        return timedelta(0)
    horas = int(coinc.group(1))
    minutos = int(coinc.group(2) or 0)
    if horas < 0:
        minutos = -minutos
    return timedelta(hours=horas, minutes=minutos)


def _parsear_fecha_csv_utc(valor: str, offset_origen: timedelta = timedelta(0)) -> datetime:
    texto = valor.strip().replace("/", "-")
    if texto.endswith("Z"):
        texto = texto[:-1]
    dt: datetime | None = None
    for fmt in (
        "%Y-%m-%d %H:%M:%S.%f",
        "%Y-%m-%d %H:%M:%S",
        "%y-%m-%d %H:%M:%S.%f",
        "%y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S",
    ):
        try:
            dt = datetime.strptime(texto, fmt)
            break
        except ValueError:
            continue
    if dt is None:
        dt = datetime.fromisoformat(texto).astimezone(UTC).replace(tzinfo=None)
    return dt - offset_origen


def _iterar_csv_desde_bytes(nombre_archivo: str, contenido: bytes) -> Iterable[tuple[str, bytes]]:
    """Extrae en streaming todos los CSV contenidos en un .csv, .zip o .tar.gz."""
    nombre_lower = nombre_archivo.lower()
    if nombre_lower.endswith(".csv"):
        yield nombre_archivo, contenido
        return

    if nombre_lower.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(contenido), "r") as zf:
            for miembro in zf.infolist():
                if not miembro.is_dir() and miembro.filename.lower().endswith(".csv"):
                    yield miembro.filename, zf.read(miembro.filename)
        return

    if nombre_lower.endswith((".tar.gz", ".tgz", ".tar")):
        modo = "r:gz" if nombre_lower.endswith((".tar.gz", ".tgz")) else "r:"
        with tarfile.open(fileobj=io.BytesIO(contenido), mode=modo) as tf:
            for miembro in tf.getmembers():
                if miembro.isfile() and miembro.name.lower().endswith(".csv"):
                    extraido = tf.extractfile(miembro)
                    if extraido is not None:
                        yield miembro.name, extraido.read()
        return

    raise ValueError(f"Formato no soportado para '{nombre_archivo}'. Usa .csv, .zip o .tar.gz.")


def _leer_filas_csv(contenido_csv: bytes) -> list[dict[str, str]]:
    """Decodifica UTF-8 (con o sin BOM) y normaliza cabeceras de extractos Binance."""
    texto = contenido_csv.decode("utf-8-sig", errors="replace").strip()
    if not texto:
        return []
    primera_linea = texto.splitlines()[0]
    delimitador = ";" if primera_linea.count(";") > primera_linea.count(",") else ","
    lector = csv.DictReader(io.StringIO(texto), delimiter=delimitador)
    filas: list[dict[str, str]] = []
    for fila in lector:
        limpia = {(k or "").strip(): (v or "").strip() for k, v in fila.items() if k is not None}
        if any(limpia.values()):
            filas.append(limpia)
    return filas


def _asignar_grupos_mayor(db: Session) -> int:
    """Agrupa deterministamente apuntes multi-fila del Libro Mayor por segundo y operación."""
    apuntes = db.scalars(
        select(ApunteCsvMayor).order_by(ApunteCsvMayor.fecha_utc.asc(), ApunteCsvMayor.id.asc())
    ).all()
    if not apuntes:
        return 0

    operaciones_spot = {
        "buy",
        "sell",
        "transaction buy",
        "transaction sold",
        "transaction spend",
        "transaction revenue",
        "fee",
        "transaction fee",
    }
    operaciones_convert = {
        "binance convert",
        "convert",
        "leveraged token redemption",
        "leveraged coin consolidation",
        "token swap - redenomination/rebranding",
    }
    operaciones_polvo = {"small assets exchange bnb"}

    cubos: dict[tuple[str, str, str], list[ApunteCsvMayor]] = defaultdict(list)
    converts_por_cuenta: dict[str, list[ApunteCsvMayor]] = defaultdict(list)
    grupos_asignados = 0

    for apunte in apuntes:
        op_norm = apunte.operacion.strip().lower()
        seg = apunte.fecha_utc.strftime("%Y-%m-%d %H:%M:%S")
        if op_norm in operaciones_convert:
            converts_por_cuenta[apunte.cuenta.strip().upper()].append(apunte)
            continue
        if op_norm in operaciones_spot:
            tipo_cubo = "SPOT"
        elif op_norm in operaciones_polvo:
            tipo_cubo = "DUST"
        else:
            tipo_cubo = f"SINGLE:{apunte.id}"
        cubos[(seg, apunte.cuenta.strip().upper(), tipo_cubo)].append(apunte)

    for (seg, cuenta, tipo_cubo), lista in cubos.items():
        id_grupo = f"{tipo_cubo}:{cuenta}:{seg}"
        for apunte in lista:
            apunte.id_grupo_mayor = id_grupo
        grupos_asignados += 1

    # Emparejar Binance Convert / Swaps incluso cuando las patas + y - están a 1-3 segundos de distancia
    for cuenta, lista_conv in converts_por_cuenta.items():
        lista_conv.sort(key=lambda a: (a.fecha_utc, a.id))
        grupo_actual: list[ApunteCsvMayor] = []
        for apunte in lista_conv:
            if not grupo_actual:
                grupo_actual = [apunte]
                continue
            prev = grupo_actual[-1]
            diff_seg = (apunte.fecha_utc - prev.fecha_utc).total_seconds()
            op_misma = apunte.operacion.strip().lower() == prev.operacion.strip().lower()
            tiene_pos = any(x.variacion > 0 for x in grupo_actual)
            tiene_neg = any(x.variacion < 0 for x in grupo_actual)
            falta_opuesta = (apunte.variacion > 0 and not tiene_pos) or (apunte.variacion < 0 and not tiene_neg)
            if op_misma and (diff_seg == 0 or (diff_seg <= 3 and falta_opuesta)):
                grupo_actual.append(apunte)
            else:
                id_g = f"CONVERT:{cuenta}:{grupo_actual[0].fecha_utc.strftime('%Y-%m-%d %H:%M:%S')}:{grupo_actual[0].id}"
                for x in grupo_actual:
                    x.id_grupo_mayor = id_g
                grupos_asignados += 1
                grupo_actual = [apunte]
        if grupo_actual:
            id_g = f"CONVERT:{cuenta}:{grupo_actual[0].fecha_utc.strftime('%Y-%m-%d %H:%M:%S')}:{grupo_actual[0].id}"
            for x in grupo_actual:
                x.id_grupo_mayor = id_g
            grupos_asignados += 1

    db.flush()
    return grupos_asignados


def importar_archivo_extracto(
    db: Session,
    nombre_archivo: str,
    contenido: bytes,
) -> dict[str, int]:
    """Custodia el archivo original en la bóveda e ingesta todas sus filas CSV en SQLite."""
    registro_boveda, es_archivo_nuevo = archivar_bytes_en_boveda(
        db=db,
        contenido=contenido,
        nombre_archivo=nombre_archivo,
        tipo_origen="CSV_MAYOR",
        subcarpeta="csv_mayor",
    )

    if not es_archivo_nuevo:
        return {
            "archivos_procesados": 0,
            "filas_nuevas": 0,
            "filas_duplicadas_omitidas": registro_boveda.registros_detectados,
            "grupos_creados": 0,
        }

    filas_nuevas = 0
    filas_duplicadas = 0
    fechas_vistas: list[datetime] = []
    contador_ocurrencias: dict[str, int] = defaultdict(int)

    offset_csv = _extraer_offset_utc_archivo(nombre_archivo)

    for nombre_csv, bytes_csv in _iterar_csv_desde_bytes(nombre_archivo, contenido):
        offset_efectivo = _extraer_offset_utc_archivo(nombre_csv)
        if offset_efectivo == timedelta(0):
            offset_efectivo = offset_csv
        filas = _leer_filas_csv(bytes_csv)
        for fila in filas:
            utc_str = (
                fila.get("UTC_Time")
                or fila.get("Date(UTC)")
                or fila.get("Time")
                or fila.get("Tiempo")
            )
            moneda = (fila.get("Coin") or fila.get("Asset") or fila.get("Moneda") or "").upper()
            variacion_str = fila.get("Change") or fila.get("Amount") or fila.get("Cambio")
            operacion = (
                fila.get("Operation")
                or fila.get("Type")
                or fila.get("Operación")
                or fila.get("Operacion")
                or ""
            )
            cuenta = fila.get("Account") or fila.get("Cuenta") or "Spot"
            observacion = fila.get("Remark") or fila.get("Observación") or fila.get("Observacion") or ""
            user_id = fila.get("User_ID") or fila.get("User ID") or fila.get("ID de usuario") or None

            if not utc_str or not moneda or variacion_str is None:
                continue

            fecha_utc = _parsear_fecha_csv_utc(utc_str, offset_origen=offset_efectivo)
            fechas_vistas.append(fecha_utc)

            clave_base = f"{fecha_utc.isoformat()}|{cuenta}|{operacion}|{moneda}|{variacion_str}|{observacion}"
            contador_ocurrencias[clave_base] += 1
            indice_occ = contador_ocurrencias[clave_base]
            hash_fila = hashlib.sha256(f"{clave_base}#{indice_occ}".encode("utf-8")).hexdigest()

            existe = db.scalar(select(ApunteCsvMayor.id).where(ApunteCsvMayor.hash_fila == hash_fila))
            if existe is not None:
                filas_duplicadas += 1
                continue

            apunte = ApunteCsvMayor(
                archivo_boveda_id=registro_boveda.id,
                hash_fila=hash_fila,
                user_id_binance=user_id,
                fecha_utc=fecha_utc,
                cuenta=cuenta,
                operacion=operacion,
                moneda=moneda,
                variacion=variacion_str,  # DecimalExacto lo convierte a Decimal
                observacion=observacion or None,
                conciliado=False,
            )
            db.add(apunte)
            filas_nuevas += 1

    if fechas_vistas:
        registro_boveda.rango_desde_utc = min(fechas_vistas).isoformat()
        registro_boveda.rango_hasta_utc = max(fechas_vistas).isoformat()
    actualizar_conteo_archivo(db, registro_boveda.id, filas_nuevas + filas_duplicadas)

    grupos = _asignar_grupos_mayor(db)
    db.commit()
    return {
        "archivos_procesados": 1,
        "filas_nuevas": filas_nuevas,
        "filas_duplicadas_omitidas": filas_duplicadas,
        "grupos_creados": grupos,
    }
