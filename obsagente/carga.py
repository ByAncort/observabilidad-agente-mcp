"""Rampa de concurrencia: hasta dónde aguanta el agente y qué se rompe primero.

Se sube la cantidad de llamadas en paralelo por escalones y se mira qué pasa con la latencia, con
los errores y con los recursos del servidor. El objetivo no es un número de marketing sino encontrar
el límite real y saber cuál es: el pool de conexiones, la memoria, el procesador o una regla del
propio agente.

Dato que conviene tener claro antes de leer los resultados: el servidor limita cada conexión a 60
llamadas por minuto, o sea una por segundo. Con cualquier concurrencia eso se alcanza en seguida y
las llamadas siguientes vuelven denegadas. Por eso la rampa separa "denegada por límite" de "falló":
lo primero es el agente defendiéndose, y es información sobre el diseño, no sobre el rendimiento.
"""
from __future__ import annotations

import json
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .cliente_erp import ClienteErp, ErrorErp
from .cliente_mcp import ClienteMcp, ErrorTransporte
from .config import Config
from .metricas import percentil
from .recolector import Recolector

# Solo lectura y de costo distinto: una búsqueda paginada, un reporte que cruza tablas y una
# consulta liviana. Mezclarlas se parece más al uso real que repetir la más barata.
MEZCLA = [
    ("sales_invoices_search", {"size": 10}),
    ("products_search", {"size": 10}),
    ("dashboard_summary", {}),
    ("warehouses_list", {}),
]


@dataclass
class Escalon:
    concurrencia: int
    llamadas: int = 0
    ok: int = 0
    limitadas: int = 0
    errores: int = 0
    latencias: list[float] = field(default_factory=list)
    duracion_s: float = 0.0

    def resumen(self) -> dict:
        return {
            "concurrencia": self.concurrencia,
            "llamadas": self.llamadas,
            "ok": self.ok,
            "limitadas": self.limitadas,
            "errores": self.errores,
            "duracion_s": round(self.duracion_s, 2),
            "llamadas_por_segundo": round(self.llamadas / self.duracion_s, 2) if self.duracion_s else None,
            "ok_por_segundo": round(self.ok / self.duracion_s, 2) if self.duracion_s else None,
            "p50_ms": percentil(self.latencias, 0.50),
            "p95_ms": percentil(self.latencias, 0.95),
            "p99_ms": percentil(self.latencias, 0.99),
            "maximo_ms": round(max(self.latencias), 2) if self.latencias else None,
            "promedio_ms": round(statistics.fmean(self.latencias), 2) if self.latencias else None,
        }


def ejecutar(cfg: Config, token: str, escalones: list[int], segundos: int = 20,
             recursos: bool = True) -> tuple[Path, list[dict]]:
    corrida = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    destino = cfg.dir_datos("carga") / f"{corrida}.jsonl"

    erp = None
    recolector = None
    if recursos and cfg.erp_email and cfg.erp_password:
        erp = ClienteErp(cfg.erp_url, cfg.observability_token)
        try:
            erp.entrar(cfg.erp_email, cfg.erp_password)
            recolector = Recolector(erp, cfg.dir_datos("recursos") / f"carga-{corrida}.jsonl", intervalo=1.0)
            recolector.__enter__()
        except ErrorErp as e:
            print(f"  aviso: sin muestreo de recursos: {e}")
            erp = None

    resumenes: list[dict] = []
    with destino.open("w", encoding="utf-8") as salida:
        try:
            for concurrencia in escalones:
                print(f"  escalón de {concurrencia} en paralelo por {segundos} s...")
                escalon = _escalon(cfg, token, concurrencia, segundos, salida, corrida)
                resumen = escalon.resumen()
                resumenes.append(resumen)
                print(f"    {resumen['llamadas']} llamadas · {resumen['ok']} ok · "
                      f"{resumen['limitadas']} limitadas · p95 {resumen['p95_ms']} ms")
        finally:
            if recolector:
                recolector.parar()
            if erp:
                erp.cerrar()

    (destino.with_suffix(".resumen.json")).write_text(
        json.dumps({"corrida": corrida, "segundos_por_escalon": segundos, "escalones": resumenes},
                   indent=2, ensure_ascii=False), encoding="utf-8")
    return destino, resumenes


def _escalon(cfg: Config, token: str, concurrencia: int, segundos: int, salida, corrida: str) -> Escalon:
    escalon = Escalon(concurrencia=concurrencia)
    candado = threading.Lock()
    fin = time.monotonic() + segundos
    contador = {"i": 0}

    def trabajador(indice: int) -> None:
        # Un cliente HTTP por hilo: httpx.Client no está pensado para compartirse sin sincronizar.
        with ClienteMcp(cfg.mcp_url, token) as agente:
            while time.monotonic() < fin:
                with candado:
                    contador["i"] += 1
                    herramienta, argumentos = MEZCLA[contador["i"] % len(MEZCLA)]
                fila = _llamada(agente, herramienta, argumentos, concurrencia, corrida)
                with candado:
                    escalon.llamadas += 1
                    if fila["estado"] == "ok":
                        escalon.ok += 1
                    elif fila["estado"] == "limitada":
                        escalon.limitadas += 1
                    else:
                        escalon.errores += 1
                    if fila["latencia_ms"] is not None:
                        escalon.latencias.append(fila["latencia_ms"])
                    salida.write(json.dumps(fila, ensure_ascii=False) + "\n")

    inicio = time.monotonic()
    with ThreadPoolExecutor(max_workers=concurrencia) as pool:
        list(pool.map(trabajador, range(concurrencia)))
    escalon.duracion_s = time.monotonic() - inicio
    salida.flush()
    return escalon


def _llamada(agente: ClienteMcp, herramienta: str, argumentos: dict, concurrencia: int, corrida: str) -> dict:
    ts = datetime.now(timezone.utc).isoformat()
    try:
        respuesta = agente.llamar(herramienta, argumentos)
    except ErrorTransporte as e:
        return {"corrida": corrida, "ts": ts, "concurrencia": concurrencia, "herramienta": herramienta,
                "estado": "sin_respuesta", "latencia_ms": None, "trace_id": None, "motivo": str(e)[:150]}

    if not respuesta.es_error:
        estado = "ok"
    elif "Demasiadas llamadas" in respuesta.texto:
        estado = "limitada"
    else:
        estado = "error"
    return {
        "corrida": corrida, "ts": ts, "concurrencia": concurrencia, "herramienta": herramienta,
        "estado": estado, "latencia_ms": round(respuesta.latencia_ms, 2),
        "trace_id": respuesta.trace_id,
        "resultado_chars": respuesta.resultado_chars,
        "motivo": respuesta.texto[:150] if respuesta.es_error else "",
    }
