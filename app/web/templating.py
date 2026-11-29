"""Configuración compartida de plantillas Jinja2 y filtros de presentación."""

from decimal import Decimal
from typing import Any

from fastapi.templating import Jinja2Templates

from app.models.tipos import normalizar_decimal_str


def formatear_decimal_ui(valor: Any) -> str:
    """Convierte un valor numérico o Decimal a texto decimal plano sin notación científica."""
    if valor is None:
        return ""
    if isinstance(valor, Decimal):
        return normalizar_decimal_str(valor)
    texto = str(valor).strip()
    if not texto:
        return ""
    return normalizar_decimal_str(texto)


templates = Jinja2Templates(directory="app/web/templates")
templates.env.filters["num"] = formatear_decimal_ui
