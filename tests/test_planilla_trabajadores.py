"""Maestro de trabajadores conectado a las planillas (datos ficticios)."""

from app.services.trabajador_service import TrabajadorCatalog
from tests.test_planilla import planilla, svc, v

MAESTRO = TrabajadorCatalog([
    {"nombre": "PRUEBA FICTICIO GONZALEZ", "cedula": "1000000001", "fincas": ["GINEBRA"]},
    {"nombre": "EJEMPLO INVENTADO RAMIREZ", "cedula": "2000000002", "fincas": ["BONANZA"]},
])


def _fila(nombre, cedula, conf=95):
    s = svc()
    s.trabajadores = MAESTRO
    f = {"nombre": v(nombre, conf), "cedula": v(cedula), "labor": v("Deshoje"), "jor": v(1),
         "vr_unit": v(63000), "total_escrito": v(63000)}
    rows, reviews, exc = s.build_rows(planilla(filas=[f]), "p.jpeg")
    return rows[0], reviews[0], exc


def test_coincidencia_exacta_queda_oficial_en_blanco():
    row, review, _ = _fila("Prueba Ficticio Gonzáles", "1000000001")
    assert (row["personal"], row["cedula"]) == ("PRUEBA FICTICIO GONZALEZ", "1000000001")
    assert not {"personal", "cedula"} & review
    assert row["_personal_ocr"] == "Prueba Ficticio Gonzáles"


def test_lectura_poco_segura_no_queda_en_blanco():
    _, review, _ = _fila("Prueba Ficticio Gonzalez", "1000000001", conf=40)
    assert "personal" in review and "personal" not in review.ambares


def test_prestamo_entre_fincas_en_claro_con_nota():
    _, review, _ = _fila("Ejemplo Inventado Ramirez", "2000000002")
    assert "personal" in review and "personal" not in review.ambares
    assert "Trabajador registrado en BONANZA, reportado hoy en GINEBRA. Verificar préstamo de personal" in "\n".join(
        review.notas["personal"])


def test_desconocido_conserva_lo_leido_en_ambar():
    row, review, exc = _fila("Zutano Quimera", "999")
    assert (row["personal"], row["cedula"]) == ("Zutano Quimera", "999")
    assert {"personal", "cedula"} <= review.ambares
    assert "Trabajador sin identificar" in {e.tipo for e in exc}


def test_cedula_no_leida_se_sugiere_en_claro():
    row, review, _ = _fila("Prueba Ficticio Gonzalez", None)
    assert row["cedula"] == "1000000001"
    assert "cedula" in review and "cedula" not in review.ambares
