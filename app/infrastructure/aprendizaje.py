"""Persistencia del aprendizaje (PostgreSQL): lo leído por el OCR en cada fila exportada y los
alias que salen de los Excel corregidos.

Sin DATABASE_URL queda deshabilitado y el servicio trabaja igual que antes. Un fallo de la base
nunca impide generar un Excel: se registra y se sigue sin alias.
"""

import logging
import threading
import time

from sqlalchemy import (Column, DateTime, Integer, MetaData, String, Table, create_engine, delete, func,
                        insert, select)

from app.core.config import settings

logger = logging.getLogger(__name__)

_meta = MetaData()
lecturas = Table(
    "lecturas", _meta,
    Column("fila_id", String(32), primary_key=True),
    Column("campo", String(16), primary_key=True),  # finca | labor | personal | cedula
    Column("leido", String),  # valor crudo del OCR
    Column("exportado", String),  # valor que salió en el Excel
    Column("creado", DateTime(timezone=True), server_default=func.now()),
)
alias = Table(
    "alias", _meta,
    Column("tipo", String(16), primary_key=True),  # finca | labor | trabajador
    Column("ambito", String, primary_key=True),  # labor: finca oficial; si no, ""
    Column("leido", String, primary_key=True),  # normalizado
    Column("oficial", String, nullable=False),  # nombre oficial; trabajador: cédula
    Column("version", Integer, nullable=False, server_default="1"),
    Column("actualizado", DateTime(timezone=True), server_default=func.now()),
)

Clave = tuple[str, str, str]  # (tipo, ambito, leido normalizado)
_TTL_S = 60.0


class Aprendizaje:
    def __init__(self, url: str = "") -> None:
        if url.startswith(("postgresql://", "postgres://")):
            url = "postgresql+psycopg://" + url.split("://", 1)[1]
        self._engine = None
        if url:
            extra = {"connect_args": {"connect_timeout": 5}} if url.startswith("postgresql") else {}
            self._engine = create_engine(url, pool_pre_ping=True, **extra)
        self._lock = threading.Lock()
        self._listo = False
        self._cache: dict[Clave, str] = {}
        self._vence = 0.0

    @property
    def enabled(self) -> bool:
        return self._engine is not None

    def _conexion(self):
        if not self._listo:
            _meta.create_all(self._engine)
            self._listo = True
        return self._engine.begin()

    def buscar(self, tipo: str, ambito: str, leido: str) -> str | None:
        return self._alias().get((tipo, ambito, leido)) if self.enabled and leido else None

    def _alias(self) -> dict[Clave, str]:
        with self._lock:
            if time.monotonic() >= self._vence:
                try:
                    with self._conexion() as c:
                        self._cache = {(t, a, l): o for t, a, l, o in
                                       c.execute(select(alias.c.tipo, alias.c.ambito, alias.c.leido, alias.c.oficial))}
                except Exception:
                    logger.exception("no se pudieron leer los alias; se sigue con los últimos conocidos")
                self._vence = time.monotonic() + _TTL_S  # también tras un fallo: no insistir por fila
            return self._cache

    def guardar_lecturas(self, filas: list[dict]) -> bool:
        """[{fila_id, campo, leido, exportado}]. False si no se pudo (el Excel sale sin ID)."""
        if not self.enabled or not filas:
            return False
        try:
            with self._conexion() as c:
                c.execute(insert(lecturas), filas)
            return True
        except Exception:
            logger.exception("no se pudieron guardar las lecturas del lote")
            return False

    def leer_lecturas(self, ids: list[str]) -> dict[str, dict[str, tuple[str | None, str | None]]]:
        """fila_id -> campo -> (leído, exportado)."""
        out: dict[str, dict] = {}
        with self._conexion() as c:
            for i in range(0, len(ids), 500):
                q = select(lecturas.c.fila_id, lecturas.c.campo, lecturas.c.leido, lecturas.c.exportado)
                for fid, campo, leido, exportado in c.execute(q.where(lecturas.c.fila_id.in_(ids[i:i + 500]))):
                    out.setdefault(fid, {})[campo] = (leido, exportado)
        return out

    def guardar_alias(self, nuevos: dict[Clave, str]) -> None:
        """La última corrección reemplaza a la anterior."""
        with self._conexion() as c:
            for (tipo, ambito, leido), oficial in nuevos.items():
                donde = (alias.c.tipo == tipo) & (alias.c.ambito == ambito) & (alias.c.leido == leido)
                previa = c.execute(select(alias.c.version).where(donde)).scalar()
                c.execute(delete(alias).where(donde))
                c.execute(insert(alias).values(tipo=tipo, ambito=ambito, leido=leido, oficial=oficial,
                                               version=(previa or 0) + 1))
        with self._lock:
            self._vence = 0.0


DEFAULT_APRENDIZAJE = Aprendizaje(settings.database_url)
