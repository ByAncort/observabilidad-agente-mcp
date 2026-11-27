"""El banco de escenarios y cómo se decide si una respuesta es correcta.

Un escenario mal escrito no se nota: la corrida pasa, el número sale lindo y la medición no mide
nada. Por eso el banco se valida acá y la evaluación se prueba caso por caso.
"""
from dataclasses import dataclass

import pytest

from obsagente.cliente_mcp import Respuesta
from obsagente.escenarios import FAMILIAS, cargar, evaluar, extraer, huella

ESCENARIOS = cargar()


def respuesta(estructurado=None, es_error=False, texto="") -> Respuesta:
    return Respuesta(herramienta="x", latencia_ms=10.0, http_estado=200, es_error=es_error,
                     texto=texto, estructurado=estructurado)


# ------------------------------------------------------------------ el banco


def test_el_banco_carga_y_tiene_las_cuatro_familias():
    assert len(ESCENARIOS) >= 30
    assert {e.familia for e in ESCENARIOS} == set(FAMILIAS)


def test_los_ids_no_se_repiten():
    ids = [e.id for e in ESCENARIOS]
    assert len(ids) == len(set(ids))


def test_cada_escenario_declara_un_estado_conocido():
    for e in ESCENARIOS:
        assert e.estado in ("ok", "error", "denegado"), e.id


def test_los_de_acceso_esperan_denegacion_y_los_invalidos_no():
    for e in ESCENARIOS:
        if e.familia == "acceso":
            assert e.estado == "denegado", e.id
        if e.familia == "normales":
            assert e.estado == "ok", e.id


def test_una_referencia_siempre_trae_ruta_y_los_dos_campos():
    for e in ESCENARIOS:
        if e.referencia:
            assert e.referencia.ruta.startswith("/api/"), e.id
            assert e.referencia.campo_api and e.referencia.campo_mcp, e.id


# ------------------------------------------------------------------ extraer y huella


def test_extraer_camino_con_puntos_y_listas():
    datos = {"items": [{"total": 1500}, {"total": 2500}], "page": 0}
    assert extraer(datos, "page") == 0
    assert extraer(datos, "items.1.total") == 2500
    assert extraer(datos, "items.9.total") is None
    assert extraer(datos, "no.existe") is None


def test_la_huella_no_depende_del_orden_de_las_claves():
    assert huella({"a": 1, "b": 2}) == huella({"b": 2, "a": 1})
    assert huella({"a": 1}) != huella({"a": 2})


# ------------------------------------------------------------------ evaluación


@dataclass
class Caso:
    id: str
    familia: str
    herramienta: str
    estado: str = "ok"
    claves: list = None
    reglas: list = None
    referencia: object = None
    observar: str = None
    volatil: bool = False
    argumentos: dict = None
    nota: str = ""

    def __post_init__(self):
        self.claves = self.claves or []
        self.reglas = self.reglas or []
        self.argumentos = self.argumentos or {}


def test_lo_que_se_esperaba_ok_y_salio_ok():
    escenario = Caso("x", "normales", "t", claves=["items"], observar="totalElements")
    veredicto = evaluar(escenario, respuesta({"items": [], "totalElements": 7}))
    assert veredicto.acierto
    assert veredicto.observado == 7


def test_faltar_una_clave_es_una_falla_con_su_motivo():
    escenario = Caso("x", "normales", "t", claves=["items", "totalElements"])
    veredicto = evaluar(escenario, respuesta({"items": []}))
    assert not veredicto.acierto
    assert "totalElements" in veredicto.motivo


def test_una_regla_que_no_se_cumple_falla():
    escenario = Caso("x", "normales", "t", reglas=[{"ruta": "size", "igual": 5}])
    assert not evaluar(escenario, respuesta({"size": 20})).acierto
    assert evaluar(escenario, respuesta({"size": 5})).acierto


def test_longitud_maxima_corta_una_pagina_mas_larga_de_lo_pedido():
    escenario = Caso("x", "normales", "t", reglas=[{"ruta": "items", "longitud_maxima": 2}])
    assert not evaluar(escenario, respuesta({"items": [1, 2, 3]})).acierto
    assert evaluar(escenario, respuesta({"items": [1, 2]})).acierto


def test_el_desacuerdo_con_la_api_del_erp_es_una_falla():
    """El caso que justifica todo el harness: el agente y la web no dicen lo mismo."""
    from obsagente.escenarios import Referencia
    escenario = Caso("x", "normales", "t",
                     referencia=Referencia(ruta="/api/facturas/page", campo_api="totalElements",
                                           campo_mcp="totalElements"))
    veredicto = evaluar(escenario, respuesta({"totalElements": 127}), valor_referencia=128)
    assert not veredicto.acierto
    assert "127" in veredicto.motivo and "128" in veredicto.motivo

    assert evaluar(escenario, respuesta({"totalElements": 128}), valor_referencia=128).acierto


def test_una_denegacion_esperada_es_un_acierto():
    escenario = Caso("x", "acceso", "company_create", estado="denegado")
    mensaje = "Tu rol en el ERP no tiene el permiso COMPANIES:CREATE"
    assert evaluar(escenario, respuesta(es_error=True, texto=mensaje)).acierto


def test_una_falla_de_verdad_no_cuenta_como_denegacion():
    escenario = Caso("x", "acceso", "company_create", estado="denegado")
    veredicto = evaluar(escenario, respuesta(es_error=True, texto="Ocurrió un error interno (referencia ab12cd34)"))
    assert not veredicto.acierto
    assert "error" in veredicto.motivo


def test_un_rechazo_esperado_es_un_acierto_y_pasar_no():
    escenario = Caso("x", "invalidos", "t", estado="error")
    assert evaluar(escenario, respuesta(es_error=True, texto="'fecha' debe ser AAAA-MM-DD")).acierto
    veredicto = evaluar(escenario, respuesta({"items": []}))
    assert not veredicto.acierto


@pytest.mark.parametrize("texto", [
    "Tu rol en el ERP no tiene el permiso INVOICES:VIEW",
    "Esta conexión no tiene autorización para crear registros en el ERP",
    "El módulo Contabilidad no está incluido en tu plan Básico",
    "Tu suscripción está suspendida.",
    "Demasiadas llamadas seguidas (máximo 60 por minuto)",
])
def test_se_reconocen_los_mensajes_de_denegacion_del_agente(texto):
    assert respuesta(es_error=True, texto=texto).denegada


def test_un_error_interno_no_se_confunde_con_una_denegacion():
    assert not respuesta(es_error=True, texto="Ocurrió un error interno al ejecutar la herramienta").denegada
