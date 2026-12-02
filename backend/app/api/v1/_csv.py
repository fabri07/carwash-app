"""Piezas comunes de los CSV de la API (caja y costos): importes en pesos con coma y escape de
fórmulas para quien los abre en una planilla (M9)."""

#: Una celda que arranca con esto se ejecuta como fórmula en Excel o Sheets.
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def safe(text: str) -> str:
    """Neutraliza una celda de texto libre que arrancaría como fórmula."""
    return "'" + text if text.startswith(FORMULA_PREFIXES) else text


def pesos(cents: int) -> str:
    """`123456` → `1234,56`: enteros de punta a punta, la coma es solo presentación (M9)."""
    whole, rest = divmod(abs(cents), 100)
    return f"{'-' if cents < 0 else ''}{whole},{rest:02d}"
