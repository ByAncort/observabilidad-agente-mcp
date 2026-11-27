"""Análisis de los registros: qué dicen los números y dónde mirar en el código.

Esto detecta **señales con evidencia**, no conclusiones. Cada hallazgo trae las cifras que lo
sostienen y el lugar del código al que apuntan, y ahí se detiene: la interpretación, la decisión de
qué arreglar primero y la justificación técnica son del equipo. Un informe cuya conclusión la
escribió una herramienta no se puede defender, y la pauta de la evaluación además lo prohíbe.

Las tres fuentes se cruzan por `trace_id`:

- lo que midió el cliente (`datos/corridas/*.jsonl`): latencia extremo a extremo y acierto;
- lo que midió el servidor (`mcp-telemetria.jsonl` o la bitácora exportada): tiempo adentro,
  estado y tamaño de la respuesta;
- el uso de recursos muestreado en paralelo (`datos/recursos/*.jsonl`).
"""
from __future__ import annotations

import json
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .metricas import percentil

# Umbrales explícitos y en un solo lugar: cualquiera puede discutirlos, y hay que poder decir de
# dónde salieron. Son puntos de partida razonables para una API interna, no verdades universales.
UMBRAL_BRECHA_MS = 50.0          # diferencia cliente-servidor que ya no se explica por la red local
UMBRAL_COLA = 5.0                # máximo / p50: por encima hay pausas que no son el caso normal
UMBRAL_CHARS = 20_000            # tamaño de respuesta que empieza a comerse el contexto del modelo
UMBRAL_LENTA_FACTOR = 2.0        # p95 de una herramienta respecto del p95 de las demás


@dataclass
class Hallazgo:
    titulo: str
    evidencia: dict[str, Any]
    a_revisar: str = ""
    trazas: list[str] = field(default_factory=list)

    def como_dict(self) -> dict:
        return {"titulo": self.titulo, "evidencia": self.evidencia, "a_revisar": self.a_revisar,
                "trazas": self.trazas[:5]}


def leer_jsonl(archivo: Path) -> list[dict]:
    if not archivo or not archivo.exists():
        return []
    filas = []
    for linea in archivo.read_text(encoding="utf-8", errors="replace").splitlines():
        linea = linea.strip()
        if not linea:
            continue
        try:
            filas.append(json.loads(linea))
        except json.JSONDecodeError:
            # Una línea cortada (el archivo se estaba escribiendo) no invalida el resto.
            continue
    return filas


def en_ventana(filas: list[dict], inicio: str | None, fin: str | None) -> list[dict]:
    """
    Recorta la telemetría a la ventana de una corrida.

    El archivo que escribe el backend es acumulativo: trae las llamadas de hoy, las de ayer y las
    que dejaron las pruebas. Analizar el archivo entero mezcla corridas y las conclusiones salen de
    datos que no son los que se midieron.
    """
    desde, hasta = momento(inicio), momento(fin)
    if desde is None or hasta is None:
        return filas
    recortadas = []
    for f in filas:
        cuando = momento(f.get("ts"))
        if cuando is not None and desde <= cuando <= hasta:
            recortadas.append(f)
    return recortadas


def momento(valor) -> datetime | None:
    """
    Una marca de tiempo ISO, venga de donde venga.

    No alcanza con comparar textos: el backend escribe nanosegundos y termina en Z, y el harness
    escribe microsegundos y termina en +00:00. Son el mismo instante con dos escrituras distintas, y
    `fromisoformat` no acepta nueve decimales, así que se recortan a seis.
    """
    if not isinstance(valor, str) or not valor:
        return None
    texto = valor.strip().replace("Z", "+00:00")
    punto = texto.find(".")
    if punto != -1:
        fin_fraccion = punto + 1
        while fin_fraccion < len(texto) and texto[fin_fraccion].isdigit():
            fin_fraccion += 1
        texto = texto[:punto + 7] + texto[fin_fraccion:] if fin_fraccion - punto > 7 else texto
    try:
        return datetime.fromisoformat(texto)
    except ValueError:
        return None


def telemetria_por_traza(filas: list[dict]) -> dict[str, dict]:
    return {f["trace_id"]: f for f in filas if f.get("trace_id")}


def bitacora_por_traza(llamadas: list[dict]) -> dict[str, dict]:
    """La bitácora de la API usa traceId/durationMs; se normaliza al mismo nombre que la telemetría."""
    normalizadas = {}
    for l in llamadas:
        traza = l.get("traceId") or l.get("trace_id")
        if not traza:
            continue
        normalizadas[traza] = {
            "trace_id": traza,
            "tool": l.get("tool"),
            "status": l.get("status"),
            "detail": l.get("detail"),
            "duration_ms": l.get("durationMs", l.get("duration_ms")),
            "result_chars": l.get("resultChars", l.get("result_chars")),
            "ts": l.get("createdAt", l.get("ts")),
        }
    return normalizadas


# ------------------------------------------------------------------ hallazgos


def brecha_cliente_servidor(corrida: list[dict], servidor: dict[str, dict]) -> list[Hallazgo]:
    """Cuánto del tiempo que espera el cliente no se explica por el trabajo del servidor."""
    brechas: dict[str, list[float]] = defaultdict(list)
    sin_pareja = 0
    sin_traza: list[dict] = []
    for fila in corrida:
        traza = fila.get("trace_id")
        if not traza:
            # El servidor no le puso traza: la llamada no llegó al ejecutor, así que tampoco dejó
            # bitácora ni métrica. Es un agujero de observabilidad, no una llamada más.
            sin_traza.append(fila)
            continue
        if fila.get("latencia_ms") is None:
            continue
        del_servidor = servidor.get(traza)
        if not del_servidor or del_servidor.get("duration_ms") is None:
            sin_pareja += 1
            continue
        brechas[fila["herramienta"]].append(fila["latencia_ms"] - float(del_servidor["duration_ms"]))

    hallazgos: list[Hallazgo] = []
    for herramienta, valores in sorted(brechas.items(), key=lambda kv: -statistics.fmean(kv[1])):
        promedio = statistics.fmean(valores)
        if promedio < UMBRAL_BRECHA_MS:
            continue
        hallazgos.append(Hallazgo(
            titulo=f"{herramienta}: {promedio:.0f} ms de diferencia entre lo que mide el cliente y el servidor",
            evidencia={"muestras": len(valores), "brecha_promedio_ms": round(promedio, 1),
                       "brecha_p95_ms": percentil(valores, 0.95)},
            a_revisar="McpToolExecutor: serialización del resultado, filtros de la cadena de "
                      "seguridad y validación del esquema de entrada quedan fuera de duration_ms."))
    if sin_pareja:
        hallazgos.append(Hallazgo(
            titulo=f"{sin_pareja} llamadas del cliente no tienen su línea en el servidor",
            evidencia={"llamadas_sin_pareja": sin_pareja, "llamadas_cliente": len(corrida)},
            a_revisar="Observabilidad incompleta: o la telemetría no llegó a disco, o la ventana "
                      "descargada de la bitácora no cubre toda la corrida."))
    if sin_traza:
        herramientas = sorted({f.get("herramienta") for f in sin_traza})
        hallazgos.append(Hallazgo(
            titulo=f"{len(sin_traza)} de {len(corrida)} llamadas no dejaron ningún rastro en el "
                   "servidor: ni traza, ni bitácora, ni métrica",
            evidencia={"llamadas": len(sin_traza), "de_un_total_de": len(corrida),
                       "fraccion": round(len(sin_traza) / len(corrida), 3),
                       "herramientas": herramientas,
                       "escenarios": sorted({f.get("escenario") for f in sin_traza})[:10]},
            a_revisar="El SDK valida la entrada contra el JSON Schema antes de llamar a "
                      "McpToolExecutor, que es donde nace la traza y donde se registra todo. Una "
                      "llamada con argumentos mal formados se rechaza antes y queda invisible: el "
                      "administrador no ve en la bitácora que un cliente le está mandando "
                      "argumentos inválidos, y la tasa de error del panel no la cuenta."))
    return hallazgos


def herramientas_lentas(servidor: list[dict]) -> list[Hallazgo]:
    por_herramienta: dict[str, list[float]] = defaultdict(list)
    for fila in servidor:
        if fila.get("duration_ms") is not None:
            por_herramienta[fila.get("tool", "?")].append(float(fila["duration_ms"]))
    if not por_herramienta:
        return []

    hallazgos: list[Hallazgo] = []
    for herramienta, valores in por_herramienta.items():
        p95 = percentil(valores, 0.95) or 0
        p50 = percentil(valores, 0.50) or 0
        maximo = max(valores)
        # La referencia son las otras herramientas, no el conjunto: si la lenta es la que arma la
        # cola, compararla contra el p95 general la compara consigo misma y nunca se detecta.
        resto = [v for otra, lista in por_herramienta.items() if otra != herramienta for v in lista]
        p95_resto = percentil(resto, 0.95) or 0
        if p95_resto and p95 > p95_resto * UMBRAL_LENTA_FACTOR and len(valores) >= 3:
            hallazgos.append(Hallazgo(
                titulo=f"{herramienta} es de las más lentas: p95 {p95} ms contra {p95_resto} ms del "
                       "resto de las herramientas",
                evidencia={"llamadas": len(valores), "p50_ms": p50, "p95_ms": p95, "maximo_ms": maximo,
                           "p95_resto_ms": p95_resto},
                a_revisar=f"Consultas de la herramienta {herramienta}: cantidad de sentencias por "
                          "llamada y relaciones cargadas de más (N+1)."))
        if p50 and maximo / p50 > UMBRAL_COLA and len(valores) >= 5:
            hallazgos.append(Hallazgo(
                titulo=f"{herramienta} tiene una cola larga: el máximo es {maximo / p50:.1f} veces su p50",
                evidencia={"p50_ms": p50, "maximo_ms": maximo, "llamadas": len(valores)},
                a_revisar="Pausas de GC, espera por una conexión del pool o la primera llamada "
                          "(compilación JIT y cachés vacías)."))
    return hallazgos


def respuestas_grandes(servidor: list[dict]) -> list[Hallazgo]:
    tamanos: dict[str, list[int]] = defaultdict(list)
    for fila in servidor:
        if fila.get("result_chars"):
            tamanos[fila.get("tool", "?")].append(int(fila["result_chars"]))
    hallazgos = []
    for herramienta, valores in sorted(tamanos.items(), key=lambda kv: -max(kv[1])):
        if max(valores) < UMBRAL_CHARS:
            continue
        hallazgos.append(Hallazgo(
            titulo=f"{herramienta} devuelve hasta {max(valores)} caracteres en una sola llamada",
            evidencia={"llamadas": len(valores), "chars_maximo": max(valores),
                       "chars_p95": percentil([float(v) for v in valores], 0.95),
                       "tokens_aproximados": int(max(valores) / 4)},
            a_revisar="Tamaño de página y campos por fila de esa herramienta: lo que vuelve entra "
                      "al contexto del modelo en cada vuelta de la conversación."))
    return hallazgos


def errores_y_denegaciones(servidor: list[dict], esperados: set[str] | None = None) -> list[Hallazgo]:
    """
    Los rechazos y las denegaciones que el banco de escenarios pedía a propósito se descuentan: son
    el agente haciendo su trabajo. Sin ese descuento, la familia de escenarios inválidos aparecería
    como el principal problema del sistema, que es exactamente leer la medición al revés.
    """
    esperados = esperados or set()
    hallazgos: list[Hallazgo] = []
    errores = [f for f in servidor if f.get("status") == "ERROR" and f.get("trace_id") not in esperados]
    denegadas = [f for f in servidor if f.get("status") == "DENIED" and f.get("trace_id") not in esperados]
    descontados = sum(1 for f in servidor
                      if f.get("status") in ("ERROR", "DENIED") and f.get("trace_id") in esperados)
    if descontados:
        hallazgos.append(Hallazgo(
            titulo=f"{descontados} rechazos y denegaciones eran los esperados por los escenarios",
            evidencia={"descontados": descontados, "sobre_total": len(servidor)},
            a_revisar="No cuentan como falla: son los escenarios de las familias 'invalidos' y "
                      "'acceso' comprobando que el agente rechaza lo que tiene que rechazar."))

    motivos = Counter((f.get("detail") or "sin motivo") for f in errores)
    for motivo, veces in motivos.most_common(5):
        trazas = [f["trace_id"] for f in errores if (f.get("detail") or "sin motivo") == motivo][:5]
        hallazgos.append(Hallazgo(
            titulo=f"{veces} llamadas fallaron por: {motivo}",
            evidencia={"veces": veces, "sobre_total": len(servidor),
                       "herramientas": sorted({f.get("tool") for f in errores
                                               if (f.get("detail") or "sin motivo") == motivo})},
            a_revisar="Buscar la traza en el log de la aplicación: el detalle interno queda ahí y "
                      "no en la respuesta al modelo.",
            trazas=trazas))

    limitadas = [f for f in denegadas if "Límite de llamadas" in (f.get("detail") or "")]
    if limitadas:
        hallazgos.append(Hallazgo(
            titulo=f"{len(limitadas)} llamadas rebotaron contra el límite por conexión",
            evidencia={"veces": len(limitadas), "sobre_total": len(servidor),
                       "limite_por_minuto": 60, "techo_por_segundo": 1},
            a_revisar="SimpleRateLimiter: el contador vive en la memoria del proceso, así que con "
                      "más de una instancia el límite efectivo se multiplica y el cliente no "
                      "recibe ninguna indicación de cuánto esperar."))

    por_permiso = Counter((f.get("detail") or "") for f in denegadas
                          if (f.get("detail") or "").startswith(("Sin permiso", "Sin scope")))
    for motivo, veces in por_permiso.most_common(5):
        hallazgos.append(Hallazgo(
            titulo=f"{veces} llamadas denegadas por: {motivo}",
            evidencia={"veces": veces, "herramientas": sorted({f.get("tool") for f in denegadas
                                                               if f.get("detail") == motivo})},
            a_revisar="Si no son los escenarios de control de acceso, el modelo está intentando "
                      "herramientas que esa conexión no puede usar: mirar las descripciones."))
    return hallazgos


def rampa_de_carga(escalones: list[dict]) -> list[Hallazgo]:
    """Dónde se dobla la curva: el escalón en que el p95 empeora sin que crezca el trabajo útil."""
    if len(escalones) < 2:
        return []
    hallazgos = []
    base = escalones[0]
    for anterior, actual in zip(escalones, escalones[1:]):
        p95_antes = anterior.get("p95_ms") or 0
        p95_ahora = actual.get("p95_ms") or 0
        ok_antes = anterior.get("ok_por_segundo") or 0
        ok_ahora = actual.get("ok_por_segundo") or 0
        if p95_antes and p95_ahora > p95_antes * 1.5 and ok_ahora <= ok_antes * 1.1:
            hallazgos.append(Hallazgo(
                titulo=f"Entre {anterior['concurrencia']} y {actual['concurrencia']} en paralelo el p95 "
                       f"sube de {p95_antes} a {p95_ahora} ms sin más trabajo útil",
                evidencia={"concurrencia_anterior": anterior["concurrencia"],
                           "concurrencia": actual["concurrencia"],
                           "ok_por_segundo_anterior": ok_antes, "ok_por_segundo": ok_ahora,
                           "limitadas": actual.get("limitadas")},
                a_revisar="Pool de conexiones (hikaricp_connections_pending), límite por conexión y "
                          "la consulta de usuario que cada llamada hace antes de ejecutar nada."))
            break
    ultimo = escalones[-1]
    if ultimo.get("limitadas"):
        hallazgos.append(Hallazgo(
            titulo=f"Con {ultimo['concurrencia']} en paralelo, {ultimo['limitadas']} de "
                   f"{ultimo['llamadas']} llamadas vuelven limitadas",
            evidencia={"escalon": ultimo},
            a_revisar="El techo lo pone el límite de 60 llamadas por minuto por conexión, no el "
                      "servidor: medir rendimiento por encima de eso exige varias conexiones."))
    if base.get("p95_ms") and ultimo.get("p95_ms"):
        hallazgos.append(Hallazgo(
            titulo=f"De {base['concurrencia']} a {ultimo['concurrencia']} en paralelo el p95 pasa de "
                   f"{base['p95_ms']} a {ultimo['p95_ms']} ms",
            evidencia={"primero": base, "ultimo": ultimo}))
    return hallazgos


def recursos_bajo_carga(muestras: list[dict]) -> list[Hallazgo]:
    utiles = [m for m in muestras if "error" not in m]
    if not utiles:
        return []
    hallazgos = []
    pendientes = [m.get("conexiones_pendientes") or 0 for m in utiles]
    if max(pendientes) > 0:
        hallazgos.append(Hallazgo(
            titulo=f"Hubo hasta {max(pendientes)} peticiones esperando una conexión a la base",
            evidencia={"pendientes_maximo": max(pendientes),
                       "activas_maximo": max((m.get("conexiones_activas") or 0) for m in utiles),
                       "muestras": len(utiles)},
            a_revisar="Tamaño del pool contra la concurrencia, y cuántas consultas hace cada llamada."))
    heap = [m.get("heap_usado_mb") for m in utiles if isinstance(m.get("heap_usado_mb"), (int, float))]
    tope = next((m.get("heap_maximo_mb") for m in reversed(utiles) if m.get("heap_maximo_mb")), None)
    if heap and tope:
        uso = max(heap) / tope
        hallazgos.append(Hallazgo(
            titulo=f"La memoria llegó al {uso:.0%} del tope de la JVM ({max(heap):.0f} de {tope:.0f} MB)",
            evidencia={"heap_maximo_usado_mb": round(max(heap), 1), "heap_tope_mb": tope,
                       "fraccion": round(uso, 3)},
            a_revisar="Si se acerca al tope, revisar el tamaño de las respuestas y la cantidad de "
                      "entidades que carga cada herramienta."))
    return hallazgos


def analizar(corrida: list[dict], servidor: list[dict], recursos: list[dict],
             escalones: list[dict] | None = None) -> dict[str, Any]:
    por_traza = telemetria_por_traza(servidor)
    # Lo que el banco de escenarios esperaba que fuera rechazado o denegado, por traza.
    esperados = {f["trace_id"] for f in corrida
                 if f.get("trace_id") and f.get("estado_esperado") in ("error", "denegado")}
    hallazgos: list[Hallazgo] = []
    hallazgos += brecha_cliente_servidor(corrida, por_traza)
    hallazgos += herramientas_lentas(servidor)
    hallazgos += respuestas_grandes(servidor)
    hallazgos += errores_y_denegaciones(servidor, esperados)
    hallazgos += recursos_bajo_carga(recursos)
    if escalones:
        hallazgos += rampa_de_carga(escalones)

    return {
        "llamadas_cliente": len(corrida),
        "llamadas_servidor": len(servidor),
        "muestras_recursos": len(recursos),
        "trazas_cruzadas": sum(1 for f in corrida if f.get("trace_id") in por_traza),
        "rechazos_esperados": len(esperados),
        "hallazgos": [h.como_dict() for h in hallazgos],
    }


def resumen_markdown(analisis: dict[str, Any]) -> str:
    lineas = [
        "# Análisis de registros",
        "",
        f"- Llamadas medidas por el cliente: {analisis['llamadas_cliente']}",
        f"- Llamadas registradas por el servidor: {analisis['llamadas_servidor']}",
        f"- Llamadas con las dos vistas unidas por traza: {analisis['trazas_cruzadas']}",
        f"- Muestras de recursos: {analisis['muestras_recursos']}",
        f"- Rechazos y denegaciones que los escenarios pedían: {analisis.get('rechazos_esperados', 0)}",
        "",
        "> Lo que sigue son señales con su evidencia, no conclusiones. La interpretación, la "
        "prioridad y la justificación las escribe el equipo.",
        "",
    ]
    if not analisis["hallazgos"]:
        lineas.append("No se detectó ninguna señal por encima de los umbrales configurados.")
    for i, hallazgo in enumerate(analisis["hallazgos"], 1):
        lineas.append(f"## {i}. {hallazgo['titulo']}")
        lineas.append("")
        lineas.append(f"- Evidencia: `{json.dumps(hallazgo['evidencia'], ensure_ascii=False)}`")
        if hallazgo.get("a_revisar"):
            lineas.append(f"- Dónde mirar: {hallazgo['a_revisar']}")
        if hallazgo.get("trazas"):
            lineas.append(f"- Trazas: {', '.join(hallazgo['trazas'])}")
        lineas.append("")
    return "\n".join(lineas) + "\n"
