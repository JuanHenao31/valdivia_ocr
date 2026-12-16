"""Semáforo único de los Excel entregables (planillas, remisiones y liquidaciones).

- Blanco: dato oficial o verificado; el cliente no hace nada.
- Amarillo claro: dato probable (confianza baja, lecturas distintas, candidato sugerido).
- Ámbar + nota: vacío, ilegible, descuadre o fuera del catálogo; revisión obligatoria.
"""

import re
from datetime import date, datetime, timedelta, timezone

from openpyxl.comments import Comment
from openpyxl.styles import PatternFill

from app.core.config import settings

CLARO_FILL = PatternFill(start_color="FFF9C4", end_color="FFF9C4", fill_type="solid")
AMBAR_FILL = PatternFill(start_color="FFC000", end_color="FFC000", fill_type="solid")

NOTA_VACIO = "Dato vacío o ilegible en el soporte. Completar según el documento físico."

_COLOMBIA = timezone(timedelta(hours=-5))  # sin horario de verano; el contenedor corre en UTC
_PLACA = re.compile(r"[A-Z]{3}\d{3}")


class Marcas(set):
    """Columnas a revisar de una fila. Es un set (add/update marcan en claro) que además
    recuerda cuáles son ámbar y las notas. El ámbar nunca se degrada a claro."""

    def __init__(self, *args) -> None:
        super().__init__(*args)
        self.ambares: set[str] = set()
        self.notas: dict[str, list[str]] = {}

    def claro(self, key: str, nota: str | None = None) -> None:
        self.add(key)
        if nota and nota not in self.notas.setdefault(key, []):
            self.notas[key].append(nota)

    def ambar(self, key: str, nota: str) -> None:
        self.claro(key, nota)
        self.ambares.add(key)

    def discard(self, key: str) -> None:
        super().discard(key)
        self.ambares.discard(key)
        self.notas.pop(key, None)

    def heredar(self, otra: "Marcas", key: str) -> None:
        """Copia la marca `key` de otra fila/hoja con su nivel y sus notas."""
        self.add(key)
        if key in otra.ambares:
            self.ambares.add(key)
        for nota in otra.notas.get(key, []):
            self.claro(key, nota)

    def campo(self, key: str, value, dudoso: bool) -> None:
        """Regla común: vacío -> ámbar; con valor pero dudoso -> claro."""
        if value in (None, ""):
            self.ambar(key, NOTA_VACIO)
        elif dudoso:
            self.claro(key)

    def pintar(self, cell, key: str) -> bool:
        """Aplica color y nota a la celda. Devuelve True si quedó en ámbar."""
        es_ambar = key in self.ambares
        cell.fill = AMBAR_FILL if es_ambar else CLARO_FILL
        if self.notas.get(key):
            cell.comment = Comment("\n".join(self.notas[key]), "Revisión OCR", width=320, height=120)
        return es_ambar


def placa_valida(placa: str) -> bool:
    """Formato colombiano de vehículo de carga: tres letras y tres números."""
    return bool(_PLACA.fullmatch(placa))


def hoy() -> date:
    return datetime.now(_COLOMBIA).date()


def fecha_fuera_de_periodo(fecha: date | None) -> str | None:
    """Nota si la fecha es futura o anterior a la ventana aceptada; None si es válida o no hay."""
    if fecha is None:
        return None
    if fecha > hoy():
        return f"Fecha futura: {fecha:%d/%m/%Y}."
    dias = settings.fecha_max_antiguedad_dias
    if fecha < hoy() - timedelta(days=dias):
        return f"Fecha fuera del periodo de corte: {fecha:%d/%m/%Y} tiene más de {dias} días."
    return None
