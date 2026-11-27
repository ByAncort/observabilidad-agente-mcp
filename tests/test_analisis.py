"""El cruce de las tres fuentes y las señales que salen de ahí."""
from obsagente.analisis_logs import (analizar, bitacora_por_traza, brecha_cliente_servidor,
                                     errores_y_denegaciones, herramientas_lentas, leer_jsonl,
                                     rampa_de_carga, respuestas_grandes, telemetria_por_traza)


def del_cliente(traza, herramienta="sales_report", latencia=400.0):
    return {"trace_id": traza, "herramienta": herramienta, "latencia_ms": latencia,
            "escenario": "x", "familia": "normales", "repeticion": 1, "acierto": True}


def del_servidor(traza, herramienta="sales_report", duracion=100, estado="OK", detalle=None, chars=500):
    return {"trace_id": traza, "tool": herramienta, "duration_ms": duracion, "status": estado,
            "detail": detalle, "result_chars": chars}


def test_la_brecha_entre_cliente_y_servidor_se_atribuye_a_la_herramienta():
    cliente = [del_cliente(f"t{i}", latencia=400.0) for i in range(5)]
    servidor = telemetria_por_traza([del_servidor(f"t{i}", duracion=100) for i in range(5)])

    hallazgos = brecha_cliente_servidor(cliente, servidor)

    assert hallazgos
    assert "300 ms" in hallazgos[0].titulo
    assert hallazgos[0].evidencia["muestras"] == 5


def test_una_brecha_chica_no_genera_ruido():
    cliente = [del_cliente(f"t{i}", latencia=112.0) for i in range(5)]
    servidor = telemetria_por_traza([del_servidor(f"t{i}", duracion=100) for i in range(5)])
    assert brecha_cliente_servidor(cliente, servidor) == []


def test_las_llamadas_sin_pareja_se_denuncian_como_observabilidad_incompleta():
    cliente = [del_cliente("t1"), del_cliente("t2")]
    hallazgos = brecha_cliente_servidor(cliente, {})
    assert any("no tienen su línea en el servidor" in h.titulo for h in hallazgos)


def test_se_marca_la_herramienta_mas_lenta_del_conjunto():
    servidor = ([del_servidor(f"r{i}", "warehouses_list", 20) for i in range(10)]
                + [del_servidor(f"l{i}", "dashboard_summary", 900) for i in range(5)])
    hallazgos = herramientas_lentas(servidor)
    assert any("dashboard_summary" in h.titulo and "más lentas" in h.titulo for h in hallazgos)


def test_se_marca_la_cola_larga_aunque_la_mediana_este_bien():
    servidor = [del_servidor(f"c{i}", "sales_report", 100) for i in range(9)]
    servidor.append(del_servidor("pico", "sales_report", 3000))
    hallazgos = herramientas_lentas(servidor)
    assert any("cola larga" in h.titulo for h in hallazgos)


def test_una_respuesta_enorme_se_reporta_con_su_costo_en_tokens():
    servidor = [del_servidor("g1", "sales_invoices_search", chars=120_000)]
    hallazgos = respuestas_grandes(servidor)
    assert hallazgos
    assert hallazgos[0].evidencia["tokens_aproximados"] == 30_000


def test_los_errores_se_agrupan_por_motivo_y_traen_trazas():
    servidor = [del_servidor(f"e{i}", estado="ERROR", detalle="Error interno") for i in range(3)]
    hallazgos = errores_y_denegaciones(servidor)
    assert hallazgos[0].evidencia["veces"] == 3
    assert len(hallazgos[0].trazas) == 3


def test_el_limite_por_conexion_se_reporta_aparte_de_los_errores():
    servidor = [del_servidor(f"d{i}", estado="DENIED", detalle="Límite de llamadas") for i in range(7)]
    hallazgos = errores_y_denegaciones(servidor)
    limite = [h for h in hallazgos if "límite por conexión" in h.titulo]
    assert limite and limite[0].evidencia["techo_por_segundo"] == 1
    # Y no se cuenta como falla del agente.
    assert not any("fallaron" in h.titulo for h in hallazgos)


def test_la_rampa_encuentra_el_escalon_donde_se_dobla_la_curva():
    escalones = [
        {"concurrencia": 1, "p95_ms": 120, "ok_por_segundo": 1.0, "llamadas": 20, "limitadas": 0},
        {"concurrencia": 2, "p95_ms": 140, "ok_por_segundo": 1.0, "llamadas": 40, "limitadas": 20},
        {"concurrencia": 8, "p95_ms": 600, "ok_por_segundo": 1.0, "llamadas": 160, "limitadas": 140},
    ]
    hallazgos = rampa_de_carga(escalones)
    assert any("sin más trabajo útil" in h.titulo for h in hallazgos)
    assert any("vuelven limitadas" in h.titulo for h in hallazgos)


def test_la_bitacora_de_la_api_se_normaliza_al_mismo_formato_que_la_telemetria():
    crudo = [{"traceId": "ab12cd34", "tool": "sales_report", "status": "OK", "durationMs": 143,
              "resultChars": 2048, "createdAt": "2026-11-26T12:00:00Z", "detail": None}]
    normalizado = bitacora_por_traza(crudo)
    assert normalizado["ab12cd34"]["duration_ms"] == 143
    assert normalizado["ab12cd34"]["result_chars"] == 2048


def test_analizar_informa_cuantas_trazas_se_pudieron_cruzar():
    cliente = [del_cliente("t1"), del_cliente("t2"), del_cliente("huerfana")]
    servidor = [del_servidor("t1"), del_servidor("t2")]
    analisis = analizar(cliente, servidor, [])
    assert analisis["trazas_cruzadas"] == 2
    assert analisis["llamadas_cliente"] == 3


def test_una_linea_cortada_no_invalida_el_archivo(tmp_path):
    archivo = tmp_path / "t.jsonl"
    archivo.write_text('{"a": 1}\n{"b": 2\n{"c": 3}\n', encoding="utf-8")
    assert leer_jsonl(archivo) == [{"a": 1}, {"c": 3}]


def test_los_rechazos_que_el_escenario_pedia_no_se_cuentan_como_fallas():
    """Sin este descuento, la familia de escenarios inválidos sería "el problema" del sistema."""
    cliente = [
        {"trace_id": "esperado1", "herramienta": "sales_invoice_get", "latencia_ms": 30.0,
         "estado_esperado": "error", "estado_observado": "error", "acierto": True},
        {"trace_id": "esperado2", "herramienta": "company_create", "latencia_ms": 5.0,
         "estado_esperado": "denegado", "estado_observado": "denegado", "acierto": True},
        {"trace_id": "real", "herramienta": "dashboard_summary", "latencia_ms": 900.0,
         "estado_esperado": "ok", "estado_observado": "error", "acierto": False},
    ]
    servidor = [
        del_servidor("esperado1", "sales_invoice_get", 20, "ERROR", "No encontrado"),
        del_servidor("esperado2", "company_create", 4, "DENIED", "Sin scope erp.write"),
        del_servidor("real", "dashboard_summary", 880, "ERROR", "Error interno"),
    ]

    analisis = analizar(cliente, servidor, [])
    titulos = [h["titulo"] for h in analisis["hallazgos"]]

    assert analisis["rechazos_esperados"] == 2
    assert any("2 rechazos y denegaciones eran los esperados" in t for t in titulos)
    fallas = [h for h in analisis["hallazgos"] if "fallaron por" in h["titulo"]]
    assert len(fallas) == 1
    assert fallas[0]["evidencia"]["veces"] == 1
    assert fallas[0]["evidencia"]["herramientas"] == ["dashboard_summary"]


def test_la_telemetria_se_recorta_a_la_ventana_de_la_corrida():
    """El archivo del backend es acumulativo: sin recorte se analizan corridas ajenas."""
    from obsagente.analisis_logs import en_ventana
    filas = [
        {"ts": "2026-11-26T10:00:00Z", "trace_id": "vieja"},
        {"ts": "2026-11-27T03:20:00Z", "trace_id": "dentro"},
        {"ts": "2026-11-27T05:00:00Z", "trace_id": "posterior"},
        {"trace_id": "sin_hora"},
    ]
    dentro = en_ventana(filas, "2026-11-27T03:00:00Z", "2026-11-27T04:00:00Z")
    assert [f["trace_id"] for f in dentro] == ["dentro"]
    # Sin ventana conocida no se descarta nada.
    assert en_ventana(filas, None, None) == filas


def test_una_llamada_rechazada_por_el_esquema_se_reporta_como_agujero_de_observabilidad():
    """
    El SDK valida la entrada antes del ejecutor: esas llamadas no dejan traza, ni bitácora, ni
    métrica. Si el análisis las ignorara, el agujero no aparecería en ninguna parte.
    """
    cliente = [
        {"trace_id": "t1", "herramienta": "sales_report", "latencia_ms": 120.0,
         "escenario": "ok1", "estado_esperado": "ok"},
        {"trace_id": None, "herramienta": "products_search", "latencia_ms": 8.0,
         "escenario": "argumento_desconocido", "estado_esperado": "error"},
        {"trace_id": None, "herramienta": "f29_proposal", "latencia_ms": 7.0,
         "escenario": "mes_invalido", "estado_esperado": "error"},
    ]
    servidor = [del_servidor("t1", "sales_report", 100)]

    hallazgos = brecha_cliente_servidor(cliente, telemetria_por_traza(servidor))
    agujero = [h for h in hallazgos if "ningún rastro" in h.titulo]

    assert len(agujero) == 1
    assert agujero[0].evidencia["llamadas"] == 2
    assert agujero[0].evidencia["de_un_total_de"] == 3
    assert agujero[0].evidencia["herramientas"] == ["f29_proposal", "products_search"]
