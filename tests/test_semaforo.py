"""Semáforo de los Excel entregables: se verifica el color y la nota en el .xlsx real."""

from datetime import date
from io import BytesIO

import pytest
from openpyxl import load_workbook

from app.core.config import settings
from app.services import semaforo
from app.services.catalog_service import LaborCatalog
from app.services.excel_service import ExcelService
from app.services.planilla_service import COL
from app.services.semaforo import AMBAR_FILL, CLARO_FILL, Marcas
from tests.test_mapping import bas_pa206, liq_mc125, rem_mc125, rem_pa206
from tests.test_planilla import planilla, svc, v

CAT = LaborCatalog({"GINEBRA": ["DESHOJE", "RECOGER BASURA"]})
CLARO, AMBAR = CLARO_FILL.start_color.rgb, AMBAR_FILL.start_color.rgb


def estado(cell):
    """-> (color, nota) tal como los ve el cliente."""
    color = None
    if cell.fill.fill_type == "solid":
        color = {CLARO: "claro", AMBAR: "ambar"}.get(cell.fill.start_color.rgb)
    return color, cell.comment.text if cell.comment else None


def fila(**over):
    base = {"nombre": v("Ana Ruiz"), "cedula": v("123456"), "labor": v("Deshoje"), "lote": v("1"),
            "jor": v(1), "vr_unit": v(63000), "total_escrito": v(63000)}
    return {**base, **over}


def servicio():
    s = svc()
    s.catalog = CAT
    return s


class Hoja:
    """Excel 1 abierto: hoja[fila, campo] -> (color, nota)."""

    def __init__(self, res):
        self.res = res
        self.ws = load_workbook(BytesIO(res.xlsx))["Mano de obra"]

    def __getitem__(self, pos):
        return estado(self.ws[f"{COL[pos[1]]}{pos[0]}"])


def excel1(data=None, **over):
    s = servicio()
    return Hoja(s.to_excel(*s.build_rows(data or planilla(filas=[fila(**over)]), "p.jpg")))


# --- Marcas ---


def test_ambar_no_se_degrada_a_claro():
    m = Marcas()
    m.ambar("x", "grave")
    m.claro("x", "leve")
    m.add("x")
    m.campo("x", 5, True)
    assert m.ambares == {"x"} and m.notas["x"] == ["grave", "leve"]
    otra = Marcas()
    otra.claro("x", "otra")
    m.heredar(otra, "x")
    assert "x" in m.ambares
    otra.heredar(m, "x")  # y el ámbar sí sube a una fila que estaba en claro
    assert "x" in otra.ambares


def test_discard_limpia_nivel_y_nota():
    m = Marcas()
    m.ambar("x", "grave")
    m.discard("x")
    m.claro("x")
    assert m == {"x"} and not m.ambares and not m.notas.get("x")


# --- Excel 1: planillas ---


def test_planilla_verificada_queda_en_blanco():
    h = excel1()
    for campo in COL:
        assert h[2, campo] == (None, None), campo
        assert h.ws[f"{COL[campo]}2"].fill.fill_type is None
    assert h.res.yellow_cells == h.res.amber_cells == []


@pytest.mark.parametrize("campo, over", [
    ("personal", {"nombre": v("Ana Ruiz", 40)}), ("cedula", {"cedula": v("123456", 40)}),
    ("labor", {"labor": v("Deshoje", 40)}), ("lote", {"lote": v("1", 40)}),
    ("jor", {"jor": v(1, 40)}), ("vr_unit", {"vr_unit": v(63000, 40)}),
])
def test_confianza_baja_claro(campo, over):
    h = excel1(**over)
    assert h[2, campo][0] == "claro"
    assert h.res.yellow_cells == [f"{COL[campo]}2"] and h.res.amber_cells == []


@pytest.mark.parametrize("clave, campo", [("finca", "finca"), ("semana", "fecha"), ("dia_semana", "fecha")])
def test_encabezado_con_confianza_baja_claro_en_todas_las_filas(clave, campo):
    data = planilla(filas=[fila(), fila(cedula=v("999"))])
    data[clave] = dict(data[clave], confianza=40)
    h = excel1(data)
    assert h[2, campo][0] == h[3, campo][0] == "claro"


def test_lecturas_distintas_claro_con_ambos_valores():
    s = servicio()
    a = s.build_rows(planilla(filas=[fila()]), "p.jpg")
    b = s.build_rows(planilla(filas=[fila(lote=v("7"))]), "p.jpg")
    h = Hoja(s.to_excel(*s.reconcile(a, b, "p.jpg")))
    color, nota = h[2, "lote"]
    assert color == "claro" and "1 / 7" in nota
    assert h.res.yellow_cells == [f"{COL['lote']}2"]


def test_vacio_o_ilegible_ambar_con_nota():
    h = excel1(nombre=v(None), cedula=v("?"), vr_unit=v("?"), total_escrito=v(None))
    for campo in ("personal", "cedula", "vr_unit"):
        color, nota = h[2, campo]
        assert color == "ambar" and "vacío o ilegible" in nota, campo
    color, nota = h[2, "total"]
    assert color == "claro" and "No se puede calcular" in nota
    assert set(h.res.amber_cells) == {f"{COL[c]}2" for c in ("personal", "cedula", "vr_unit")}


def test_total_no_cuadra_ambar_con_leido_y_calculado():
    color, nota = excel1(total_escrito=v(70000))[2, "total"]
    assert color == "ambar" and "63,000" in nota and "70,000" in nota


def test_fecha_futura_ambar(monkeypatch):
    monkeypatch.setattr(semaforo, "hoy", lambda: date(2026, 10, 1))
    color, nota = excel1()[2, "fecha"]
    assert color == "ambar" and "Fecha futura" in nota


def test_fecha_inconsistente_ambar():
    data = planilla(filas=[fila()])
    data["dia_mes"] = v(20)  # semana 42 + viernes = 23
    color, nota = excel1(data)[2, "fecha"]
    assert color == "ambar" and "23/10/2026" in nota and "20" in nota


def test_fecha_incompleta_ambar():
    h = excel1(planilla(semana=None, filas=[fila()]))
    color, nota = h[2, "fecha"]
    assert h.ws["A2"].value is None and color == "ambar" and "semana=?" in nota


def test_labor_fuera_del_diccionario_ambar_con_texto_crudo():
    h = excel1(labor=v("Volar cometa"))
    color, nota = h[2, "labor"]
    assert h.ws[f"{COL['labor']}2"].value == "Volar cometa"
    assert color == "ambar" and "Volar cometa" in nota


def test_finca_fuera_del_diccionario_ambar_con_texto_crudo():
    data = planilla(filas=[fila()])
    data["finca"] = v("XYZ")
    h = excel1(data)
    color, nota = h[2, "finca"]
    assert h.ws[f"{COL['finca']}2"].value == "XYZ" and color == "ambar" and "XYZ" in nota


def test_duplicado_ambar_indica_la_otra_fila():
    h = excel1(planilla(filas=[fila(), fila()]))
    assert h[2, "cedula"] == (None, None)
    color, nota = h[3, "cedula"]
    assert color == "ambar" and "fila 2" in nota


# --- Excel 2: remisiones y liquidaciones ---


class Libro:
    def __init__(self, res, hoja):
        self.res = res
        self.ws = load_workbook(BytesIO(res.xlsx))[hoja]

    def __getitem__(self, ref):
        return estado(self.ws[ref])


def limon(rems, liqs=()):
    return Libro(ExcelService().fill(list(rems), list(liqs)), settings.sheet_name)


def platano(rems, basculas=()):
    return Libro(ExcelService().fill(list(rems), [], list(basculas)), settings.sheet_name_platano)


def test_remision_verificada_queda_en_blanco():
    h = limon([rem_mc125()], [liq_mc125()])
    for col in "ABCDEFGHJKMNPQY":
        assert h[f"{col}3"] == (None, None), col


def test_remision_confianza_baja_claro_y_vacio_ambar():
    h = limon([rem_mc125(review=("cliente",), variedad=None)], [liq_mc125()])
    assert h["D3"][0] == "claro"
    color, nota = h["F3"]
    assert color == "ambar" and "vacío o ilegible" in nota
    assert h.res.amber_cells == [f"{settings.sheet_name}!F3"]


def test_remision_fecha_futura_ambar(monkeypatch):
    monkeypatch.setattr(semaforo, "hoy", lambda: date(2026, 10, 1))
    h = limon([rem_mc125()], [liq_mc125()])
    for ref in ("A3", "B3"):
        assert h[ref][0] == "ambar" and "Fecha futura" in h[ref][1]


def test_placa_no_coincide_ambar_con_ambas():
    h = limon([rem_mc125(placa="TIJ399")], [liq_mc125()])
    color, nota = h["E3"]
    assert color == "ambar" and "TIJ399" in nota and "TRJ399" in nota
    # una sola entrada por celda aunque la marquen la remisión y el cruce
    assert h.res.yellow_cells == h.res.amber_cells == [f"{settings.sheet_name}!E3"]


def test_placa_formato_invalido_claro():
    h = limon([rem_mc125(placa="TRJ39")])
    color, nota = h["E3"]
    assert color == "claro" and "TRJ39" in nota


def test_diferencia_kg_ambar():
    h = limon([rem_mc125(kg_despachados=6000)], [liq_mc125()])
    color, nota = h["G3"]
    assert color == "ambar" and "6000" in nota and "4950" in nota


def test_lote_sin_kg_ambar_sin_prorratear():
    h = limon([rem_mc125(lotes=[{"lote": 10, "canastillas": 120, "kg": None}])], [liq_mc125()])
    color, nota = h["Y3"]
    assert h.ws["Y3"].value == "10 - 120 CAN" and color == "ambar" and "kg" in nota


def test_remision_duplicada_ambar():
    h = limon([rem_mc125(), rem_mc125()])
    assert h["C3"] == (None, None)
    color, nota = h["C4"]
    assert color == "ambar" and "fila 3" in nota


def test_cruce_por_placa_claro_en_numero():
    h = limon([rem_mc125()], [liq_mc125(liq_remision_prefijo=None, liq_remision_num=None)])
    color, nota = h["C3"]
    assert color == "claro" and "TRJ399" in nota


def test_liquidacion_sin_remision_faltantes_ambar_resto_claro():
    h = limon([], [liq_mc125()])
    for col in "DFGHY":
        color, nota = h[f"{col}3"]
        assert h.ws[f"{col}3"].value is None and color == "ambar" and "sin remisión" in nota, col
    for col in "ABCE":
        assert h.ws[f"{col}3"].value is not None and h[f"{col}3"][0] == "claro", col
    assert h["K3"] == (None, None)  # lo propio de la liquidación sí está verificado


def test_platano_sin_precio_ambar_y_sin_bascula_claro(monkeypatch):
    monkeypatch.setattr(settings, "platano_precio_kg", None)
    monkeypatch.setattr(settings, "platano_precios_cliente", "")
    h = platano([rem_pa206()])
    assert h["H3"][0] == "ambar" and "precio" in h["H3"][1]
    assert h.ws["G3"].value == 7567
    assert h["G3"][0] == "claro" and "báscula" in h["G3"][1]


def test_platano_kg_distintos_de_bascula_ambar(monkeypatch):
    monkeypatch.setattr(settings, "platano_precio_kg", 1000)
    h = platano([rem_pa206(kg_despachados=8000)], [bas_pa206()])
    color, nota = h["G3"]
    assert color == "ambar" and "8000" in nota and "7567" in nota


def test_platano_sin_kilos_en_ningun_soporte_ambar(monkeypatch):
    monkeypatch.setattr(settings, "platano_precio_kg", 1000)
    assert platano([rem_pa206(kg_despachados=None)])["G3"][0] == "ambar"


# --- Casos que la revisión encontró en blanco ---


def test_doble_lectura_compara_nombre_labor_finca_y_total():
    from tests.test_planilla import planilla, svc, v
    s = svc()
    fila = planilla()["filas"][1]
    otra = planilla(filas=[dict(fila, nombre=v("Pedro"), labor=v("Embolsando"), total_escrito=v(5))])
    otra["finca"] = v("LIMONAR")
    rows, reviews, _ = s.reconcile(s.build_rows(planilla(filas=[fila]), "p"), s.build_rows(otra, "p"), "p")
    assert {"personal", "labor", "finca", "total"} <= reviews[0]


def test_numero_de_remision_dudoso_o_ausente_marca_c():
    from app.services.excel_service import ExcelService
    from tests.test_mapping import liq_mc125, rem_mc125, settings
    c3 = f"{settings.sheet_name}!C3"
    res = ExcelService().fill([rem_mc125(remision_prefijo=None)], [])
    assert c3 in res.amber_cells
    for rem, liq in ((rem_mc125(review=("remision_prefijo",)), liq_mc125()),
                     (rem_mc125(), liq_mc125(review=("liq_remision_num",)))):
        res = ExcelService().fill([rem], [liq])
        assert c3 in res.yellow_cells and c3 not in res.amber_cells


def test_liquidacion_duplicada_y_lotes_que_no_suman_en_ambar():
    from app.services.excel_service import ExcelService
    from tests.test_mapping import liq_mc125, rem_mc125, settings
    res = ExcelService().fill([rem_mc125(lotes=[{"lote": 5, "kg": 100}])], [liq_mc125(), liq_mc125()])
    assert {f"{settings.sheet_name}!C3", f"{settings.sheet_name}!Y3"} <= set(res.amber_cells)


# --- Reglas de negocio confirmadas: ventana de 30 días, total sin escribir, calidades ausentes ---


@pytest.mark.parametrize("dia,color", [(date(2026, 11, 22), None), (date(2026, 11, 23), "ambar")])
def test_ventana_de_30_dias(monkeypatch, dia, color):
    monkeypatch.setattr(semaforo, "hoy", lambda: dia)  # la planilla es del 23/10/2026
    assert excel1()[2, "fecha"][0] == color


def test_sin_total_escrito_solo_se_marca_si_un_operando_es_dudoso():
    assert excel1(total_escrito=v(None))[2, "total"] == (None, None)
    assert excel1(total_escrito=v(None), jor=v(1, 40))[2, "total"][0] == "claro"


def test_calidad_ausente_en_blanco_si_los_kilos_cuadran():
    sin_industrial = liq_mc125(review=("liq_kg_industrial", "liq_precio_industrial"), liq_kg_primera=3900,
                               liq_kg_industrial=None, liq_precio_industrial=None)
    h = limon([rem_mc125()], [sin_industrial])
    assert h.res.yellow_cells == []
    solo_parejo = liq_mc125(liq_kg_primera=None, liq_kg_primera_parejo=3300)
    assert limon([rem_mc125()], [solo_parejo]).res.yellow_cells == []


def test_calidad_ausente_en_ambar_si_no_cuadra_o_todo_vacio():
    h = limon([rem_mc125()], [liq_mc125(liq_kg_industrial=None, liq_precio_industrial=None)])
    assert h["P3"][0] == "ambar" and h["G3"][0] == "ambar" and h["Q3"][0] is None
    vacia = {f"liq_kg_{k}": None for k in ("primera", "primera_parejo", "nacional", "industrial")}
    h = limon([rem_mc125()], [liq_mc125(**vacia)])
    assert all(h[f"{c}3"][0] == "ambar" and "en cero" in h[f"{c}3"][1] for c in "JMP")


def test_kilos_sin_precio_o_ilegibles_en_ambar():
    h = limon([rem_mc125()], [liq_mc125(liq_precio_nacional=None)])
    assert h["N3"][0] == "ambar" and "falta el precio" in h["N3"][1]
    h = limon([rem_mc125(kg_despachados=4000)], [liq_mc125(liq_kg_industrial="ilegible")])
    assert h["P3"][0] == "ambar"
