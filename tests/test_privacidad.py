"""Que lo que se guarda no lleve datos de personas.

El harness mide un ERP con clientes reales. Lo que escribe a disco se copia, se comparte en el
repositorio y se muestra en una defensa, así que el límite tiene que estar probado y no solo
prometido: ni nombres, ni RUT, ni correos, ni el contenido de las respuestas.

Si algún día alguien agrega un campo con el resultado completo "para depurar", estos tests fallan.
"""
import json
import re
from pathlib import Path

import httpx

from obsagente.cliente_mcp import ClienteMcp
from obsagente.config import Config
from obsagente.escenarios import Escenario
from obsagente.runner import _una

RAIZ = Path(__file__).resolve().parent.parent

# RUT chileno (12.345.678-9 o 12345678-9) y correos.
RUT = re.compile(r"\b\d{1,2}\.?\d{3}\.?\d{3}-[\dkK]\b")
CORREO = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")

CAMPOS_PERMITIDOS = {
    "corrida_id", "ts", "escenario", "familia", "herramienta", "repeticion", "estado_esperado",
    "estado_observado", "acierto", "motivo", "latencia_ms", "http_estado", "trace_id",
    "resultado_chars", "observado", "esperado", "volatil", "sintetico",
}


def test_la_fila_que_se_guarda_no_tiene_lugar_para_el_contenido():
    def responder(_request):
        # Una respuesta con datos de un cliente, como las de verdad.
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": "1", "result": {
            "content": [{"type": "text", "text": "1 factura de Embalajes del Pacífico SpA"}],
            "structuredContent": {"items": [{"cliente": "Embalajes del Pacífico SpA",
                                             "rut": "76.888.999-6",
                                             "email": "pagos@embalajes.cl", "total": 559153}],
                                  "totalElements": 1},
            "isError": False, "_meta": {"traceId": "ab12cd34"}}})

    escenario = Escenario(id="x", familia="normales", herramienta="sales_invoices_search",
                          claves=["totalElements"], observar="totalElements")
    with ClienteMcp("http://erp/api/mcp", "t", transporte=httpx.MockTransport(responder)) as agente:
        fila = _una(agente, escenario, 1, None, "T")

    assert set(fila) <= CAMPOS_PERMITIDOS, set(fila) - CAMPOS_PERMITIDOS
    texto = json.dumps(fila, ensure_ascii=False)
    assert "Embalajes" not in texto
    assert not RUT.search(texto)
    assert not CORREO.search(texto)
    # Lo que sí queda: el valor comparado y el tamaño.
    assert fila["observado"] == 1
    assert fila["resultado_chars"] > 0


def test_lo_que_se_guarda_de_una_falla_es_el_motivo_no_la_respuesta():
    def responder(_request):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": "1", "result": {
            "content": [{"type": "text", "text": "No se encontró la factura 999999999"}],
            "structuredContent": None, "isError": True, "_meta": {"traceId": "ff00ff00"}}})

    escenario = Escenario(id="y", familia="normales", herramienta="sales_invoice_get",
                          claves=["id"])
    with ClienteMcp("http://erp/api/mcp", "t", transporte=httpx.MockTransport(responder)) as agente:
        fila = _una(agente, escenario, 1, None, "T")

    assert not fila["acierto"]
    assert len(fila["motivo"]) <= 200
    assert set(fila) <= CAMPOS_PERMITIDOS


def test_los_datos_sinteticos_del_repositorio_no_traen_rut_ni_correos():
    """La carpeta demo sí se versiona: tiene que estar limpia."""
    demo = Config().datos / "demo"
    if not demo.exists():
        return  # todavía no se generó; `obsagente demo` la crea
    for archivo in demo.rglob("*"):
        if archivo.is_dir():
            continue
        texto = archivo.read_text(encoding="utf-8", errors="replace")
        assert not RUT.search(texto), f"{archivo} tiene algo con forma de RUT"
        assert not CORREO.search(texto), f"{archivo} tiene algo con forma de correo"


def test_no_hay_secretos_versionados():
    assert not (RAIZ / ".secretos.json").exists() or ".secretos.json" in \
           (RAIZ / ".gitignore").read_text(encoding="utf-8")
    ignorados = (RAIZ / ".gitignore").read_text(encoding="utf-8")
    for patron in (".env", ".secretos.json", "datos/corridas/", "datos/bitacora/"):
        assert patron in ignorados, f"{patron} tendría que estar en .gitignore"
