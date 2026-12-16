"""Maestro de trabajadores de Valdivia, cargado UNA vez en memoria al importar.

Fuente: app/data/trabajadores.json (generado con scripts/build_trabajadores_data.py desde el
Excel que entrega Valdivia). Si el JSON aún no existe, el maestro queda vacío.
"""

import json
from pathlib import Path

_PATH = Path(__file__).resolve().parent.parent / "data" / "trabajadores.json"

# [{"nombre": str, "cedula": str | None, "fincas": [str, ...]}, ...]
TRABAJADORES: list[dict] = (
    json.loads(_PATH.read_text(encoding="utf-8"))["trabajadores"] if _PATH.exists() else []
)
