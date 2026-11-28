"""Bóveda documental inmutable con custodia de originales y manifiesto SHA-256."""

import hashlib
import json
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import ahora_madrid, obtener_configuracion
from app.models.boveda import ArchivoBoveda


def calcular_sha256_bytes(contenido: bytes) -> str:
    """Calcula el resumen criptográfico SHA-256 en hexadecimal."""
    return hashlib.sha256(contenido).hexdigest()


def calcular_sha256_archivo(ruta: Path) -> str:
    """Calcula el SHA-256 en bloques para no saturar memoria en archivos grandes."""
    resumen = hashlib.sha256()
    with ruta.open("rb") as fichero:
        while bloque := fichero.read(65536):
            resumen.update(bloque)
    return resumen.hexdigest()


def _actualizar_manifiesto_json(db: Session, ruta_boveda: Path) -> Path:
    """Regenera el archivo manifiesto_sha256.json con el inventario completo de la bóveda."""
    registros = db.scalars(select(ArchivoBoveda).order_by(ArchivoBoveda.id.asc())).all()
    payload = {
        "generado_en_madrid": ahora_madrid().isoformat(),
        "total_archivos": len(registros),
        "archivos": [
            {
                "id": reg.id,
                "tipo_origen": reg.tipo_origen,
                "nombre_archivo": reg.nombre_archivo,
                "ruta_relativa": reg.ruta_relativa,
                "sha256": reg.sha256,
                "tamano_bytes": reg.tamano_bytes,
                "rango_desde_utc": reg.rango_desde_utc,
                "rango_hasta_utc": reg.rango_hasta_utc,
                "registros_detectados": reg.registros_detectados,
                "creado_en_madrid": reg.creado_en_madrid,
            }
            for reg in registros
        ],
    }
    ruta_manifiesto = ruta_boveda / "manifiesto_sha256.json"
    ruta_manifiesto.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return ruta_manifiesto


def archivar_bytes_en_boveda(
    db: Session,
    contenido: bytes,
    nombre_archivo: str,
    tipo_origen: str,
    subcarpeta: str,
    rango_desde_utc: str | None = None,
    rango_hasta_utc: str | None = None,
    registros_detectados: int = 0,
) -> tuple[ArchivoBoveda, bool]:
    """Custodia un artefacto crudo en la bóveda y retorna (registro, es_nuevo)."""
    cfg = obtener_configuracion()
    cfg.asegurar_directorios()

    sha256 = calcular_sha256_bytes(contenido)
    existente = db.scalar(
        select(ArchivoBoveda).where(
            ArchivoBoveda.sha256 == sha256,
            ArchivoBoveda.tipo_origen == tipo_origen,
        )
    )
    if existente is not None:
        return existente, False

    marca_tiempo = ahora_madrid().strftime("%Y%m%d_%H%M%S")
    nombre_limpio = Path(nombre_archivo).name.replace(" ", "_")
    ruta_relativa = f"{subcarpeta}/{marca_tiempo}_{sha256[:10]}_{nombre_limpio}"
    ruta_destino = cfg.RUTA_BOVEDA / ruta_relativa
    ruta_destino.parent.mkdir(parents=True, exist_ok=True)
    ruta_destino.write_bytes(contenido)

    registro = ArchivoBoveda(
        tipo_origen=tipo_origen,
        nombre_archivo=nombre_archivo,
        ruta_relativa=ruta_relativa,
        sha256=sha256,
        tamano_bytes=len(contenido),
        rango_desde_utc=rango_desde_utc,
        rango_hasta_utc=rango_hasta_utc,
        registros_detectados=registros_detectados,
        creado_en_madrid=ahora_madrid().isoformat(),
    )
    db.add(registro)
    db.flush()
    _actualizar_manifiesto_json(db, cfg.RUTA_BOVEDA)
    return registro, True


def archivar_json_api(
    db: Session,
    dominio: str,
    etiqueta: str,
    datos: Any,
    rango_desde_utc: str | None = None,
    rango_hasta_utc: str | None = None,
) -> ArchivoBoveda:
    """Serializa y custodia una respuesta JSON cruda de Binance en la bóveda."""
    contenido = json.dumps(datos, ensure_ascii=False, indent=2).encode("utf-8")
    total = len(datos) if isinstance(datos, list) else 1
    nombre = f"{dominio.lower()}_{etiqueta}.json"
    registro, _ = archivar_bytes_en_boveda(
        db=db,
        contenido=contenido,
        nombre_archivo=nombre,
        tipo_origen="API_JSON",
        subcarpeta=f"api_json/{dominio.lower()}",
        rango_desde_utc=rango_desde_utc,
        rango_hasta_utc=rango_hasta_utc,
        registros_detectados=total,
    )
    return registro


def actualizar_conteo_archivo(db: Session, archivo_id: int, registros_detectados: int) -> None:
    """Actualiza el número de registros detectados en un artefacto y refresca el manifiesto."""
    cfg = obtener_configuracion()
    registro = db.get(ArchivoBoveda, archivo_id)
    if registro is not None:
        registro.registros_detectados = registros_detectados
        db.flush()
        _actualizar_manifiesto_json(db, cfg.RUTA_BOVEDA)


def verificar_integridad_boveda(db: Session) -> dict[str, Any]:
    """Comprueba en disco el SHA-256 de todos los archivos registrados en la bóveda."""
    cfg = obtener_configuracion()
    archivos = db.scalars(select(ArchivoBoveda).order_by(ArchivoBoveda.id.asc())).all()
    faltantes: list[str] = []
    corruptos: list[str] = []
    verificados = 0

    for archivo in archivos:
        ruta = cfg.RUTA_BOVEDA / archivo.ruta_relativa
        if not ruta.exists():
            faltantes.append(archivo.ruta_relativa)
            continue
        hash_actual = calcular_sha256_archivo(ruta)
        if hash_actual != archivo.sha256:
            corruptos.append(archivo.ruta_relativa)
            continue
        verificados += 1

    return {
        "total_registrados": len(archivos),
        "verificados_ok": verificados,
        "faltantes": faltantes,
        "corruptos": corruptos,
        "ok": len(faltantes) == 0 and len(corruptos) == 0,
    }
