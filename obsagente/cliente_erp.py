"""Cliente de la API REST del ERP: la verdad de referencia y la bitácora del agente.

Dos usos, los dos imprescindibles para medir:

- **Verdad de referencia.** Para saber si el agente contesta bien hay que saber qué es "bien". Se
  calcula con la misma API que usa la aplicación web, que es la fuente autorizada: si el MCP y la
  web no dicen lo mismo sobre las mismas facturas, eso es exactamente el hallazgo.
- **Bitácora y métricas.** La ventana de llamadas (`/api/integrations/organization/activity/export`)
  y las métricas del proceso (`/actuator/prometheus`), que es lo que el cliente no puede medir por
  su cuenta: tiempo dentro del servidor, memoria, conexiones a la base.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import httpx


class ErrorErp(RuntimeError):
    pass


@dataclass
class Metricas:
    """Una lectura de /actuator/prometheus ya reducida a lo que interesa."""

    ts: float
    cpu_proceso: float | None
    heap_usado_bytes: float | None
    heap_maximo_bytes: float | None
    hilos: float | None
    conexiones_activas: float | None
    conexiones_pendientes: float | None
    gc_pausa_total_s: float | None
    llamadas_por_estado: dict[str, float]

    def como_fila(self) -> dict[str, Any]:
        fila = {
            "ts": self.ts,
            "cpu_proceso": self.cpu_proceso,
            "heap_usado_mb": None if self.heap_usado_bytes is None else round(self.heap_usado_bytes / 1_048_576, 2),
            "heap_maximo_mb": None if self.heap_maximo_bytes is None else round(self.heap_maximo_bytes / 1_048_576, 2),
            "hilos": self.hilos,
            "conexiones_activas": self.conexiones_activas,
            "conexiones_pendientes": self.conexiones_pendientes,
            "gc_pausa_total_s": self.gc_pausa_total_s,
        }
        for estado, valor in self.llamadas_por_estado.items():
            fila[f"llamadas_{estado.lower()}"] = valor
        return fila


class ClienteErp:
    def __init__(self, base_url: str, observability_token: str = "", timeout: float = 30.0):
        self.base_url = base_url.rstrip("/")
        self.observability_token = observability_token
        self._http = httpx.Client(timeout=timeout)
        self._jwt: str | None = None

    def cerrar(self) -> None:
        self._http.close()

    def __enter__(self) -> "ClienteErp":
        return self

    def __exit__(self, *_) -> None:
        self.cerrar()

    # ------------------------------------------------------------------ sesión

    def entrar(self, email: str, password: str) -> None:
        r = self._http.post(f"{self.base_url}/api/auth/login", json={"email": email, "password": password})
        if r.status_code != 200:
            raise ErrorErp(f"El login falló con HTTP {r.status_code}: {r.text[:200]}")
        self._jwt = r.json().get("token")
        if not self._jwt:
            raise ErrorErp("El login no devolvió token")

    def _autenticado(self) -> dict[str, str]:
        if not self._jwt:
            raise ErrorErp("Hay que llamar a entrar() antes de usar la API del ERP")
        return {"Authorization": f"Bearer {self._jwt}"}

    def get(self, ruta: str, params: dict | None = None) -> Any:
        r = self._http.get(f"{self.base_url}{ruta}", params=params, headers=self._autenticado())
        if r.status_code != 200:
            raise ErrorErp(f"GET {ruta} respondió HTTP {r.status_code}: {r.text[:200]}")
        return r.json()

    # ------------------------------------------------------------------ bitácora

    def bitacora(self, desde: str, hasta: str, pagina: int = 0, tamano: int = 1000) -> tuple[list[dict], int]:
        """Una página de la bitácora y el total de la ventana, para saber cuándo parar."""
        r = self._http.get(
            f"{self.base_url}/api/integrations/organization/activity/export",
            params={"desde": desde, "hasta": hasta, "page": pagina, "size": tamano},
            headers=self._autenticado())
        if r.status_code != 200:
            raise ErrorErp(f"La bitácora respondió HTTP {r.status_code}: {r.text[:200]}. "
                           "Hace falta el permiso INTEGRATIONS:MANAGE.")
        return r.json(), int(r.headers.get("X-Total-Count", "0"))

    def bitacora_completa(self, desde: str, hasta: str, tamano: int = 1000) -> list[dict]:
        llamadas: list[dict] = []
        pagina = 0
        while True:
            lote, total = self.bitacora(desde, hasta, pagina, tamano)
            llamadas.extend(lote)
            if len(llamadas) >= total or not lote:
                return llamadas
            pagina += 1

    # ------------------------------------------------------------------ métricas del proceso

    def metricas(self) -> Metricas:
        cabeceras = {}
        if self.observability_token:
            cabeceras["Authorization"] = f"Bearer {self.observability_token}"
        r = self._http.get(f"{self.base_url}/actuator/prometheus", headers=cabeceras)
        if r.status_code == 401:
            raise ErrorErp("/actuator pidió el token de observabilidad (OBSERVABILITY_TOKEN)")
        if r.status_code != 200:
            raise ErrorErp(f"/actuator/prometheus respondió HTTP {r.status_code}")
        return self.interpretar_prometheus(r.text, time.time())

    @staticmethod
    def interpretar_prometheus(texto: str, ts: float) -> Metricas:
        """Del texto de Prometheus a las pocas series que se grafican."""
        series: dict[str, float] = {}
        llamadas: dict[str, float] = {}
        heap_usado = 0.0
        heap_maximo = 0.0
        gc_total = 0.0
        for linea in texto.splitlines():
            if not linea or linea.startswith("#"):
                continue
            nombre, _, valor = linea.rpartition(" ")
            try:
                numero = float(valor)
            except ValueError:
                continue
            if nombre.startswith("jvm_memory_used_bytes") and 'area="heap"' in nombre:
                heap_usado += numero
            elif nombre.startswith("jvm_memory_max_bytes") and 'area="heap"' in nombre and numero > 0:
                heap_maximo += numero
            elif nombre.startswith("jvm_gc_pause_seconds_sum"):
                gc_total += numero
            elif nombre.startswith("mcp_tool_calls_total"):
                estado = ClienteErp._etiqueta(nombre, "status") or "DESCONOCIDO"
                llamadas[estado] = llamadas.get(estado, 0.0) + numero
            else:
                for clave, prefijo in (("cpu_proceso", "process_cpu_usage"),
                                       ("hilos", "jvm_threads_live_threads"),
                                       ("conexiones_activas", "hikaricp_connections_active"),
                                       ("conexiones_pendientes", "hikaricp_connections_pending")):
                    if nombre.startswith(prefijo):
                        series[clave] = numero
        return Metricas(
            ts=ts,
            cpu_proceso=series.get("cpu_proceso"),
            heap_usado_bytes=heap_usado or None,
            heap_maximo_bytes=heap_maximo or None,
            hilos=series.get("hilos"),
            conexiones_activas=series.get("conexiones_activas"),
            conexiones_pendientes=series.get("conexiones_pendientes"),
            gc_pausa_total_s=gc_total or None,
            llamadas_por_estado=llamadas,
        )

    @staticmethod
    def _etiqueta(nombre: str, etiqueta: str) -> str | None:
        marca = f'{etiqueta}="'
        if marca not in nombre:
            return None
        resto = nombre.split(marca, 1)[1]
        return resto.split('"', 1)[0]
