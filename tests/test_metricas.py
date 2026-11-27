"""Las métricas, sobre una corrida fija de resultado conocido.

Si la definición de precisión o de consistencia cambia sin querer, acá se ve: los números están
calculados a mano en el propio test.
"""
import json

from obsagente.metricas import calcular, consistencia_por_escenario, percentil, resumen_markdown


def llamada(escenario, familia, herramienta, repeticion, acierto, estado_obs="ok",
            estado_esp="ok", latencia=100.0, observado=1, volatil=False, chars=500):
    return {
        "corrida_id": "T", "ts": f"2026-11-26T12:00:{repeticion:02d}+00:00",
        "escenario": escenario, "familia": familia, "herramienta": herramienta,
        "repeticion": repeticion, "estado_esperado": estado_esp, "estado_observado": estado_obs,
        "acierto": acierto, "motivo": "" if acierto else "no coincide", "latencia_ms": latencia,
        "http_estado": 200, "trace_id": f"t{repeticion:07d}", "resultado_chars": chars,
        "observado": observado, "esperado": 1, "volatil": volatil,
    }


def corrida_fija():
    """8 llamadas: 6 aciertos, 1 error inesperado, 1 valor distinto entre repeticiones."""
    return [
        llamada("a", "normales", "sales_report", 1, True, latencia=100, observado=10),
        llamada("a", "normales", "sales_report", 2, True, latencia=200, observado=10),
        llamada("b", "normales", "products_search", 1, True, latencia=50, observado=5),
        # mismo escenario, otro valor: inconsistencia
        llamada("b", "normales", "products_search", 2, True, latencia=60, observado=6),
        llamada("c", "invalidos", "sales_invoice_get", 1, True, estado_obs="error",
                estado_esp="error", latencia=30, observado="error", chars=0),
        llamada("c", "invalidos", "sales_invoice_get", 2, True, estado_obs="error",
                estado_esp="error", latencia=35, observado="error", chars=0),
        llamada("d", "acceso", "company_create", 1, True, estado_obs="denegado",
                estado_esp="denegado", latencia=5, observado="denegado", chars=0),
        # una falla de verdad: se esperaba ok y hubo error
        llamada("d2", "normales", "dashboard_summary", 1, False, estado_obs="error",
                estado_esp="ok", latencia=900, observado=None, chars=0),
    ]


def test_percentil_interpola_y_aguanta_una_sola_muestra():
    assert percentil([], 0.5) is None
    assert percentil([42.0], 0.95) == 42.0
    assert percentil([10.0, 20.0, 30.0, 40.0], 0.5) == 25.0
    assert percentil([10.0, 20.0, 30.0, 40.0], 1.0) == 40.0


def test_precision_cuenta_los_rechazos_y_las_denegaciones_como_aciertos():
    m = calcular(corrida_fija())
    assert m["llamadas"] == 8
    assert m["precision"] == 0.875  # 7 de 8
    assert m["precision_por_familia"]["invalidos"]["precision"] == 1.0
    assert m["precision_por_familia"]["acceso"]["precision"] == 1.0


def test_la_tasa_de_error_no_cuenta_los_errores_esperados():
    m = calcular(corrida_fija())
    # Hay 3 llamadas con estado error, pero 2 eran lo esperado (familia invalidos).
    assert m["errores"] == 1
    assert m["tasa_error"] == 0.125
    assert m["denegados_inesperados"] == 0


def test_consistencia_detecta_el_escenario_que_devolvio_otro_valor():
    m = calcular(corrida_fija())
    assert m["escenarios_inestables"] == ["b"]
    # "a", "c" estables (1.0), "b" 0.5; "d" y "d2" tienen una sola repetición y no entran.
    assert m["consistencia"] == 0.8333


def test_los_escenarios_volatiles_no_entran_en_la_consistencia():
    filas = [
        llamada("vol", "normales", "economic_indicators", 1, True, observado=38100, volatil=True),
        llamada("vol", "normales", "economic_indicators", 2, True, observado=38200, volatil=True),
    ]
    m = calcular(filas)
    assert m["consistencia"] is None
    assert m["escenarios_inestables"] == []


def test_un_escenario_con_una_sola_repeticion_no_se_declara_estable_ni_inestable():
    consistencia = consistencia_por_escenario([llamada("u", "normales", "t", 1, True)])
    assert consistencia["u"]["repeticiones"] == 1
    assert calcular([llamada("u", "normales", "t", 1, True)])["escenarios_inestables"] == []


def test_latencia_por_percentiles_y_no_por_promedio():
    m = calcular(corrida_fija())
    assert m["latencia"]["p50_ms"] == 55.0
    assert m["latencia"]["maximo_ms"] == 900.0
    assert m["por_herramienta"]["dashboard_summary"]["p95_ms"] == 900.0


def test_el_tamano_de_la_respuesta_queda_por_herramienta():
    m = calcular(corrida_fija())
    assert m["por_herramienta"]["sales_report"]["chars_promedio"] == 500.0
    assert m["por_herramienta"]["company_create"]["chars_maximo"] == 0


def test_las_fallas_quedan_listadas_con_su_traza():
    m = calcular(corrida_fija())
    assert len(m["fallas"]) == 1
    assert m["fallas"][0]["escenario"] == "d2"
    assert m["fallas"][0]["trace_id"]


def test_el_resumen_markdown_trae_las_cifras_del_informe():
    m = calcular(corrida_fija())
    texto = resumen_markdown(m, "20261126T120000Z")
    assert "87.5%" in texto
    assert "Precisión por familia" in texto
    assert "dashboard_summary" in texto
    # Que el JSON del detalle siga siendo serializable es parte del contrato con el tablero.
    json.dumps(m, default=str)
