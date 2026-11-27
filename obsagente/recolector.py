"""Muestreo del uso de recursos mientras el agente trabaja.

La latencia sola no dice si el sistema aguanta: 300 ms con el procesador al 20% y con la memoria al
borde del tope son dos situaciones distintas. Acá se toma una foto cada pocos segundos de lo que el
cliente no puede ver —memoria de la JVM, procesador, hilos, conexiones a la base— y se guarda con su
hora, para después cruzarla con las llamadas por traza o por tiempo.

Las series salen de `/actuator/prometheus`, que es el propio proceso informando de sí mismo. Como
complemento se mide el proceso Java desde el sistema operativo (psutil), porque si el proceso se
queda sin aire, lo último que va a lograr es contestar su propia métrica.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from .cliente_erp import ClienteErp, ErrorErp


def proceso_java() -> "object | None":
    """El proceso del backend, si se lo puede identificar. Sin psutil o sin permiso, None."""
    try:
        import psutil
    except ImportError:
        return None
    for proceso in psutil.process_iter(["name", "cmdline"]):
        try:
            nombre = (proceso.info.get("name") or "").lower()
            if "java" not in nombre:
                continue
            linea = " ".join(proceso.info.get("cmdline") or []).lower()
            if "back-erp" in linea or "backerpapplication" in linea:
                return proceso
        except Exception:
            continue
    return None


class Recolector:
    """Hilo que muestrea hasta que se le pide parar. Nunca interrumpe la corrida si falla."""

    def __init__(self, cliente: ClienteErp, destino: Path, intervalo: float = 2.0):
        self.cliente = cliente
        self.destino = destino
        self.intervalo = intervalo
        self._parar = threading.Event()
        self._hilo = threading.Thread(target=self._bucle, daemon=True)
        self.muestras = 0
        self.ultimo_error: str | None = None

    def __enter__(self) -> "Recolector":
        self._hilo.start()
        return self

    def __exit__(self, *_) -> None:
        self.parar()

    def parar(self) -> None:
        self._parar.set()
        self._hilo.join(timeout=self.intervalo + 5)

    def _bucle(self) -> None:
        proceso = proceso_java()
        with self.destino.open("a", encoding="utf-8") as salida:
            while not self._parar.is_set():
                fila = self._muestra(proceso)
                if fila:
                    salida.write(json.dumps(fila, ensure_ascii=False) + "\n")
                    salida.flush()
                    self.muestras += 1
                self._parar.wait(self.intervalo)

    def _muestra(self, proceso) -> dict | None:
        try:
            fila = self.cliente.metricas().como_fila()
        except (ErrorErp, Exception) as e:  # noqa: BLE001 - medir no puede romper la corrida
            self.ultimo_error = str(e)
            fila = {"ts": time.time(), "error": str(e)[:200]}
        if proceso is not None:
            try:
                with proceso.oneshot():
                    fila["so_cpu_porciento"] = proceso.cpu_percent(interval=None)
                    fila["so_rss_mb"] = round(proceso.memory_info().rss / 1_048_576, 2)
                    fila["so_hilos"] = proceso.num_threads()
            except Exception:  # noqa: BLE001 - el proceso puede haberse ido
                pass
        return fila
