"""Cargar Excel Corregido: compara el Excel 1 que devuelve el revisor con lo que leyó el OCR y
aprende alias para las siguientes planillas.

Un alias sale en blanco sin que nadie lo revise, así que solo se aprende de lo inequívoco:
- celdas que alguien CAMBIÓ (una sugerencia intacta pudo no haberse visto);
- hacia un valor oficial del catálogo o del maestro;
- cuando lo leído no era ya un nombre oficial o casi (ahí se corrigió un dato, no una lectura);
- y sin contradicciones dentro del mismo archivo.
Todo lo demás se informa y no se aprende.
"""

from collections import Counter
from dataclasses import asdict, dataclass, field
from io import BytesIO

from openpyxl import load_workbook

from app.core.config import settings
from app.infrastructure.aprendizaje import DEFAULT_APRENDIZAJE, Aprendizaje, Clave
from app.services.catalog_service import DEFAULT_CATALOG, LaborCatalog, normalize
from app.services.planilla_service import COLUMNS, HOJA, ID_TITULO, clave_trabajador
from app.services.trabajador_service import DEFAULT_TRABAJADORES, TrabajadorCatalog, solo_digitos


class ExcelNoReconocido(ValueError):
    """El archivo no es un Excel 1 generado por este servicio con aprendizaje activo."""


@dataclass
class ResumenCorregido:
    filas: int = 0
    celdas_corregidas: int = 0
    aprendidos: list[dict] = field(default_factory=list)
    no_aprendidos: list[dict] = field(default_factory=list)

    def a_dict(self) -> dict:
        return asdict(self)


class CorregidoService:
    def __init__(self, aprendizaje: Aprendizaje = DEFAULT_APRENDIZAJE, catalog: LaborCatalog = DEFAULT_CATALOG,
                 trabajadores: TrabajadorCatalog = DEFAULT_TRABAJADORES) -> None:
        self.aprendizaje, self.catalog, self.trabajadores = aprendizaje, catalog, trabajadores

    @staticmethod
    def _leer(content: bytes) -> dict[str, dict]:
        """ID de fila -> valores finales. Las filas sin ID o con ID repetido (copiadas) se omiten."""
        try:
            ws = load_workbook(BytesIO(content), read_only=True, data_only=True)[HOJA]
            filas = ws.iter_rows(values_only=True)
            cab = [str(c or "").strip() for c in next(filas)]
        except Exception as e:
            raise ExcelNoReconocido(f"No es un Excel de planillas (hoja '{HOJA}').") from e
        titulos = {titulo: key for key, titulo in COLUMNS}
        cols = {titulos[t]: i for i, t in enumerate(cab) if t in titulos}
        if ID_TITULO not in cab or not {"finca", "labor", "personal", "cedula"} <= cols.keys():
            raise ExcelNoReconocido("Al Excel le faltan columnas o el ID de fila; debe ser el que generó el sistema.")
        pos = cab.index(ID_TITULO)
        # Una cédula tecleada como número puede volver como 123.0.
        limpio = lambda v: int(v) if isinstance(v, float) and v.is_integer() else v  # noqa: E731
        datos = [(str(f[pos]), {k: limpio(f[i]) for k, i in cols.items()}) for f in filas if f[pos]]
        veces = Counter(fid for fid, _ in datos)
        return {fid: d for fid, d in datos if veces[fid] == 1}

    def cargar(self, content: bytes) -> ResumenCorregido:
        finales = self._leer(content)
        originales = self.aprendizaje.leer_lecturas(list(finales))
        res = ResumenCorregido(filas=len(originales))
        propuestas: dict[Clave, dict[str, dict]] = {}  # clave -> oficial -> detalle

        for fid, orig in originales.items():
            final = finales[fid]
            cambiados = {c for c in orig if self._norm(c, final[c]) != self._norm(c, orig[c][1])}
            res.celdas_corregidas += len(cambiados)
            for grupo, regla in (({"finca"}, self._finca), ({"labor"}, self._labor),
                                 ({"personal", "cedula"}, self._trabajador)):
                if not grupo & cambiados:
                    continue
                leido = " / ".join(str(orig[c][0] or "") for c in sorted(grupo, reverse=True) if c in orig)
                corregido = " / ".join(str(final[c] or "") for c in sorted(grupo, reverse=True))
                detalle = {"tipo": "/".join(sorted(grupo, reverse=True)), "leido": leido, "corregido": corregido}
                clave, oficial, motivo = regla(orig, final)
                if motivo:
                    self._informar(res, detalle, motivo)
                else:
                    propuestas.setdefault(clave, {})[oficial] = detalle

        nuevos: dict[Clave, str] = {}
        for clave, opciones in propuestas.items():
            if len(opciones) > 1:
                for detalle in opciones.values():
                    self._informar(res, detalle, "se corrigió de formas distintas en el mismo archivo")
                continue
            (oficial, detalle), = opciones.items()
            nuevos[clave] = oficial
            res.aprendidos.append(detalle)
        if nuevos:
            self.aprendizaje.guardar_alias(nuevos)
        return res

    @staticmethod
    def _norm(campo: str, v) -> str:
        return (solo_digitos(v) or "") if campo == "cedula" else normalize(v)

    @staticmethod
    def _informar(res: ResumenCorregido, detalle: dict, motivo: str) -> None:
        item = {**detalle, "motivo": motivo}
        if item not in res.no_aprendidos:
            res.no_aprendidos.append(item)

    # Cada regla -> (clave, oficial, None) o (None, None, motivo para no aprender).

    @staticmethod
    def _oficial(valor, candidatos) -> str | None:
        return next((c for c in candidatos if normalize(c) == normalize(valor)), None) if normalize(valor) else None

    def _texto(self, tipo: str, ambito: str, leido, final, candidatos, match) -> tuple:
        oficial = self._oficial(final, candidatos)
        if not normalize(leido):
            return None, None, "el OCR no había leído nada en esa celda"
        if oficial is None:
            return None, None, "el valor corregido no está en el diccionario"
        if match.score >= settings.labor_match_ok and not match.empate and match.oficial != oficial:
            return None, None, f"lo leído ya correspondía a '{match.oficial}'; parece un cambio de dato"
        return (tipo, ambito, normalize(leido)), oficial, None

    def _finca(self, orig: dict, final: dict) -> tuple:
        leido = orig["finca"][0]
        return self._texto("finca", "", leido, final["finca"], self.catalog.fincas, self.catalog.match_finca(leido))

    def _labor(self, orig: dict, final: dict) -> tuple:
        finca = self._oficial(final["finca"], self.catalog.fincas)
        if finca is None:
            return None, None, "la finca de la fila no está en el diccionario"
        leido = orig["labor"][0]
        return self._texto("labor", finca, leido, final["labor"], self.catalog.por_finca[finca],
                           self.catalog.match_labor(finca, leido))

    def _trabajador(self, orig: dict, final: dict) -> tuple:
        if not self.trabajadores.enabled:
            return None, None, "no hay maestro de trabajadores cargado"
        nombre, cedula = orig["personal"][0], orig["cedula"][0]
        if not normalize(nombre) or not solo_digitos(cedula):
            return None, None, "el OCR no leyó nombre y cédula; no identifica a una sola persona"
        oficial = self.trabajadores.por_cedula(final["cedula"])
        if oficial is None:
            return None, None, "la cédula corregida no está en el maestro (¿personal nuevo?)"
        if normalize(oficial.nombre) != normalize(final["personal"]):
            return None, None, f"el nombre corregido no es el del maestro para esa cédula ('{oficial.nombre}')"
        antes = self.trabajadores.resolver(nombre, cedula)
        if antes.nivel == "blanco" and antes.cedula != oficial.cedula:
            return None, None, f"lo leído ya correspondía a '{antes.nombre}'; parece un cambio de dato"
        return ("trabajador", "", clave_trabajador(nombre, cedula)), oficial.cedula, None
