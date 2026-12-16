"""Resolución del trabajador leído por el OCR (nombre + cédula) contra el maestro de Valdivia.

Score compuesto 0-100:
- Nombre: cada palabra del nombre más corto se empareja con la más parecida del otro, en
  cualquier orden (ortografía o fonética española), ponderado por longitud. Cada palabra
  omitida resta 3 puntos, hasta 6.
- Cédula: exacta respalda el nombre; a un dígito de distancia sugiere la oficial.

El blanco exige evidencia fuerte, porque nadie revisa esas celdas. Toda duda (casi empate,
cédula que no coincide, apellidos omitidos sin cédula) limita el score a 94 -> claro.
"""

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache

from app.domain.trabajador_data import TRABAJADORES
from app.services.catalog_service import normalize

BLANCO, CLARO, AMBAR = "blanco", "claro", "ambar"
SCORE_BLANCO, SCORE_CLARO = 95, 70
MARGEN_EMPATE = 3  # puntos entre los dos mejores candidatos
NOMBRE_COMPATIBLE = 50  # con cédula exacta, por debajo el nombre es "totalmente distinto"

_PARTICULAS = {"DE", "LA", "EL", "DEL", "LOS", "LAS", "Y"}


@lru_cache(maxsize=20_000)
def fonetica(palabra: str) -> str:
    """Clave fonética española: b/v, s/c/z, ll/y, h muda, g/j, qu/k."""
    s = normalize(palabra).replace("CH", "#").replace("PH", "F").replace("H", "")
    s = s.replace("LL", "Y")
    s = re.sub(r"QU(?=[EI])", "K", s)
    s = re.sub(r"C(?=[EI])", "S", s)
    s = re.sub(r"G(?=[EI])", "J", s)
    s = re.sub(r"GU(?=[EI])", "G", s)
    s = s.translate(str.maketrans("CQZXV", "KKSSB"))
    s = re.sub(r"Y\b", "I", s)
    return re.sub(r"(.)\1+", r"\1", s)


def _tokens(nombre: str | None) -> tuple[str, ...]:
    return tuple(t for t in normalize(nombre).split() if t not in _PARTICULAS)


@lru_cache(maxsize=200_000)
def _sim_palabra(a: str, b: str) -> float:
    if a == b:
        return 1.0
    fa, fb = fonetica(a), fonetica(b)
    if fa == fb:
        return 0.97
    if min(len(a), len(b)) == 1:  # inicial: "J PEREZ"
        return 0.8 if a[0] == b[0] else 0.0
    sim = max(SequenceMatcher(None, a, b).ratio(), 0.97 * SequenceMatcher(None, fa, fb).ratio())
    return sim if sim >= 0.6 else 0.0  # letras sueltas en común no son parecido


@dataclass(frozen=True)
class SimNombre:
    score: int  # 0-100
    fonetico: bool = False  # todas las palabras del nombre corto (2 o más) suenan igual
    completo: bool = False  # además no falta ninguna palabra


def _comparar(a: tuple[str, ...], b: tuple[str, ...]) -> SimNombre:
    if not a or not b:
        return SimNombre(0)
    corto, largo = sorted((a, b), key=len)
    pares = sorted(((_sim_palabra(x, y), i, j) for i, x in enumerate(corto) for j, y in enumerate(largo)),
                   key=lambda p: -p[0])
    asignado: dict[int, float] = {}
    usados: set[int] = set()
    for sim, i, j in pares:
        if i not in asignado and j not in usados:
            asignado[i] = sim
            usados.add(j)
    score = 100 * sum(len(corto[i]) * s for i, s in asignado.items()) / sum(map(len, corto))
    omitidas = len(largo) - len(corto)
    score -= min(3 * omitidas, 6)
    if len(corto) == 1 and omitidas:
        score = min(score, 80)  # un solo nombre nunca identifica a alguien
    # Palabras pegadas o partidas: "JHONFLORES" / "JHON FLORES".
    pegado = 100 * SequenceMatcher(None, "".join(a), "".join(b)).ratio()
    if pegado >= 90:
        score = max(score, pegado)
    fonetico = len(corto) >= 2 and min(asignado.values()) >= 0.97
    return SimNombre(max(0, round(score)), fonetico, fonetico and not omitidas)


def similitud_nombre(a: str | None, b: str | None) -> SimNombre:
    return _comparar(_tokens(a), _tokens(b))


def solo_digitos(cedula) -> str | None:
    return re.sub(r"[^0-9]", "", str(cedula or "")) or None


def a_un_digito(a: str | None, b: str | None) -> bool:
    """True si difieren exactamente en un dígito cambiado, faltante o sobrante."""
    if not a or not b or a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    corta, larga = sorted((a, b), key=len)
    return any(larga[:i] + larga[i + 1:] == corta for i in range(len(larga)))


@dataclass(frozen=True)
class Trabajador:
    nombre: str
    cedula: str | None
    fincas: tuple[str, ...] = ()

    @property
    def finca(self) -> str | None:
        return " / ".join(self.fincas) or None


@dataclass(frozen=True)
class Resolucion:
    """`nombre` y `cedula` son lo que se escribe: oficiales, o lo leído si es ámbar."""

    nombre: str | None
    cedula: str | None
    finca: str | None  # finca(s) de registro del trabajador
    score: int
    nivel: str  # BLANCO | CLARO | AMBAR
    nota: str | None = None
    trabajador: Trabajador | None = None  # None si no se resolvió


class TrabajadorCatalog:
    """Envuelve el maestro; inyectable para tests."""

    def __init__(self, trabajadores: list[dict] | None = None) -> None:
        datos = TRABAJADORES if trabajadores is None else trabajadores
        self.trabajadores = [
            Trabajador(d["nombre"], solo_digitos(d.get("cedula")), tuple(d.get("fincas") or ())) for d in datos
        ]
        self._tokens = [_tokens(t.nombre) for t in self.trabajadores]
        self._por_cedula = {t.cedula: i for i, t in enumerate(self.trabajadores) if t.cedula}

    @property
    def enabled(self) -> bool:
        return bool(self.trabajadores)

    def por_cedula(self, cedula) -> Trabajador | None:
        i = self._por_cedula.get(solo_digitos(cedula))
        return None if i is None else self.trabajadores[i]

    def resolver(self, nombre: str | None, cedula, finca_oficial: str | None = None) -> Resolucion | None:
        """None si no hay maestro cargado (no se puede opinar)."""
        if not self.enabled:
            return None
        ced, leidos = solo_digitos(cedula), _tokens(nombre)
        sims = [_comparar(leidos, t) for t in self._tokens]
        exacto = self._por_cedula.get(ced) if ced else None
        if exacto is not None:
            return self._con_cedula(exacto, sims, nombre, ced, finca_oficial)
        return self._por_nombre(sims, nombre, ced, finca_oficial)

    def _con_cedula(self, i: int, sims: list[SimNombre], nombre, ced: str, finca) -> Resolucion:
        t, sim = self.trabajadores[i], sims[i]
        if not _tokens(nombre):
            return self._sugerir(t, 80, [f"Nombre ilegible; sugerido por la cédula {ced}."], finca)
        if sim.score >= SCORE_BLANCO or sim.fonetico:
            return self._sugerir(t, max(sim.score, SCORE_BLANCO), [], finca)
        # La cédula apunta a una persona y el nombre, claramente, a otra.
        otro = max((j for j in range(len(sims)) if j != i), key=lambda j: sims[j].score, default=None)
        if otro is not None and sims[otro].score < SCORE_BLANCO and not sims[otro].fonetico:
            otro = None
        if sim.score < NOMBRE_COMPATIBLE or otro is not None:
            nota = f"La cédula {ced} es de '{t.nombre}', pero el OCR leyó '{nombre}'."
            if otro is not None:
                o = self.trabajadores[otro]
                nota += f" Ese nombre corresponde a '{o.nombre}' ({o.cedula or 'sin cédula'})."
            return Resolucion(nombre, ced, None, min(sim.score, SCORE_CLARO - 1), AMBAR, nota)
        return self._sugerir(t, max(sim.score, SCORE_CLARO),
                             [f"OCR leyó '{nombre}'; la cédula corresponde a '{t.nombre}'."], finca)

    def _por_nombre(self, sims: list[SimNombre], nombre, ced: str | None, finca) -> Resolucion:
        def orden(i: int):
            t = self.trabajadores[i]
            # Una cédula casi igual desempata homónimos; después, la finca reportada.
            cerca = a_un_digito(ced, t.cedula)
            return sims[i].score + (MARGEN_EMPATE if cerca else 0), cerca, self._en_finca(t, finca)

        ranking = sorted(range(len(sims)), key=orden, reverse=True)
        i = ranking[0]
        t, sim = self.trabajadores[i], sims[i]
        if sim.score < SCORE_CLARO:
            leido = f"'{nombre}'" if nombre else "El trabajador (nombre ilegible)"
            nota = f"{leido} no está en el maestro de trabajadores."
            if sim.score >= NOMBRE_COMPATIBLE:
                nota += f" El más parecido es '{t.nombre}' ({sim.score}%)."
            return Resolucion(nombre, ced, None, sim.score, AMBAR, nota)

        notas = []
        if a_un_digito(ced, t.cedula):
            notas.append(f"OCR leyó la cédula {ced}; la oficial es {t.cedula}.")
        elif ced and t.cedula:
            notas.append(f"La cédula leída {ced} no coincide con la oficial {t.cedula}.")
        elif ced:
            notas.append(f"'{t.nombre}' no tiene cédula en el maestro; el OCR leyó {ced}.")
        elif not sim.completo:
            notas.append("Sugerido solo por el nombre; no se leyó la cédula.")
        empates = [self.trabajadores[j] for j in ranking[1:] if sim.score - sims[j].score <= MARGEN_EMPATE]
        if empates:
            notas.append("También se parece a " + ", ".join(
                f"'{e.nombre}' ({e.cedula or 'sin cédula'})" for e in empates[:3]) + ".")
        if sim.score < 100:
            notas.insert(0, f"OCR leyó '{nombre}'; se sugiere '{t.nombre}' ({sim.score}%).")
        # Sin cédula, solo un nombre completo que suena igual y sin rivales llega a blanco.
        seguro = sim.completo and not ced and not empates
        if seguro and sim.score >= SCORE_BLANCO:
            notas = []
        return self._sugerir(t, sim.score if seguro else min(sim.score, SCORE_BLANCO - 1), notas, finca, ced)

    @staticmethod
    def _en_finca(t: Trabajador, finca: str | None) -> bool:
        return normalize(finca) in {normalize(f) for f in t.fincas}

    def _sugerir(self, t: Trabajador, score: int, notas: list[str], finca, ced: str | None = None) -> Resolucion:
        nivel = BLANCO if score >= SCORE_BLANCO else CLARO
        if finca and t.fincas and not self._en_finca(t, finca):
            nivel = CLARO
            notas = [*notas, f"Trabajador registrado en {t.finca}, reportado hoy en {finca}. "
                             "Verificar préstamo de personal"]
        return Resolucion(t.nombre, t.cedula or ced, t.finca, score, nivel, "\n".join(notas) or None, t)


DEFAULT_TRABAJADORES = TrabajadorCatalog()
