from datetime import date

import pytest

from app.services import semaforo


@pytest.fixture(autouse=True)
def hoy_fijo(monkeypatch):
    """Los soportes de prueba son de octubre de 2026: la ventana de fechas no usa el reloj real."""
    monkeypatch.setattr(semaforo, "hoy", lambda: date(2026, 10, 30))
