"""Modo con modelo real: ¿elige bien la herramienta?

El banco de escenarios mide la capa de herramientas; este modo mide la decisión del modelo. Se le da
la pregunta de un usuario y el catálogo de herramientas tal como lo publica el servidor MCP, y se
registra cuál eligió, cuántas vueltas necesitó, cuánto tardó y cuántos tokens gastó.

Es opcional a propósito: necesita ANTHROPIC_API_KEY, gasta tokens en cada corrida y sus resultados
no son deterministas. La precisión que se informa como métrica principal sale del banco de
escenarios, que es reproducible; esto se corre aparte y se informa aparte.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

from .cliente_mcp import ClienteMcp
from .config import Config

MODELO = "claude-sonnet-5-5"
ARCHIVO_PREGUNTAS = Path(__file__).resolve().parent / "preguntas.yaml"

SISTEMA = (
    "Sos un asistente conectado al ERP de una empresa chilena. Contestá usando las herramientas "
    "disponibles: no inventes cifras ni supongas datos que no viste. Si ninguna herramienta sirve, "
    "decilo."
)


def cargar_preguntas() -> list[dict]:
    datos = yaml.safe_load(ARCHIVO_PREGUNTAS.read_text(encoding="utf-8")) or {}
    return datos.get("preguntas", [])


def como_herramientas_anthropic(herramientas: list[dict]) -> list[dict]:
    """Del catálogo MCP al formato de la API de mensajes. Mismos nombres y descripciones."""
    return [{
        "name": h["name"],
        "description": h.get("description", ""),
        "input_schema": h.get("inputSchema") or {"type": "object", "properties": {}},
    } for h in herramientas]


def ejecutar(cfg: Config, token: str, vueltas_maximas: int = 4) -> tuple[Path, dict]:
    try:
        import anthropic
    except ImportError as e:
        raise SystemExit("Falta el paquete anthropic: pip install -e .[llm]") from e
    if not cfg.anthropic_api_key:
        raise SystemExit("Falta ANTHROPIC_API_KEY en el .env")

    cliente_llm = anthropic.Anthropic(api_key=cfg.anthropic_api_key)
    preguntas = cargar_preguntas()
    corrida = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    destino = cfg.dir_datos("corridas") / f"agente-{corrida}.jsonl"

    with ClienteMcp(cfg.mcp_url, token) as agente, destino.open("w", encoding="utf-8") as salida:
        catalogo = como_herramientas_anthropic(agente.listar_herramientas())
        aciertos = 0
        for caso in preguntas:
            fila = _una(cliente_llm, agente, catalogo, caso, vueltas_maximas, corrida)
            aciertos += 1 if fila["acierto"] else 0
            salida.write(json.dumps(fila, ensure_ascii=False) + "\n")
            print(f"  {caso['pregunta'][:50]:52} -> {fila['herramientas_usadas'] or 'ninguna'}"
                  f" {'ok' if fila['acierto'] else 'NO'}")

    resumen = {
        "corrida": corrida,
        "modelo": MODELO,
        "preguntas": len(preguntas),
        "aciertos": aciertos,
        "precision_eleccion": round(aciertos / len(preguntas), 4) if preguntas else None,
    }
    destino.with_suffix(".resumen.json").write_text(json.dumps(resumen, indent=2, ensure_ascii=False),
                                                    encoding="utf-8")
    return destino, resumen


def _una(cliente_llm, agente: ClienteMcp, catalogo: list[dict], caso: dict,
         vueltas_maximas: int, corrida: str) -> dict:
    mensajes = [{"role": "user", "content": caso["pregunta"]}]
    usadas: list[str] = []
    tokens_entrada = tokens_salida = 0
    latencia_llm = 0.0
    latencia_agente = 0.0

    for _ in range(vueltas_maximas):
        inicio = time.perf_counter()
        respuesta = cliente_llm.messages.create(model=MODELO, max_tokens=1024, system=SISTEMA,
                                                tools=catalogo, messages=mensajes)
        latencia_llm += (time.perf_counter() - inicio) * 1000
        tokens_entrada += respuesta.usage.input_tokens
        tokens_salida += respuesta.usage.output_tokens
        pedidos = [b for b in respuesta.content if getattr(b, "type", "") == "tool_use"]
        if not pedidos:
            break

        mensajes.append({"role": "assistant", "content": respuesta.content})
        resultados = []
        for pedido in pedidos:
            usadas.append(pedido.name)
            llamada = agente.llamar(pedido.name, dict(pedido.input or {}))
            latencia_agente += llamada.latencia_ms
            resultados.append({
                "type": "tool_result",
                "tool_use_id": pedido.id,
                "is_error": llamada.es_error,
                # Se recorta: el objetivo es medir la elección, no pagar por un catálogo entero.
                "content": (llamada.texto or "")[:4000],
            })
        mensajes.append({"role": "user", "content": resultados})

    return {
        "corrida": corrida,
        "ts": datetime.now(timezone.utc).isoformat(),
        "pregunta": caso["pregunta"],
        "herramienta_esperada": caso["herramienta"],
        "herramientas_usadas": usadas,
        "acierto": caso["herramienta"] in usadas,
        "vueltas": len(usadas),
        "latencia_llm_ms": round(latencia_llm, 2),
        "latencia_agente_ms": round(latencia_agente, 2),
        "tokens_entrada": tokens_entrada,
        "tokens_salida": tokens_salida,
    }
