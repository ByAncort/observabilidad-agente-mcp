"""Cliente del servidor MCP del ERP, con medición de cada llamada.

Habla JSON-RPC sobre HTTP contra `/api/mcp` igual que lo haría Claude: mismo token, mismos scopes,
mismo límite de llamadas. Lo único que agrega es que cronometra la llamada completa desde el cliente
y se queda con la traza que el servidor devuelve en `_meta`, para poder unir después su medición con
la del servidor sin adivinar por horario.
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx

VERSION_PROTOCOLO = "2025-11-25"


@dataclass
class Respuesta:
    """Una llamada ya hecha, con lo medido y lo devuelto."""

    herramienta: str
    latencia_ms: float
    http_estado: int
    es_error: bool
    texto: str = ""
    estructurado: dict[str, Any] | None = None
    trace_id: str | None = None
    error_rpc: dict[str, Any] | None = None
    resultado_chars: int = 0

    @property
    def denegada(self) -> bool:
        """El servidor contestó, pero no dejó hacer: sin scope, sin permiso, módulo fuera del plan."""
        if not self.es_error:
            return False
        marcas = ("no tiene el permiso", "no tiene autorización", "no está incluido en tu plan",
                  "suscripción", "Demasiadas llamadas", "No tienes permiso")
        return any(m.lower() in self.texto.lower() for m in marcas)


class ErrorTransporte(RuntimeError):
    """No hubo respuesta del servidor (conexión, timeout, 5xx sin cuerpo JSON-RPC)."""


class ClienteMcp:
    def __init__(self, url: str, token: str, timeout: float = 60.0, transporte=None):
        self.url = url
        self.token = token
        # El transporte se puede inyectar para probar sin red (httpx.MockTransport).
        self._http = httpx.Client(timeout=timeout, transport=transporte)

    def cerrar(self) -> None:
        self._http.close()

    def __enter__(self) -> "ClienteMcp":
        return self

    def __exit__(self, *_) -> None:
        self.cerrar()

    # ------------------------------------------------------------------ protocolo

    def _cabeceras(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
            # El transporte stateless puede contestar JSON o un evento SSE: se aceptan los dos.
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": VERSION_PROTOCOLO,
        }

    def _rpc(self, metodo: str, params: dict | None = None) -> tuple[dict, float, int]:
        cuerpo = {"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": metodo}
        if params is not None:
            cuerpo["params"] = params
        inicio = time.perf_counter()
        try:
            r = self._http.post(self.url, content=json.dumps(cuerpo), headers=self._cabeceras())
        except httpx.HTTPError as e:
            raise ErrorTransporte(f"{metodo}: {e}") from e
        latencia = (time.perf_counter() - inicio) * 1000
        return self._cuerpo(r, metodo), latencia, r.status_code

    @staticmethod
    def _cuerpo(r: httpx.Response, metodo: str) -> dict:
        texto = r.text or ""
        if r.headers.get("content-type", "").startswith("text/event-stream"):
            # Un solo evento: se toma la última línea data:.
            datos = [l[5:].strip() for l in texto.splitlines() if l.startswith("data:")]
            texto = datos[-1] if datos else ""
        if not texto.strip():
            raise ErrorTransporte(f"{metodo}: respuesta vacía con HTTP {r.status_code}")
        try:
            return json.loads(texto)
        except json.JSONDecodeError as e:
            raise ErrorTransporte(f"{metodo}: HTTP {r.status_code} y cuerpo no JSON ({texto[:120]})") from e

    # ------------------------------------------------------------------ operaciones

    def listar_herramientas(self) -> list[dict]:
        cuerpo, _, _ = self._rpc("tools/list")
        if "error" in cuerpo:
            raise ErrorTransporte(f"tools/list: {cuerpo['error']}")
        return cuerpo.get("result", {}).get("tools", [])

    def llamar(self, herramienta: str, argumentos: dict | None = None) -> Respuesta:
        cuerpo, latencia, http_estado = self._rpc(
            "tools/call", {"name": herramienta, "arguments": argumentos or {}})

        if "error" in cuerpo:
            # Error de protocolo: herramienta inexistente, argumentos que no pasan el esquema, token
            # inválido. No es lo mismo que una herramienta que corrió y devolvió isError.
            return Respuesta(herramienta=herramienta, latencia_ms=latencia, http_estado=http_estado,
                             es_error=True, texto=str(cuerpo["error"].get("message", "")),
                             error_rpc=cuerpo["error"])

        resultado = cuerpo.get("result", {})
        textos = [c.get("text", "") for c in resultado.get("content", []) if c.get("type") == "text"]
        texto = "\n".join(textos)
        meta = resultado.get("_meta") or resultado.get("meta") or {}
        return Respuesta(
            herramienta=herramienta,
            latencia_ms=latencia,
            http_estado=http_estado,
            es_error=bool(resultado.get("isError")),
            texto=texto,
            estructurado=resultado.get("structuredContent"),
            trace_id=meta.get("traceId"),
            resultado_chars=len(json.dumps(resultado.get("structuredContent") or {}, ensure_ascii=False)),
        )
