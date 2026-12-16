"""Proceso 1 — planillas "Control Diario de Trabajo" -> Excel 1 (carga al CRM, "Mano de obra").

Excel generado de cero (no hay plantilla): una fila por trabajador-labor con las columnas que
pide el formulario del CRM (Fecha labor, Personal, Lote, Labor, Modalidad, Jor, Rend, Und,
Vr Unit, Total, Observaciones) + Finca, Cédula y Archivo origen (trazabilidad).

Reglas:
- Fecha labor = Año + Semana (%U, domingo primer día) + día de la semana. Si no hay semana,
  NO se adivina el mes: queda vacía y en ámbar.
- Modalidad = "Contrato" si hay cantidad a contrato ("11 hectáreas x 85.000"), si no "Jornal".
- Total = fórmula (Rend x Vr Unit en contrato, Jor x Vr Unit en jornal). Si difiere del total
  escrito en la planilla, se marca en ámbar con ambos valores.
- "?" o ilegible -> vacío + ámbar. Confianza baja o lecturas distintas -> amarillo claro. Duplicados (cédula + fecha + labor) -> señalados.
- Finca y Labor se contrastan con el diccionario de Valdivia (app/data/labores_por_finca.json):
  coincidencia alta -> nombre oficial; media o ambigua -> oficial en claro; baja -> lo leído en ámbar.
- Nombre y cédula se cruzan con el maestro de trabajadores (trabajador_service), si está cargado.
- Colores y notas: app/services/semaforo.py.
"""

import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Font

from app.core.config import settings
from app.domain.models import Exception_, OCRResult
from app.infrastructure.aprendizaje import DEFAULT_APRENDIZAJE, Aprendizaje
from app.infrastructure.files import UploadedDoc
from app.services.catalog_service import DEFAULT_CATALOG, LaborCatalog, normalize
from app.services.excel_service import to_int
from app.services.ocr_service import PLANILLA_SCHEMA, OCRService
from app.services.resultados import PhotoResult, analizar_en_paralelo, primer_fallo
from app.services.semaforo import Marcas, fecha_fuera_de_periodo
from app.services.trabajador_service import DEFAULT_TRABAJADORES, TrabajadorCatalog, solo_digitos
from app.services.validation_service import JevValidationService

COLUMNS = [
    ("fecha", "Fecha labor"),
    ("finca", "Finca"),
    ("personal", "Personal"),
    ("cedula", "Cédula"),
    ("lote", "Lote"),
    ("labor", "Labor"),
    ("modalidad", "Modalidad"),
    ("jor", "Jor"),
    ("rend", "Rend"),
    ("und", "Und"),
    ("vr_unit", "Vr Unit"),
    ("total", "Total"),
    ("observaciones", "Observaciones"),
    ("archivo", "Archivo origen"),
]
HOJA = "Mano de obra"
# Columna oculta que enlaza cada fila con lo que leyó el OCR (Cargar Excel Corregido).
ID_TITULO = "ID fila"
CAMPOS_APRENDIBLES = ("finca", "labor", "personal", "cedula")
COL = {key: chr(ord("A") + i) for i, (key, _) in enumerate(COLUMNS)}

SYSTEM_PROMPT = (
    "Eres un asistente de digitación de planillas manuscritas de trabajadores de fincas "
    "colombianas (empresa Valdivia). Devuelves SIEMPRE JSON. NUNCA inventes valores: si algo "
    "no aparece, es '?' o no es legible, usa null y confianza baja. Confianza 0-100 honesta."
)

USER_PROMPT = """La imagen es una planilla "CONTROL DIARIO DE TRABAJO". Devuelve SOLO:

{
  "raw_text": "<transcripción fiel de todo el texto>",
  "finca":   {"valor": "<str MAYUS>", "confianza": <0-100>},
  "anio":    {"valor": <int>, "confianza": <0-100>},
  "semana":  {"valor": <int|null>, "confianza": <0-100>},   // SOLO si está escrito un número de semana
  "dia_semana": {"valor": "LUNES|MARTES|MIERCOLES|JUEVES|VIERNES|SABADO|DOMINGO|null", "confianza": <0-100>},
  "dia_mes": {"valor": <int|null>, "confianza": <0-100>},   // "Viernes 23" -> 23
  "nota":    {"valor": "<texto adicional escrito en la hoja, ej. 'Solo plátano'>", "confianza": <0-100>},
  "filas": [
    {
      "nombre":   {"valor": "<str>", "confianza": <0-100>},
      "cedula":   {"valor": "<solo dígitos>", "confianza": <0-100>},
      "labor":    {"valor": "<str>", "confianza": <0-100>},
      "cultivo":  {"valor": "<str|null>", "confianza": <0-100>},
      "lote":     {"valor": "<str|null>", "confianza": <0-100>},
      "jor":      {"valor": <number|null>, "confianza": <0-100>},  // columna JOR (jornales)
      "rend":     {"valor": <number|null>, "confianza": <0-100>},  // cantidad a contrato: "11x85000" -> 11
      "und":      {"valor": "<str|null>", "confianza": <0-100>},   // unidad del contrato: "Hectáreas"
      "vr_unit":  {"valor": <int|null>, "confianza": <0-100>},     // "11x85000" -> 85000; jornal "63.000" -> 63000
      "total_escrito": {"valor": <int|null>, "confianza": <0-100>} // total escrito: "=935.000" -> 935000
    }
  ]
}

Notas: a veces escriben el día en la casilla equivocada (ej. "SEMANA: Martes 20"): eso es
dia_semana=MARTES, dia_mes=20 y semana=null. Las columnas CANT CONTRATO / VLR UNITARIO suelen tener la expresión "A x B = C":
rend=A, vr_unit=B, total_escrito=C. Si solo hay un valor (jornal, ej. "63.000") es vr_unit
y total_escrito. Si VLR UNITARIO tiene "?" -> null. Una fila por trabajador escrito; ignora
filas vacías. Números como números."""

DIAS = ["DOMINGO", "LUNES", "MARTES", "MIERCOLES", "JUEVES", "VIERNES", "SABADO"]  # orden %U


def _strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


def fecha_from_semana(anio, semana, dia_semana) -> date | None:
    """Año + semana %U (domingo primer día) + día -> fecha. Inversa de strftime('%U')."""
    anio, semana = to_int(anio), to_int(semana)
    if not anio or semana is None or not dia_semana:
        return None
    dia = _strip_accents(str(dia_semana)).upper().strip()
    if dia not in DIAS:
        return None
    jan1 = date(anio, 1, 1)
    first_sunday = jan1 + timedelta(days=(6 - jan1.weekday()) % 7)  # semana 1 arranca aquí
    sunday = first_sunday + timedelta(weeks=semana - 1)
    return sunday + timedelta(days=DIAS.index(dia))


def _val(d: dict | None):
    if not isinstance(d, dict):
        return None
    v = d.get("valor")
    return None if v in ("", "?") else v


def _conf(d: dict | None) -> int:
    try:
        return int((d or {}).get("confianza") or 0)
    except (TypeError, ValueError):
        return 0


def clave_trabajador(nombre, cedula) -> str:
    """Lectura completa (nombre + cédula): un nombre suelto puede ser de varias personas."""
    return f"{normalize(nombre)}|{solo_digitos(cedula) or ''}"


@dataclass
class PlanillaResult:
    xlsx: bytes
    rows: int
    yellow_cells: list[str]
    exceptions: list[Exception_]
    amber_cells: list[str] = field(default_factory=list)  # subconjunto de yellow_cells


class PlanillaService:
    catalog: LaborCatalog = DEFAULT_CATALOG
    trabajadores: TrabajadorCatalog = DEFAULT_TRABAJADORES
    aprendizaje: Aprendizaje = DEFAULT_APRENDIZAJE

    def __init__(self) -> None:
        self.ocr = OCRService()
        self.jev = JevValidationService()

    def _jev_supports(self, raw_text: str, flat: dict) -> dict[str, float]:
        """Valida con Jev cada campo (aplanado 'f{i}_{campo}') contra el raw_text."""
        ocr = OCRResult(tipo="control_diario", raw_text=raw_text,
                        fields={k: {"valor": v} for k, v in flat.items()})
        v = self.jev.validate(ocr)
        return v.supports if v.enabled else {}

    def build_rows(self, data: dict, filename: str) -> tuple[list[dict], list[set], list[Exception_]]:
        """JSON del OCR -> filas para el Excel 1 + columnas a revisar por fila (puro, testeable)."""
        exc: list[Exception_] = []
        thr = settings.ocr_conf_threshold
        finca = _val(data.get("finca"))
        anio, sem = _val(data.get("anio")), _val(data.get("semana"))
        dia_sem, dia_mes = _val(data.get("dia_semana")), to_int(_val(data.get("dia_mes")))

        fecha = fecha_from_semana(anio, sem, dia_sem)
        # Marcas comunes a todas las filas de la hoja (fecha y finca).
        hoja = Marcas()
        if min(_conf(data.get(k)) for k in ("anio", "semana", "dia_semana")) < thr:
            hoja.claro("fecha")
        if fecha is None:
            hoja.ambar("fecha", f"Fecha incompleta: año={anio or '?'}, semana={sem or '?'}, día={dia_sem or '?'} {dia_mes or ''}".rstrip())
            exc.append(Exception_(tipo="Fecha incompleta",
                                  detalle=f"Año={anio} Semana={sem} Día={dia_sem} {dia_mes or ''}: no se puede fijar la fecha sin adivinar",
                                  archivo=filename))
        elif dia_mes and fecha.day != dia_mes:
            hoja.ambar("fecha", f"La semana {sem} da {fecha:%d/%m/%Y}, pero la planilla dice día {dia_mes}.")
            exc.append(Exception_(tipo="Fecha inconsistente",
                                  detalle=f"Semana {sem} + {dia_sem} = {fecha:%d/%m/%Y}, pero la planilla dice día {dia_mes}",
                                  archivo=filename))

        if nota_fecha := fecha_fuera_de_periodo(fecha):
            hoja.ambar("fecha", nota_fecha)
            exc.append(Exception_(tipo="Fecha fuera de periodo", detalle=nota_fecha, archivo=filename))

        if _conf(data.get("finca")) < thr:
            hoja.claro("finca")
        finca_ocr = finca
        finca, finca_oficial = self._check_finca(finca, filename, exc, hoja)

        nota = _val(data.get("nota"))
        rows, reviews = [], []
        for f in data.get("filas") or []:
            review = Marcas()
            get = lambda k: _val(f.get(k))  # noqa: E731
            low = lambda k: _conf(f.get(k)) < thr  # noqa: E731

            rend, jor, vr_unit = get("rend"), get("jor"), to_int(get("vr_unit"))
            total_escrito = to_int(get("total_escrito"))
            modalidad = "Contrato" if rend not in (None, 0) else "Jornal"
            cantidad = rend if modalidad == "Contrato" else jor

            row = {
                "fecha": fecha,
                "finca": finca,
                "personal": get("nombre"),
                "cedula": "".join(ch for ch in str(get("cedula") or "") if ch.isdigit()) or None,
                "lote": get("lote"),
                "labor": get("labor"),
                "modalidad": modalidad,
                "jor": jor,
                "rend": rend,
                "und": get("und"),
                "vr_unit": vr_unit,
                "total": None,  # fórmula al escribir
                "observaciones": " | ".join(x for x in (nota, get("cultivo")) if x) or None,
                "archivo": filename,
                "_finca_ocr": finca_ocr,
                "_total_escrito": total_escrito,
                "_cantidad": cantidad,
            }
            for key, src in (("personal", "nombre"), ("cedula", "cedula"), ("labor", "labor"),
                             ("jor", "jor"), ("vr_unit", "vr_unit")):
                review.campo(key, row[key], low(src))
            if row["lote"] and low("lote"):
                review.claro("lote")
            if modalidad == "Contrato":
                for key in ("rend", "und"):
                    review.campo(key, row[key], low(key))
                review.discard("jor")  # en contrato la cantidad está en Rend, no en Jor
            try:
                calc = float(cantidad) * vr_unit if cantidad is not None and vr_unit is not None else None
            except (TypeError, ValueError):
                calc = None
            if calc is None:  # el operando que falta ya va en ámbar; el total solo lo advierte
                review.claro("total", "No se puede calcular: falta la cantidad o el valor unitario."
                             + (f" Total escrito: {total_escrito:,}." if total_escrito is not None else ""))
            elif total_escrito is not None and abs(calc - total_escrito) > 1:
                cuenta = f"{cantidad} x {vr_unit} = {calc:,.0f} vs escrito {total_escrito:,}"
                review.ambar("total", f"Total no cuadra: {cuenta}")
                exc.append(Exception_(tipo="Total no cuadra", detalle=f"{row['personal']}: {cuenta}", archivo=filename))
            for key in hoja:
                review.heredar(hoja, key)
            self._check_trabajador(row, finca_oficial, review, exc, filename)
            self._check_labor(row, finca_oficial, review, exc, filename)
            rows.append(row)
            reviews.append(review)
        return rows, reviews, exc

    def _check_finca(self, finca, filename: str, exc: list, marcas: Marcas) -> tuple:
        """-> (finca a escribir, finca oficial o None). Marca la columna si hay duda."""
        if not finca:
            marcas.campo("finca", finca, True)
            return finca, None
        if not self.catalog.enabled:
            return finca, None
        conocida = self.aprendizaje.buscar("finca", "", normalize(finca))
        if conocida in self.catalog.fincas:
            return conocida, conocida
        m = self.catalog.match_finca(finca)
        if m.score >= settings.labor_match_ok and not m.empate:
            return m.oficial, m.oficial
        if m.score >= settings.labor_match_review:
            marcas.claro("finca", self._nota_sugerencia(finca, m))
            exc.append(Exception_(tipo="Finca dudosa",
                                  detalle=f"OCR leyó '{finca}', se asumió '{m.oficial}' ({m.score}%)",
                                  archivo=filename))
            return m.oficial, m.oficial
        marcas.ambar("finca", f"'{finca}' no está en el diccionario (más parecida: {m.oficial}, {m.score}%).")
        exc.append(Exception_(tipo="Finca no está en el diccionario",
                              detalle=f"'{finca}' (más parecida: {m.oficial} {m.score}%); labores validadas contra el listado general",
                              archivo=filename))
        return finca, None

    @staticmethod
    def _nota_sugerencia(leido, m) -> str:
        otra = f" También se parece a '{m.empate}'." if m.empate else ""
        return f"OCR leyó '{leido}'; se sugiere '{m.oficial}' ({m.score}%).{otra}"

    def _check_trabajador(self, row: dict, finca_oficial, review: Marcas, exc: list, filename: str) -> None:
        leido = {"personal": row["personal"], "cedula": row["cedula"]}
        row["_personal_ocr"], row["_cedula_ocr"] = leido["personal"], leido["cedula"]
        if not any(leido.values()):
            return
        if all(leido.values()) and (t := self.trabajadores.por_cedula(
                self.aprendizaje.buscar("trabajador", "", clave_trabajador(*leido.values())))):
            res = self.trabajadores.resolver(t.nombre, t.cedula, finca_oficial)  # conserva el aviso de préstamo
        else:
            res = self.trabajadores.resolver(leido["personal"], leido["cedula"], finca_oficial)
        if res is None:  # sin maestro cargado
            return
        if res.nivel == "ambar":
            for key in leido:
                review.ambar(key, res.nota)
            exc.append(Exception_(tipo="Trabajador sin identificar",
                                  detalle=f"{leido['personal'] or '?'} ({leido['cedula'] or 'sin cédula'}): {res.nota}",
                                  archivo=filename))
            return
        row["personal"], row["cedula"] = res.nombre, res.cedula
        for key, valor in leido.items():
            if not valor and row[key]:  # el maestro completó lo que no se leyó: sugerencia, no vacío
                review.discard(key)
                review.claro(key, "No se leyó en la planilla; tomado del maestro de trabajadores.")
        if res.nivel == "claro":
            review.claro("personal", res.nota)
            if leido["cedula"] and leido["cedula"] != res.cedula:
                review.claro("cedula", f"OCR leyó '{leido['cedula']}'; se sugiere la del maestro.")

    def _check_labor(self, row: dict, finca_oficial, review: Marcas, exc: list, filename: str) -> None:
        leida = row["labor"]
        row["_labor_ocr"] = leida
        if not leida or not self.catalog.enabled:
            return
        conocida = self.aprendizaje.buscar("labor", finca_oficial, normalize(leida)) if finca_oficial else None
        if conocida in self.catalog.por_finca.get(finca_oficial, ()):
            row["labor"] = conocida
            return
        m = self.catalog.match_labor(finca_oficial, leida)
        donde = f"en {finca_oficial}" if finca_oficial else "en el diccionario general"
        if m.score >= settings.labor_match_ok and not m.empate:
            row["labor"] = m.oficial
            return
        if m.score >= settings.labor_match_review:
            review.claro("labor", self._nota_sugerencia(leida, m))
            row["labor"] = m.oficial
            row["observaciones"] = " | ".join(x for x in (row["observaciones"], f"OCR leyó: {leida}") if x)
            exc.append(Exception_(tipo="Labor dudosa",
                                  detalle=f"{row['personal']}: OCR leyó '{leida}', se asumió '{m.oficial}' ({m.score}%) {donde}",
                                  archivo=filename))
        else:
            review.ambar("labor", f"'{leida}' no está {donde} (más parecida: {m.oficial}, {m.score}%).")
            exc.append(Exception_(tipo="Labor no existe en finca",
                                  detalle=f"{row['personal']}: '{leida}' no está {donde} (más parecida: {m.oficial} {m.score}%)",
                                  archivo=filename))

    @staticmethod
    def _same(a, b) -> bool:
        if a in (None, "") and b in (None, ""):
            return True
        try:
            return abs(float(a) - float(b)) < 1e-6
        except (TypeError, ValueError):
            norm = lambda x: _strip_accents(str(x)).upper().replace(" ", "")  # noqa: E731
            return norm(a) == norm(b)

    def reconcile(self, a: tuple, b: tuple, filename: str):
        """Doble lectura: base = la lectura con más filas; cada fila se empareja con la otra
        lectura por cédula (o posición) y los campos que difieren se marcan en amarillo claro."""
        (rows_a, rev_a, exc_a), (rows_b, _, _) = a, b
        if len(rows_b) > len(rows_a):
            (rows_a, rev_a, exc_a), (rows_b, _, _) = b, a
        exc = list(exc_a)
        if not rows_b:
            exc.append(Exception_(tipo="Lectura única",
                                  detalle="La segunda lectura no devolvió filas; no se pudo contrastar",
                                  archivo=filename))
            return rows_a, rev_a, exc
        if len(rows_a) != len(rows_b):
            exc.append(Exception_(tipo="Lecturas difieren",
                                  detalle=f"Una lectura encontró {len(rows_a)} filas y la otra {len(rows_b)}",
                                  archivo=filename))
        by_ced = {r["cedula"]: r for r in rows_b if r["cedula"]}
        for i, (row, review) in enumerate(zip(rows_a, rev_a)):
            other = by_ced.get(row["cedula"]) or (rows_b[i] if i < len(rows_b) else None)
            if other is None:
                review.update({"personal", "cedula"})
                continue
            # labor y finca se comparan ya resueltas: dos grafías del mismo nombre oficial no difieren.
            for key in ("fecha", "finca", "personal", "cedula", "lote", "labor", "jor", "rend", "und",
                        "vr_unit", "modalidad", "_total_escrito"):
                if not self._same(row[key], other[key]):
                    a_txt, b_txt = (x[key] if x[key] not in (None, "") else "vacío" for x in (row, other))
                    col = "total" if key in ("modalidad", "_total_escrito") else key
                    review.claro(col, f"Dos lecturas distintas ({key.strip('_').replace('_', ' ')}): {a_txt} / {b_txt}.")
        return rows_a, rev_a, exc

    @staticmethod
    def _ocr_kwargs(doc: UploadedDoc) -> dict:
        """Esquema strict, tope de tokens y timeout de planillas, explícitos (no por detección de prompt)."""
        return {
            "schema": PLANILLA_SCHEMA,
            "schema_name": "planilla",
            "max_tokens": settings.ocr_max_tokens_planillas,
            "timeout": settings.openai_timeout_planillas_s,
            "filename": doc.filename,
        }

    def _process_doc(self, doc: UploadedDoc, model: str) -> tuple[list[dict], list[set], list[Exception_]]:
        """OCR (+ doble lectura) + Jev de UN documento. No toca estado compartido:
        devuelve sus filas/revisiones/excepciones para ensamblarlas en orden."""
        data = self.ocr.extract_json(doc.content, SYSTEM_PROMPT, USER_PROMPT, model=model, **self._ocr_kwargs(doc))
        rows, reviews, exc = self.build_rows(data, doc.filename)
        if settings.planilla_double_read:
            data2 = self.ocr.extract_json(doc.content, SYSTEM_PROMPT, USER_PROMPT, model=model, **self._ocr_kwargs(doc))
            second = self.build_rows(data2, doc.filename)
            if len(second[0]) > len(rows):
                data = data2  # raw_text de la lectura usada como base (para Jev)
            rows, reviews, exc = self.reconcile((rows, reviews, exc), second, doc.filename)
        # Jev: soporte por campo de cada fila.
        # Nombre, cédula y labor: se valida lo que leyó el OCR, no el valor oficial del catálogo.
        flat = {f"f{i}_{k}": leido for i, r in enumerate(rows)
                for k in ("personal", "cedula", "labor", "vr_unit", "rend")
                if (leido := r.get(f"_{k}_ocr", r[k])) not in (None, "")}
        if flat:
            for key, sup in self._jev_supports(data.get("raw_text") or "", flat).items():
                if sup < settings.jev_support_threshold:
                    i, k = key[1:].split("_", 1)
                    reviews[int(i)].add(k)
        return rows, reviews, exc

    def analizar(self, docs: list[UploadedDoc], workers: int | None = None) -> list[PhotoResult]:
        """OCR + Jev de cada doc en paralelo (pool PLANILLA_WORKERS). Un PhotoResult por doc, en
        orden; `data` = (rows, reviews, exceptions). Nunca lanza por el fallo de una foto."""
        model = settings.planillas_model
        workers = settings.planilla_workers if workers is None else workers
        return analizar_en_paralelo(lambda d: self._process_doc(d, model), docs, workers, "planilla")

    def armar(self, results: list[PhotoResult]) -> PlanillaResult:
        """Ensambla el Excel SOLO con los resultados ok, en el orden original (secuencial)."""
        all_rows, all_reviews, exceptions = [], [], []
        for r in results:
            if not r.ok:
                continue
            rows, reviews, exc = r.data
            all_rows += rows
            all_reviews += reviews
            exceptions += exc
        self._registrar(all_rows)
        return self.to_excel(all_rows, all_reviews, exceptions)

    def _registrar(self, rows: list[dict]) -> None:
        """Guarda lo leído vs. lo exportado y asigna el ID de fila, si hay base disponible."""
        if not self.aprendizaje.enabled:
            return
        ids = [uuid.uuid4().hex for _ in rows]
        texto = lambda v: None if v in (None, "") else str(v)  # noqa: E731
        lecturas = [{"fila_id": fid, "campo": c, "leido": texto(r.get(f"_{c}_ocr")), "exportado": texto(r[c])}
                    for fid, r in zip(ids, rows) for c in CAMPOS_APRENDIBLES]
        if self.aprendizaje.guardar_lecturas(lecturas):
            for fid, r in zip(ids, rows):
                r["_id"] = fid

    def process(self, docs: list[UploadedDoc], workers: int | None = None) -> PlanillaResult:
        """analizar + armar. Todo-o-nada (contrato del endpoint REST): si algún doc falla se
        re-lanza la excepción original del primero (en orden) que falló."""
        results = self.analizar(docs, workers)
        primer_fallo(results)
        return self.armar(results)

    @staticmethod
    def to_excel(rows: list[dict], reviews: list[set], exceptions: list[Exception_]) -> PlanillaResult:
        wb = Workbook()
        ws = wb.active
        ws.title = HOJA
        ws.append([title for _, title in COLUMNS])
        for c in ws[1]:
            c.font = Font(bold=True)

        yellow: list[str] = []
        amber: list[str] = []
        seen: dict[tuple, int] = {}
        for idx, (row, review) in enumerate(zip(rows, reviews)):
            r = idx + 2
            for key, _ in COLUMNS:
                cell = ws[f"{COL[key]}{r}"]
                cell.value = row.get(key)
            q = COL["rend"] if row["modalidad"] == "Contrato" else COL["jor"]
            ws[f"{COL['total']}{r}"] = f"={q}{r}*{COL['vr_unit']}{r}"
            ws[f"{COL['fecha']}{r}"].number_format = "dd/mm/yyyy"
            for key in ("vr_unit", "total"):
                ws[f"{COL[key]}{r}"].number_format = '"$"#,##0'
            dup_key = (row["cedula"], row["fecha"], (row["labor"] or "").upper())
            if row["cedula"] and dup_key in seen:
                review.ambar("cedula", f"Posible duplicado: misma cédula, fecha y labor que la fila {seen[dup_key]}.")
                exceptions.append(Exception_(tipo="Posible duplicado",
                                             detalle=f"{row['personal']} ({row['cedula']}) misma fecha y labor que la fila {seen[dup_key]}",
                                             archivo=row["archivo"], hoja=ws.title, fila=r))
            else:
                seen[dup_key] = r
            # Sin total escrito no hay con qué verificar la cuenta: solo preocupa si un operando
            # es dudoso (incluye dudas de la doble lectura y de Jev, por eso se mira al final).
            operandos = {"vr_unit", "rend" if row["modalidad"] == "Contrato" else "jor"}
            if row.get("_total_escrito") is None and operandos & review:
                review.claro("total", "Sin total escrito y con cantidad o valor unitario por verificar.")
            for key in list(review):
                ref = f"{COL[key]}{r}"
                yellow.append(ref)
                if review.pintar(ws[ref], key):
                    amber.append(ref)

        for col, w in zip("ABCDEFGHIJKLMN", (12, 12, 30, 14, 8, 22, 11, 6, 8, 12, 12, 14, 30, 40)):
            ws.column_dimensions[col].width = w

        if any(row.get("_id") for row in rows):
            col_id = chr(ord("A") + len(COLUMNS))
            ws[f"{col_id}1"] = ID_TITULO
            for idx, row in enumerate(rows):
                ws[f"{col_id}{idx + 2}"] = row.get("_id")
            ws.column_dimensions[col_id].hidden = True

        ws2 = wb.create_sheet("Excepciones")
        ws2.append(["Tipo", "Detalle", "Archivo", "Hoja", "Fila"])
        for c in ws2[1]:
            c.font = Font(bold=True)
        for e in exceptions:
            ws2.append([e.tipo, e.detalle, e.archivo, e.hoja, e.fila])

        buf = BytesIO()
        wb.save(buf)
        return PlanillaResult(xlsx=buf.getvalue(), rows=len(rows), yellow_cells=yellow, exceptions=exceptions,
                              amber_cells=amber)
