"""Cruce de trabajadores contra el maestro. Todas las personas son ficticias."""

import pytest
from openpyxl import Workbook

from app.services.trabajador_service import (
    AMBAR, BLANCO, CLARO, TrabajadorCatalog, a_un_digito, fonetica, similitud_nombre,
)
from scripts.build_trabajadores_data import leer


def t(nombre, cedula, *fincas):
    return {"nombre": nombre, "cedula": cedula, "fincas": list(fincas)}


CAT = TrabajadorCatalog([
    t("FULANO ANDRES PRUEBA GIRALDO", "1000001", "GINEBRA"),
    t("ZUTANA VALENCIA QUICENO", "2000002", "LIMONAR"),
    t("MENGANO FICTICIO UNO", "3000003", "GINEBRA"),
    t("MENGANO FICTICIO UNO", "4444444", "LIMONAR"),
    t("PERENCEJO EJEMPLO", "5000005", "GINEBRA", "LIMONAR"),
])


def r(nombre, cedula, finca="GINEBRA"):
    return CAT.resolver(nombre, cedula, finca)


@pytest.mark.parametrize("a,b", [
    ("VALENCIA", "BALENSIA"), ("ZAPATA", "SAPATA"), ("LLANOS", "YANOS"), ("HERNANDEZ", "ERNANDES"),
    ("GIRALDO", "JIRALDO"), ("QUICENO", "KISENO"), ("CHAVEZ", "CHABES"),
])
def test_fonetica_equivalentes(a, b):
    assert fonetica(a) == fonetica(b)


def test_fonetica_distingue():
    assert fonetica("CHAVEZ") != fonetica("CAVEZ")
    assert fonetica("GUERRA") != fonetica("GERRA")


def test_similitud_orden_tildes_y_omitidos():
    assert similitud_nombre("Pérez Ana", "ANA PEREZ").score == 100
    assert similitud_nombre("Fulano Prueba", "FULANO ANDRES PRUEBA GIRALDO").score == 94
    assert similitud_nombre("JHONFLORES", "JHON FLORES").score == 100
    assert similitud_nombre("Ana Perez", "LUIS GOMEZ").score == 0


def test_a_un_digito():
    assert a_un_digito("123", "124") and a_un_digito("123", "1234") and a_un_digito("123", "23")
    assert not a_un_digito("123", "123") and not a_un_digito("123", "154") and not a_un_digito(None, "1")


def test_exacto_blanco():
    x = r("Fulano Andrés Prueba Giraldo", "1.000.001")
    assert (x.nombre, x.cedula, x.nivel, x.nota) == ("FULANO ANDRES PRUEBA GIRALDO", "1000001", BLANCO, None)


def test_cedula_exacta_y_fonetica_blanco():
    x = r("Sutana Balensia Kiseno", "2000002", "LIMONAR")
    assert x.nivel == BLANCO and x.score >= 95 and x.nombre == "ZUTANA VALENCIA QUICENO"


def test_cedula_exacta_apellido_omitido_blanco():
    assert r("Fulano Prueba", "1000001").nivel == BLANCO


def test_cedula_exacta_nombre_compatible_claro():
    x = r("Fulamo Andree Prusba", "1000001")
    assert x.nivel == CLARO and 70 <= x.score < 95 and x.nombre == "FULANO ANDRES PRUEBA GIRALDO"


def test_cedula_exacta_nombre_distinto_ambar():
    x = r("Otra Persona", "1000001")
    assert (x.nivel, x.nombre, x.trabajador) == (AMBAR, "Otra Persona", None) and x.score < 70


def test_cedula_de_uno_y_nombre_de_otro_ambar():
    x = r("Zutana Valencia Quiceno", "1000001")
    assert x.nivel == AMBAR and "ZUTANA" in x.nota and "FULANO" in x.nota


def test_cedula_a_un_digito_claro():
    x = r("Fulano Andres Prueba Giraldo", "1000007")
    assert (x.nivel, x.cedula) == (CLARO, "1000001") and "1000007" in x.nota


def test_cedula_muy_distinta_nunca_blanco():
    assert r("Fulano Andres Prueba Giraldo", "9876543").nivel == CLARO


def test_sin_cedula():
    assert r("Fulano Andres Prueba Giraldo", None).nivel == BLANCO
    assert r("Fulano Prueba", None).nivel == CLARO
    assert r("Fulano", None).nivel == CLARO


def test_homonimos():
    x = r("Mengano Ficticio Uno", None, "LIMONAR")
    assert (x.nivel, x.cedula) == (CLARO, "4444444") and "3000003" in x.nota  # desempata la finca
    assert r("Mengano Ficticio Uno", "3000003").nivel == BLANCO  # la cédula resuelve
    assert r("Mengano Ficticio Uno", "3000004", "LIMONAR").cedula == "3000003"  # cédula casi igual


def test_otra_finca_nota_exacta():
    x = r("Zutana Valencia Quiceno", "2000002")
    assert x.nivel == CLARO and x.finca == "LIMONAR"
    assert x.nota == ("Trabajador registrado en LIMONAR, reportado hoy en GINEBRA. "
                      "Verificar préstamo de personal")


def test_varias_fincas_o_finca_desconocida_no_es_prestamo():
    assert r("Perencejo Ejemplo", "5000005", "LIMONAR").nivel == BLANCO
    assert r("Zutana Valencia Quiceno", "2000002", None).nivel == BLANCO


def test_desconocido_e_ilegible():
    x = r("Nadie Registrado", "999")
    assert (x.nivel, x.nombre, x.cedula) == (AMBAR, "Nadie Registrado", "999")
    assert r(None, None).nivel == AMBAR
    assert r(None, "1000001").nivel == CLARO


def test_maestro_vacio_deshabilitado():
    cat = TrabajadorCatalog([])
    assert not cat.enabled and cat.resolver("Ana", "1") is None


def test_script_lee_excel():
    wb = Workbook()
    ws = wb.active
    for fila in (["Listado"], ["No.", "Cédula", "Nombres", "Apellidos", "Finca"],
                 [1, 1000001.0, "Fulano", "Prueba", "Ginebra"], [2, "1.000.001", "Fulano", "Prueba", "Limonar"],
                 [3, None, "Zutana", "Ficticia", "Inexistente XYZ"]):
        ws.append(fila)
    trabajadores, avisos = leer(wb)
    assert trabajadores[0] == t("FULANO PRUEBA", "1000001", "GINEBRA", "LIMONAR")
    assert trabajadores[1]["cedula"] is None and len(avisos) == 2


def test_script_falla_claro_sin_encabezados():
    wb = Workbook()
    wb.active.append(["A", "B"])
    with pytest.raises(ValueError, match="nombre y cédula"):
        leer(wb)
