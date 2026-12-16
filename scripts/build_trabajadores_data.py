"""Convierte el Excel de trabajadores de Valdivia -> app/data/trabajadores.json.

El servicio carga ese JSON una sola vez en memoria (app/domain/trabajador_data.py).
Volver a correr solo cuando Valdivia entregue un maestro nuevo:

    python scripts/build_trabajadores_data.py "business/<archivo>.xlsx"

Busca en cada hoja una fila de encabezados con nombre y cédula (la finca es opcional por hoja).
"""

import json
import sys
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.services.catalog_service import DEFAULT_CATALOG, normalize  # noqa: E402
from app.services.trabajador_service import solo_digitos  # noqa: E402

OUT = ROOT / "app" / "data" / "trabajadores.json"
FILAS_ENCABEZADO = 20  # el encabezado puede venir debajo de títulos

ENCABEZADOS = {
    "nombre": {"NOMBRE", "NOMBRES", "NOMBRE COMPLETO", "NOMBRES Y APELLIDOS", "NOMBRE Y APELLIDO",
               "NOMBRE Y APELLIDOS", "APELLIDOS Y NOMBRES", "TRABAJADOR", "NOMBRE TRABAJADOR",
               "NOMBRE DEL TRABAJADOR", "EMPLEADO", "NOMBRE EMPLEADO", "NOMBRE DEL EMPLEADO", "PERSONAL"},
    "apellido": {"APELLIDO", "APELLIDOS", "PRIMER APELLIDO"},
    "apellido2": {"SEGUNDO APELLIDO"},
    "nombre2": {"SEGUNDO NOMBRE"},
    "cedula": {"CEDULA", "CEDULA DE CIUDADANIA", "CC", "C C", "DOCUMENTO", "NO DOCUMENTO", "N DOCUMENTO",
               "NUMERO DOCUMENTO", "NUMERO DE DOCUMENTO", "DOCUMENTO DE IDENTIDAD", "IDENTIFICACION",
               "NUMERO DE IDENTIFICACION", "NO IDENTIFICACION", "NUMERO DE CEDULA", "NO CEDULA"},
    "finca": {"FINCA", "NOMBRE FINCA", "FINCA ASIGNADA", "PREDIO", "SEDE"},
}
ENCABEZADOS["nombre"].add("PRIMER NOMBRE")


def detectar_columnas(fila) -> dict[str, int]:
    cols: dict[str, int] = {}
    for i, celda in enumerate(fila):
        texto = normalize(celda)
        for campo, nombres in ENCABEZADOS.items():
            if texto in nombres:
                cols.setdefault(campo, i)
    return cols


def _cedula(v) -> str | None:
    if isinstance(v, float):  # Excel guarda 123 como 123.0
        v = int(v)
    return solo_digitos(v)


def leer(wb) -> tuple[list[dict], list[str]]:
    """-> (trabajadores, avisos). Lanza ValueError si ninguna hoja tiene nombre y cédula."""
    por_clave: dict[str, dict] = {}
    avisos: list[str] = []
    hojas = 0
    for ws in wb:
        filas = list(ws.iter_rows(values_only=True))
        inicio = next((i for i, f in enumerate(filas[:FILAS_ENCABEZADO])
                       if {"nombre", "cedula"} <= detectar_columnas(f).keys()), None)
        if inicio is None:
            avisos.append(f"Hoja '{ws.title}': ignorada, sin encabezados de nombre y cédula.")
            continue
        hojas += 1
        cols = detectar_columnas(filas[inicio])
        if "finca" not in cols:
            avisos.append(f"Hoja '{ws.title}': sin columna de finca; no se detectarán préstamos.")
        for n, fila in enumerate(filas[inicio + 1:], inicio + 2):
            def get(campo, fila=fila):
                return fila[cols[campo]] if campo in cols else None

            partes = (str(get(c) or "") for c in ("nombre", "nombre2", "apellido", "apellido2"))
            nombre = " ".join(" ".join(partes).upper().split())
            if not nombre:
                continue
            cedula, finca = _cedula(get("cedula")), get("finca")
            if not cedula:
                avisos.append(f"Hoja '{ws.title}' fila {n}: trabajador sin cédula.")
            if finca:
                m = DEFAULT_CATALOG.match_finca(str(finca))
                if m.score >= 95:
                    finca = m.oficial
                else:
                    finca = " ".join(str(finca).upper().split())
                    avisos.append(f"Hoja '{ws.title}' fila {n}: finca '{finca}' no está en el diccionario.")
            clave = cedula or f"{normalize(nombre)}|{finca}"
            t = por_clave.setdefault(clave, {"nombre": nombre, "cedula": cedula, "fincas": []})
            if normalize(t["nombre"]) != normalize(nombre):
                avisos.append(f"Hoja '{ws.title}' fila {n}: cédula repetida con otro nombre; se conserva el primero.")
            if finca and finca not in t["fincas"]:
                t["fincas"].append(finca)
    if not hojas:
        raise ValueError("No se encontraron encabezados de nombre y cédula en ninguna hoja "
                         f"(primeras {FILAS_ENCABEZADO} filas). Agregue el encabezado real a ENCABEZADOS.")
    if not por_clave:
        raise ValueError("Se encontraron los encabezados, pero no hay trabajadores debajo.")
    return sorted(por_clave.values(), key=lambda t: t["nombre"]), avisos


def main(src: Path) -> None:
    wb = load_workbook(src, read_only=True, data_only=True)
    trabajadores, avisos = leer(wb)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"fuente": src.name, "trabajadores": trabajadores}, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    for a in avisos:
        print("AVISO:", a)
    print(f"{OUT}: {len(trabajadores)} trabajadores, {len(avisos)} avisos")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit('Uso: python scripts/build_trabajadores_data.py "<archivo>.xlsx"')
    try:
        main(Path(sys.argv[1]))
    except (ValueError, FileNotFoundError) as e:
        sys.exit(f"ERROR: {e}")
