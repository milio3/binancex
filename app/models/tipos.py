"""Tipos personalizados de SQLAlchemy para precisión decimal exacta."""

from decimal import Decimal
from typing import Any

from sqlalchemy.types import Text, TypeDecorator


def normalizar_decimal_str(valor: Decimal | str | int) -> str:
    """Formatea un Decimal a cadena exacta sin ceros finales ni notación científica."""
    dec = valor if isinstance(valor, Decimal) else Decimal(str(valor))
    if dec == Decimal("0"):
        return "0"
    texto = format(dec.normalize(), "f") if dec != 0 else "0"
    if "." in texto:
        texto = texto.rstrip("0").rstrip(".")
    return "0" if texto in {"", "-0"} else texto


class DecimalExacto(TypeDecorator[Decimal]):
    """Almacena importes financieros como TEXT preservando precisión arbitraria Decimal."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> str | None:
        if value is None:
            return None
        return normalizar_decimal_str(value)

    def process_result_value(self, value: Any, dialect: Any) -> Decimal | None:
        if value is None:
            return None
        return Decimal(str(value))
