"""El cliente del agente y la lectura de las métricas del proceso, sin red.

Todo con `httpx.MockTransport`: las pruebas no pueden depender de que el ERP esté levantado, y lo
que importa acá es cómo se interpreta cada forma de respuesta.
"""
import json

import httpx
import pytest

from obsagente.cliente_erp import ClienteErp
from obsagente.cliente_mcp import ClienteMcp, ErrorTransporte

PROMETHEUS = """\
# HELP jvm_memory_used_bytes Memoria usada
jvm_memory_used_bytes{application="back-erp",area="heap",id="G1 Eden Space"} 2.097152E8
jvm_memory_used_bytes{application="back-erp",area="heap",id="G1 Old Gen"} 1.048576E8
jvm_memory_used_bytes{application="back-erp",area="nonheap",id="Metaspace"} 9.0E7
jvm_memory_max_bytes{application="back-erp",area="heap",id="G1 Old Gen"} 2.147483648E9
jvm_gc_pause_seconds_sum{application="back-erp",action="end of minor GC"} 0.431
process_cpu_usage{application="back-erp"} 0.23
jvm_threads_live_threads{application="back-erp"} 47.0
hikaricp_connections_active{application="back-erp",pool="HikariPool-1"} 2.0
hikaricp_connections_pending{application="back-erp",pool="HikariPool-1"} 1.0
mcp_tool_calls_total{application="back-erp",status="OK",tool="sales_report"} 118.0
mcp_tool_calls_total{application="back-erp",status="DENIED",tool="company_create"} 5.0
mcp_tool_calls_total{application="back-erp",status="ERROR",tool="dashboard_summary"} 2.0
"""


def agente(respondedor) -> ClienteMcp:
    return ClienteMcp("http://erp/api/mcp", "token-de-prueba",
                      transporte=httpx.MockTransport(respondedor))


def resultado_json(estructurado, texto="Listo.", is_error=False, traza="ab12cd34"):
    return {"jsonrpc": "2.0", "id": "1", "result": {
        "content": [{"type": "text", "text": texto}],
        "structuredContent": estructurado,
        "isError": is_error,
        "_meta": {"traceId": traza},
    }}


def test_una_respuesta_normal_trae_estructura_traza_y_tamano():
    def responder(request: httpx.Request) -> httpx.Response:
        cuerpo = json.loads(request.content)
        assert cuerpo["method"] == "tools/call"
        assert cuerpo["params"]["name"] == "sales_invoices_search"
        assert request.headers["authorization"] == "Bearer token-de-prueba"
        return httpx.Response(200, json=resultado_json({"items": [], "totalElements": 128}))

    with agente(responder) as cliente:
        r = cliente.llamar("sales_invoices_search", {"size": 5})

    assert not r.es_error
    assert r.estructurado["totalElements"] == 128
    assert r.trace_id == "ab12cd34"
    assert r.resultado_chars == len('{"items": [], "totalElements": 128}')
    assert r.latencia_ms > 0


def test_tambien_se_entiende_la_respuesta_como_evento_sse():
    """El transporte stateless puede contestar con un evento en vez de JSON directo."""
    def responder(_request):
        cuerpo = json.dumps(resultado_json({"ok": True}))
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text=f"event: message\ndata: {cuerpo}\n\n")

    with agente(responder) as cliente:
        r = cliente.llamar("warehouses_list")

    assert not r.es_error
    assert r.estructurado == {"ok": True}
    assert r.trace_id == "ab12cd34"


def test_un_error_de_herramienta_se_distingue_de_una_denegacion():
    def responder(_request):
        return httpx.Response(200, json=resultado_json(
            None, texto="Tu rol en el ERP no tiene el permiso INVOICES:VIEW", is_error=True))

    with agente(responder) as cliente:
        r = cliente.llamar("sales_invoices_search")

    assert r.es_error
    assert r.denegada


def test_un_error_de_protocolo_no_se_confunde_con_la_herramienta():
    def responder(_request):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": "1",
                                         "error": {"code": -32602, "message": "Invalid arguments"}})

    with agente(responder) as cliente:
        r = cliente.llamar("sales_invoice_get", {})

    assert r.es_error
    assert r.error_rpc["code"] == -32602
    assert not r.denegada


def test_sin_cuerpo_se_avisa_del_transporte_y_no_se_inventa_un_resultado():
    def responder(_request):
        return httpx.Response(502, text="")

    with agente(responder) as cliente:
        with pytest.raises(ErrorTransporte):
            cliente.llamar("sales_report", {"agrupar_por": "customer"})


def test_listar_herramientas_devuelve_el_catalogo():
    def responder(_request):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": "1", "result": {
            "tools": [{"name": "sales_report", "description": "Reporte"}]}})

    with agente(responder) as cliente:
        assert [h["name"] for h in cliente.listar_herramientas()] == ["sales_report"]


# ------------------------------------------------------------------ métricas


def test_del_texto_de_prometheus_salen_las_series_que_se_grafican():
    m = ClienteErp.interpretar_prometheus(PROMETHEUS, ts=1764200000.0)

    # El heap suma todas las áreas heap y deja afuera nonheap.
    assert m.heap_usado_bytes == pytest.approx(2.097152e8 + 1.048576e8)
    assert m.heap_maximo_bytes == pytest.approx(2.147483648e9)
    assert m.cpu_proceso == 0.23
    assert m.hilos == 47.0
    assert m.conexiones_activas == 2.0
    assert m.conexiones_pendientes == 1.0
    assert m.gc_pausa_total_s == 0.431
    assert m.llamadas_por_estado == {"OK": 118.0, "DENIED": 5.0, "ERROR": 2.0}


def test_la_fila_que_se_guarda_viene_en_megabytes_y_con_las_llamadas_por_estado():
    fila = ClienteErp.interpretar_prometheus(PROMETHEUS, ts=1.0).como_fila()
    assert fila["heap_usado_mb"] == 300.0
    assert fila["heap_maximo_mb"] == 2048.0
    assert fila["llamadas_ok"] == 118.0
    assert fila["llamadas_denied"] == 5.0


def test_un_texto_sin_las_series_no_revienta():
    m = ClienteErp.interpretar_prometheus("# nada\n", ts=1.0)
    assert m.heap_usado_bytes is None
    assert m.llamadas_por_estado == {}
