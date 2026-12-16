"""Excel corregido -> alias -> la siguiente planilla sale en blanco (datos ficticios).

Corre en SQLite y, si hay TEST_DATABASE_URL (CI), también en PostgreSQL."""

import os
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.core.config import settings
from app.infrastructure import aprendizaje as ap
from app.infrastructure.aprendizaje import Aprendizaje
from app.services.catalog_service import LaborCatalog
from app.services.corregido_service import CorregidoService, ExcelNoReconocido
from app.services.planilla_service import COL
from app.services.trabajador_service import TrabajadorCatalog
from tests.test_planilla import planilla, svc, v

CAT = LaborCatalog({"GINEBRA": ["DESHOJE", "CELADURIA", "EMBOLSE"], "LA CAMELIA": ["DESHOJE"]})
MAESTRO = TrabajadorCatalog([
    {"nombre": "PRUEBA FICTICIO GONZALEZ", "cedula": "1000000001", "fincas": ["GINEBRA"]},
    {"nombre": "EJEMPLO INVENTADO RAMIREZ", "cedula": "2000000002", "fincas": ["LA CAMELIA"]},
])
PG = os.environ.get("TEST_DATABASE_URL")


@pytest.fixture(params=["sqlite", pytest.param("pg", marks=pytest.mark.skipif(not PG, reason="sin PostgreSQL"))])
def base(request, tmp_path):
    a = Aprendizaje(PG if request.param == "pg" else f"sqlite:///{tmp_path / 'a.db'}")
    ap._meta.drop_all(a._engine)
    yield a
    a._engine.dispose()


def fila(nombre="Prueba Ficticio Gonzalez", cedula="1000000001", labor="Deshoje"):
    return {"nombre": v(nombre), "cedula": v(cedula), "labor": v(labor), "jor": v(1),
            "vr_unit": v(63000), "total_escrito": v(63000)}


def generar(base, *filas, finca="GINEBRA"):
    """-> (filas, marcas, bytes del Excel) con el mismo camino que producción (armar)."""
    from app.services.resultados import PhotoResult
    s = svc()
    s.catalog, s.trabajadores, s.aprendizaje = CAT, MAESTRO, base
    data = planilla(filas=list(filas))
    data["finca"] = v(finca)
    rows, reviews, exc = s.build_rows(data, "p.jpg")
    s._registrar(rows)
    return rows, reviews, s.to_excel(rows, reviews, exc).xlsx


def corregir(xlsx, **celdas):
    """corregir(x, labor2="CELADURIA") cambia la columna labor de la fila 2."""
    wb = load_workbook(BytesIO(xlsx))
    for k, valor in celdas.items():
        wb["Mano de obra"][f"{COL[k[:-1]]}{k[-1]}"] = valor
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def cargar(base, xlsx):
    return CorregidoService(base, CAT, MAESTRO).cargar(xlsx)


def test_labor_corregida_se_aprende_y_sale_en_blanco(base):
    _, reviews, xlsx = generar(base, fila(labor="Guardia"))
    assert "labor" in reviews[0].ambares
    res = cargar(base, corregir(xlsx, labor2="Celaduría"))
    assert res.celdas_corregidas == 1 and len(res.aprendidos) == 1
    rows, reviews, _ = generar(base, fila(labor="guardia"))
    assert rows[0]["labor"] == "CELADURIA" and "labor" not in reviews[0]


def test_finca_y_trabajador_se_aprenden(base):
    _, _, xlsx = generar(base, fila("Zutano Quimera", "999"), finca="El Vergel")
    res = cargar(base, corregir(xlsx, finca2="LA CAMELIA", personal2="EJEMPLO INVENTADO RAMIREZ", cedula2=2000000002))
    assert {a["tipo"] for a in res.aprendidos} == {"finca", "personal/cedula"}
    rows, reviews, _ = generar(base, fila("Zutano Quimera", "999"), finca="El Vergel")
    assert (rows[0]["finca"], rows[0]["cedula"]) == ("LA CAMELIA", "2000000002")
    assert not {"finca", "personal", "cedula"} & reviews[0]
    # El alias no oculta el préstamo entre fincas.
    _, reviews, _ = generar(base, fila("Zutano Quimera", "999"), finca="GINEBRA")
    assert "Verificar préstamo" in "\n".join(reviews[0].notas["personal"])


def test_excel_sin_cambios_no_aprende(base):
    _, reviews, xlsx = generar(base, fila(labor="Deshxxe"))
    res = cargar(base, xlsx)
    assert res.filas == 1 and res.celdas_corregidas == 0 and not res.aprendidos and not res.no_aprendidos


@pytest.mark.parametrize("leido,final,motivo", [
    ("Deshoje", "EMBOLSE", "cambio de dato"),  # el capataz anotó otra labor: no es error de lectura
    ("Guardia", "LABOR NUEVA", "no está en el diccionario"),
])
def test_no_aprende_lo_que_no_es_error_de_lectura(base, leido, final, motivo):
    _, _, xlsx = generar(base, fila(labor=leido))
    res = cargar(base, corregir(xlsx, labor2=final))
    assert not res.aprendidos and motivo in res.no_aprendidos[0]["motivo"]


def test_correcciones_contradictorias_no_se_aprenden(base):
    _, _, xlsx = generar(base, fila(labor="Guardia"), fila(labor="Guardia"))
    res = cargar(base, corregir(xlsx, labor2="CELADURIA", labor3="EMBOLSE"))
    assert not res.aprendidos and len(res.no_aprendidos) == 2


def test_trabajador_nuevo_se_informa_y_no_se_aprende(base):
    _, _, xlsx = generar(base, fila("Zutano Quimera", "999"))
    res = cargar(base, corregir(xlsx, personal2="ZUTANO QUIMERA NUEVO", cedula2="9999"))
    assert not res.aprendidos and "no está en el maestro" in res.no_aprendidos[0]["motivo"]


def test_ultima_correccion_reemplaza(base):
    for final in ("CELADURIA", "EMBOLSE"):
        base.guardar_alias({("labor", "GINEBRA", "GUARDIA"): final})
    assert base.buscar("labor", "GINEBRA", "GUARDIA") == "EMBOLSE"


def test_base_caida_no_impide_el_excel(tmp_path):
    caida = Aprendizaje(f"sqlite:///{tmp_path / 'no' / 'existe' / 'a.db'}")
    rows, _, xlsx = generar(caida, fila())
    assert "_id" not in rows[0] and load_workbook(BytesIO(xlsx))["Mano de obra"]["O1"].value is None


def test_archivo_ajeno_se_rechaza(base):
    with pytest.raises(ExcelNoReconocido):
        cargar(base, b"no es un excel")


def test_endpoint_exige_token(base, monkeypatch):
    from app.api.deps import get_corregido_service
    from main import app
    app.dependency_overrides[get_corregido_service] = lambda: CorregidoService(base, CAT, MAESTRO)
    try:
        c = TestClient(app)
        _, _, xlsx = generar(base, fila(labor="Guardia"))
        post = lambda **h: c.post("/api/v1/planillas/corregido", headers=h,  # noqa: E731
                                  files={"file": ("x.xlsx", corregir(xlsx, labor2="CELADURIA"))})
        monkeypatch.setattr(settings, "admin_token", "")
        assert post().status_code == 503
        monkeypatch.setattr(settings, "admin_token", "secreto")
        assert post().status_code == 401 and post(**{"X-Admin-Token": "otro"}).status_code == 401
        r = post(**{"X-Admin-Token": "secreto"})
        assert r.status_code == 200 and len(r.json()["aprendidos"]) == 1
    finally:
        app.dependency_overrides.clear()
