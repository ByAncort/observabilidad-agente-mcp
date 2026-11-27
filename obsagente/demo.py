"""Datos sintéticos para ver el tablero sin levantar el ERP.

Esto **no son mediciones**: son números inventados con una semilla fija, para que quien reciba el
repositorio pueda abrir el tablero y entender qué muestra antes de tener el ERP andando. Cada
archivo y cada fila quedan marcados con `sintetico: true`, el tablero lo avisa arriba en rojo y el
informe no debe usar ninguna cifra de acá.

Las corridas de verdad van a `datos/corridas/`, que está en .gitignore.
"""
from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import Config
from .escenarios import cargar

SEMILLA = 20261126
CORRIDA = "DEMO-SINTETICA"

# Perfil de latencia por herramienta, en milisegundos: (centro, dispersión). Elegidos para que el
# tablero muestre algo parecido a lo que se ve en una API interna, no para imitar al ERP real.
PERFIL = {
    "dashboard_summary": (420, 90),
    "sales_report": (310, 70),
    "accounting_trial_balance": (280, 60),
    "cash_forecast": (260, 55),
    "f29_proposal": (240, 50),
    "sales_invoices_search": (120, 30),
    "purchase_invoices_search": (120, 30),
    "companies_search": (95, 25),
    "products_search": (90, 22),
    "journal_entries_search": (140, 35),
    "inventory_low_stock": (150, 40),
    "warehouses_list": (45, 10),
    "economic_indicators": (380, 160),
    "sales_invoice_get": (70, 18),
}
POR_DEFECTO = (110, 30)


def generar(cfg: Config, repeticiones: int = 5) -> dict[str, Path]:
    azar = random.Random(SEMILLA)
    destino = cfg.datos / "demo"
    destino.mkdir(parents=True, exist_ok=True)
    escenarios = cargar()
    inicio = datetime.now(timezone.utc) - timedelta(minutes=12)

    corrida: list[dict] = []
    telemetria: list[dict] = []
    reloj = inicio
    contador = 0
    for repeticion in range(1, repeticiones + 1):
        for escenario in escenarios:
            contador += 1
            centro, dispersion = PERFIL.get(escenario.herramienta, POR_DEFECTO)
            servidor_ms = max(5.0, azar.gauss(centro, dispersion))
            if contador % 97 == 0:
                servidor_ms *= azar.uniform(6, 11)  # una pausa ocasional: cola larga
            if escenario.familia == "acceso":
                servidor_ms = max(1.0, azar.gauss(6, 2))  # corta por scope, sin tocar la base
            cliente_ms = servidor_ms + max(2.0, azar.gauss(22, 8))
            traza = f"{azar.getrandbits(32):08x}"
            reloj += timedelta(milliseconds=cliente_ms + azar.uniform(5, 60))

            estado, acierto, motivo = _resultado(escenario, azar, contador)
            chars = 0 if estado != "ok" else int(abs(azar.gauss(2600, 2000))) + 120
            if escenario.herramienta in ("sales_invoices_search", "products_search") and estado == "ok":
                chars = int(abs(azar.gauss(14000, 6000))) + 500

            corrida.append({
                "corrida_id": CORRIDA, "sintetico": True, "ts": reloj.isoformat(),
                "escenario": escenario.id, "familia": escenario.familia,
                "herramienta": escenario.herramienta, "repeticion": repeticion,
                "estado_esperado": escenario.estado, "estado_observado": estado,
                "acierto": acierto, "motivo": motivo,
                "latencia_ms": round(cliente_ms, 2), "http_estado": 200, "trace_id": traza,
                "resultado_chars": chars,
                "observado": _observado(escenario, azar, estado, acierto),
                "esperado": None, "volatil": escenario.volatil,
            })
            telemetria.append({
                "sintetico": True, "ts": reloj.isoformat(), "trace_id": traza, "tenant_id": 3,
                "connection_id": 1, "user_id": 10, "client_name": "obsagente (demo)",
                "tool": escenario.herramienta, "write": escenario.familia == "acceso",
                "module": "SALES", "status": {"ok": "OK", "denegado": "DENIED", "error": "ERROR"}[estado],
                "detail": _detalle(escenario, estado), "entity_ref": None,
                "duration_ms": int(servidor_ms), "result_chars": chars,
            })

    recursos = _recursos(azar, inicio, reloj)
    carga = _carga(azar)

    archivos = {
        "corrida": destino / "corrida.jsonl",
        "telemetria": destino / "telemetria.jsonl",
        "recursos": destino / "recursos.jsonl",
        "carga": destino / "carga.resumen.json",
    }
    _escribir(archivos["corrida"], corrida)
    _escribir(archivos["telemetria"], telemetria)
    _escribir(archivos["recursos"], recursos)
    archivos["carga"].write_text(json.dumps({"sintetico": True, "corrida": CORRIDA,
                                             "segundos_por_escalon": 20, "escalones": carga},
                                            indent=2, ensure_ascii=False), encoding="utf-8")
    (destino / "LEEME.md").write_text(
        "# Datos sintéticos\n\n"
        "Generados con `obsagente demo`, con semilla fija. **No son mediciones del ERP.** Existen\n"
        "para que el tablero se pueda abrir y entender sin tener el backend levantado.\n\n"
        "Ninguna cifra de esta carpeta sirve como evidencia en el informe: para eso hay que correr\n"
        "`obsagente correr` contra el ERP y usar lo que queda en `datos/corridas/`.\n",
        encoding="utf-8")
    return archivos


def _resultado(escenario, azar: random.Random, contador: int) -> tuple[str, bool, str]:
    esperado = escenario.estado
    # Una falla cada tanto, para que el tablero muestre precisión por debajo del 100%.
    if contador % 53 == 0:
        if esperado == "ok":
            return "error", False, "el servidor no respondió a tiempo (sintético)"
        return "ok", False, "se esperaba un rechazo y la llamada pasó (sintético)"
    return esperado, True, ""


def _observado(escenario, azar: random.Random, estado: str, acierto: bool):
    if estado != "ok":
        return estado
    if escenario.volatil:
        return round(azar.uniform(38000, 39000), 2)
    base = {"facturas_pagina_chica": 128, "facturas_pagina_grande": 128, "productos_pagina": 342,
            "clientes_pagina": 57}.get(escenario.id)
    if base is None:
        return f"{abs(hash(escenario.id)) % (16 ** 16):016x}"
    return base if acierto else base + 1


def _detalle(escenario, estado: str) -> str | None:
    if estado == "denegado":
        return "Sin scope erp.write"
    if estado == "error":
        return "Error interno" if escenario.estado == "ok" else "Solicitud inválida"
    return None


def _recursos(azar: random.Random, inicio: datetime, fin: datetime) -> list[dict]:
    muestras = []
    reloj = inicio
    heap = 420.0
    while reloj < fin:
        heap = min(1400.0, max(300.0, heap + azar.gauss(6, 25)))
        muestras.append({
            "sintetico": True, "ts": reloj.timestamp(),
            "cpu_proceso": round(min(0.95, max(0.02, azar.gauss(0.18, 0.08))), 4),
            "heap_usado_mb": round(heap, 1), "heap_maximo_mb": 2048.0,
            "hilos": 40 + azar.randrange(0, 12),
            "conexiones_activas": azar.choice([0, 0, 1, 1, 2, 3]),
            "conexiones_pendientes": azar.choice([0, 0, 0, 0, 1]),
            "gc_pausa_total_s": round(azar.uniform(0.2, 1.8), 3),
            "so_rss_mb": round(heap + azar.uniform(380, 460), 1),
        })
        reloj += timedelta(seconds=2)
    return muestras


def _carga(azar: random.Random) -> list[dict]:
    escalones = []
    for concurrencia in (1, 2, 4, 8, 16):
        # El techo del límite por conexión: una llamada por segundo, el resto vuelve limitada.
        llamadas = int(20 * concurrencia * azar.uniform(2.5, 3.5))
        ok = min(llamadas, 20)
        limitadas = llamadas - ok
        p50 = 120 + concurrencia * azar.uniform(6, 14)
        escalones.append({
            "sintetico": True, "concurrencia": concurrencia, "llamadas": llamadas, "ok": ok,
            "limitadas": limitadas, "errores": 0, "duracion_s": 20.0,
            "llamadas_por_segundo": round(llamadas / 20, 2), "ok_por_segundo": round(ok / 20, 2),
            "p50_ms": round(p50, 2), "p95_ms": round(p50 * azar.uniform(1.6, 2.4), 2),
            "p99_ms": round(p50 * azar.uniform(2.4, 3.6), 2),
            "maximo_ms": round(p50 * azar.uniform(3.5, 6.0), 2),
            "promedio_ms": round(p50 * 1.2, 2),
        })
    return escalones


def _escribir(archivo: Path, filas: list[dict]) -> None:
    with archivo.open("w", encoding="utf-8") as salida:
        for fila in filas:
            salida.write(json.dumps(fila, ensure_ascii=False) + "\n")
