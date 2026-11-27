"""Las métricas, calculadas sobre lo que quedó registrado.

Cinco definiciones, que es lo que hay que poder defender:

- **Precisión**: llamadas que terminaron como el escenario esperaba, sobre el total. Incluye los
  escenarios inválidos y los de control de acceso: rechazar lo que hay que rechazar también es
  responder bien.
- **Consistencia**: para cada escenario, qué fracción de sus repeticiones devolvió el mismo valor.
  Se mide sobre el valor que el escenario declara observar, no sobre el texto completo, porque un
  identificador o un orden distinto no es una inconsistencia que le importe a nadie. Los escenarios
  marcados volátiles quedan fuera: sus datos cambian solos.
- **Frecuencia de errores**: fallas de verdad, separadas de las denegaciones esperadas. Un agente que
  deniega bien no puede medirse peor que uno que deja pasar todo.
- **Latencia**: percentiles, no promedio. El promedio esconde justo la cola que el usuario nota.
- **Uso de recursos**: lo que el cliente no puede ver (memoria, procesador, conexiones), más el
  tamaño de la respuesta, que es el costo en contexto que cada herramienta le pasa al modelo.
"""
from __future__ import annotations

import json
import statistics
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any


def percentil(valores: list[float], p: float) -> float | None:
    """Percentil por interpolación lineal. Con una sola muestra devuelve esa muestra."""
    if not valores:
        return None
    datos = sorted(valores)
    if len(datos) == 1:
        return round(datos[0], 2)
    posicion = (len(datos) - 1) * p
    bajo = int(posicion)
    alto = min(bajo + 1, len(datos) - 1)
    peso = posicion - bajo
    return round(datos[bajo] * (1 - peso) + datos[alto] * peso, 2)


def _duracion_segundos(filas: list[dict]) -> float:
    marcas = [datetime.fromisoformat(f["ts"]) for f in filas if f.get("ts")]
    if len(marcas) < 2:
        return 0.0
    return max((max(marcas) - min(marcas)).total_seconds(), 0.001)


def consistencia_por_escenario(filas: list[dict]) -> dict[str, dict[str, Any]]:
    """Por escenario: fracción de repeticiones con el mismo valor y variación de su latencia."""
    por_escenario: dict[str, list[dict]] = defaultdict(list)
    for fila in filas:
        por_escenario[fila["escenario"]].append(fila)

    resultado: dict[str, dict[str, Any]] = {}
    for escenario, llamadas in por_escenario.items():
        valores = [json.dumps(l.get("observado"), sort_keys=True, default=str) for l in llamadas]
        mas_comun = Counter(valores).most_common(1)[0][1] if valores else 0
        latencias = [l["latencia_ms"] for l in llamadas if l.get("latencia_ms") is not None]
        promedio = statistics.fmean(latencias) if latencias else 0.0
        resultado[escenario] = {
            "repeticiones": len(llamadas),
            "valores_distintos": len(set(valores)),
            "estable": len(set(valores)) == 1,
            "fraccion_igual": round(mas_comun / len(llamadas), 4) if llamadas else 0.0,
            "volatil": bool(llamadas[0].get("volatil")),
            "familia": llamadas[0].get("familia"),
            "herramienta": llamadas[0].get("herramienta"),
            "latencia_promedio_ms": round(promedio, 2),
            "latencia_cv": round(statistics.pstdev(latencias) / promedio, 4)
            if len(latencias) > 1 and promedio else 0.0,
            "aciertos": sum(1 for l in llamadas if l.get("acierto")),
        }
    return resultado


def por_herramienta(filas: list[dict]) -> dict[str, dict[str, Any]]:
    agrupado: dict[str, list[dict]] = defaultdict(list)
    for fila in filas:
        agrupado[fila["herramienta"]].append(fila)

    salida: dict[str, dict[str, Any]] = {}
    for herramienta, llamadas in agrupado.items():
        latencias = [l["latencia_ms"] for l in llamadas if l.get("latencia_ms") is not None]
        tamanos = [l.get("resultado_chars") or 0 for l in llamadas]
        salida[herramienta] = {
            "llamadas": len(llamadas),
            "aciertos": sum(1 for l in llamadas if l.get("acierto")),
            "precision": round(sum(1 for l in llamadas if l.get("acierto")) / len(llamadas), 4),
            "errores": sum(1 for l in llamadas if l.get("estado_observado") in ("error", "sin_respuesta")
                           and l.get("estado_esperado") != "error"),
            "p50_ms": percentil(latencias, 0.50),
            "p95_ms": percentil(latencias, 0.95),
            "p99_ms": percentil(latencias, 0.99),
            "maximo_ms": round(max(latencias), 2) if latencias else None,
            "chars_promedio": round(statistics.fmean(tamanos), 1) if tamanos else 0,
            "chars_maximo": max(tamanos) if tamanos else 0,
        }
    return salida


def recursos(archivo: Path | None) -> dict[str, Any]:
    if not archivo or not archivo.exists():
        return {}
    muestras = [json.loads(l) for l in archivo.read_text(encoding="utf-8").splitlines() if l.strip()]
    utiles = [m for m in muestras if "error" not in m]
    if not utiles:
        return {"muestras": len(muestras), "sin_datos": True}

    def serie(clave: str) -> list[float]:
        return [m[clave] for m in utiles if isinstance(m.get(clave), (int, float))]

    heap = serie("heap_usado_mb")
    cpu = serie("cpu_proceso")
    activas = serie("conexiones_activas")
    pendientes = serie("conexiones_pendientes")
    rss = serie("so_rss_mb")
    return {
        "muestras": len(utiles),
        "heap_usado_mb_maximo": round(max(heap), 1) if heap else None,
        "heap_usado_mb_promedio": round(statistics.fmean(heap), 1) if heap else None,
        "heap_maximo_mb": utiles[-1].get("heap_maximo_mb"),
        "cpu_proceso_maximo": round(max(cpu), 4) if cpu else None,
        "cpu_proceso_promedio": round(statistics.fmean(cpu), 4) if cpu else None,
        "conexiones_activas_maximo": max(activas) if activas else None,
        "conexiones_pendientes_maximo": max(pendientes) if pendientes else None,
        "rss_mb_maximo": round(max(rss), 1) if rss else None,
    }


def calcular(filas: list[dict], archivo_recursos: Path | None = None) -> dict[str, Any]:
    if not filas:
        raise ValueError("La corrida no tiene llamadas")

    total = len(filas)
    aciertos = sum(1 for f in filas if f.get("acierto"))
    errores = [f for f in filas if f.get("estado_observado") in ("error", "sin_respuesta")
               and f.get("estado_esperado") != "error"]
    sin_respuesta = [f for f in filas if f.get("estado_observado") == "sin_respuesta"]
    denegados_inesperados = [f for f in filas if f.get("estado_observado") == "denegado"
                             and f.get("estado_esperado") != "denegado"]
    latencias = [f["latencia_ms"] for f in filas if f.get("latencia_ms") is not None]

    por_familia = {}
    for familia in sorted({f["familia"] for f in filas}):
        del_grupo = [f for f in filas if f["familia"] == familia]
        por_familia[familia] = {
            "llamadas": len(del_grupo),
            "precision": round(sum(1 for f in del_grupo if f.get("acierto")) / len(del_grupo), 4),
        }

    consistencia = consistencia_por_escenario(filas)
    medibles = [c for c in consistencia.values() if not c["volatil"] and c["repeticiones"] > 1]
    duracion = _duracion_segundos(filas)

    return {
        "llamadas": total,
        "escenarios": len({f["escenario"] for f in filas}),
        "duracion_s": round(duracion, 2),
        "llamadas_por_segundo": round(total / duracion, 2) if duracion else None,
        "precision": round(aciertos / total, 4),
        "precision_por_familia": por_familia,
        "consistencia": round(statistics.fmean([c["fraccion_igual"] for c in medibles]), 4) if medibles else None,
        "escenarios_inestables": sorted(e for e, c in consistencia.items()
                                        if not c["volatil"] and c["repeticiones"] > 1 and not c["estable"]),
        "tasa_error": round(len(errores) / total, 4),
        "errores": len(errores),
        "sin_respuesta": len(sin_respuesta),
        "denegados_inesperados": len(denegados_inesperados),
        "latencia": {
            "p50_ms": percentil(latencias, 0.50),
            "p95_ms": percentil(latencias, 0.95),
            "p99_ms": percentil(latencias, 0.99),
            "maximo_ms": round(max(latencias), 2) if latencias else None,
            "promedio_ms": round(statistics.fmean(latencias), 2) if latencias else None,
        },
        "por_herramienta": por_herramienta(filas),
        "consistencia_por_escenario": consistencia,
        "recursos": recursos(archivo_recursos),
        "fallas": [{"escenario": f["escenario"], "herramienta": f["herramienta"],
                    "repeticion": f["repeticion"], "motivo": f.get("motivo", "")[:200],
                    "trace_id": f.get("trace_id")}
                   for f in filas if not f.get("acierto")],
    }


def resumen_markdown(m: dict[str, Any], corrida: str) -> str:
    """Resumen para pegar en el informe, con las cifras que el informe necesita."""
    lat = m["latencia"]
    rec = m.get("recursos") or {}
    lineas = [
        f"# Corrida {corrida}",
        "",
        f"- Llamadas: **{m['llamadas']}** en {m['escenarios']} escenarios, {m['duracion_s']} s "
        f"({m['llamadas_por_segundo']} llamadas/s)",
        f"- Precisión: **{m['precision']:.1%}**",
        f"- Consistencia: **{'sin datos' if m['consistencia'] is None else format(m['consistencia'], '.1%')}**",
        f"- Tasa de error: **{m['tasa_error']:.2%}** ({m['errores']} fallas, "
        f"{m['sin_respuesta']} sin respuesta, {m['denegados_inesperados']} denegaciones inesperadas)",
        f"- Latencia: p50 {lat['p50_ms']} ms · p95 {lat['p95_ms']} ms · p99 {lat['p99_ms']} ms · "
        f"máximo {lat['maximo_ms']} ms",
    ]
    if rec and not rec.get("sin_datos"):
        lineas.append(
            f"- Recursos: heap máximo {rec.get('heap_usado_mb_maximo')} MB de {rec.get('heap_maximo_mb')} MB · "
            f"CPU del proceso máximo {rec.get('cpu_proceso_maximo')} · "
            f"conexiones activas máximo {rec.get('conexiones_activas_maximo')}")

    lineas += ["", "## Precisión por familia", "", "| Familia | Llamadas | Precisión |", "|---|---|---|"]
    for familia, datos in m["precision_por_familia"].items():
        lineas.append(f"| {familia} | {datos['llamadas']} | {datos['precision']:.1%} |")

    lineas += ["", "## Por herramienta", "",
               "| Herramienta | Llamadas | Precisión | p50 ms | p95 ms | Chars promedio |",
               "|---|---|---|---|---|---|"]
    for herramienta, datos in sorted(m["por_herramienta"].items(),
                                     key=lambda kv: kv[1]["p95_ms"] or 0, reverse=True):
        lineas.append(f"| {herramienta} | {datos['llamadas']} | {datos['precision']:.1%} | "
                      f"{datos['p50_ms']} | {datos['p95_ms']} | {datos['chars_promedio']} |")

    if m["escenarios_inestables"]:
        lineas += ["", "## Escenarios que no repitieron el mismo valor", ""]
        lineas += [f"- {e}" for e in m["escenarios_inestables"]]
    if m["fallas"]:
        lineas += ["", "## Fallas", ""]
        for falla in m["fallas"][:30]:
            traza = f" (traza {falla['trace_id']})" if falla.get("trace_id") else ""
            lineas.append(f"- **{falla['escenario']}** rep. {falla['repeticion']}{traza}: {falla['motivo']}")
    return "\n".join(lineas) + "\n"
