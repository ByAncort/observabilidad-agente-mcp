"""Corrida de escenarios contra el agente, con todo lo medido escrito a disco.

Cada llamada deja una línea en `datos/corridas/<corrida>.jsonl`. Lo que se guarda es lo necesario
para medir y nada más: estado, acierto, latencia, tamaño de la respuesta, la traza del servidor y el
valor puntual que el escenario compara. El contenido de la respuesta no se guarda: ahí van nombres,
RUT y montos de clientes de la organización, y para medir precisión alcanza con el valor comparado.

Las repeticiones son el corazón de la medición de consistencia: el mismo escenario, varias veces,
sobre los mismos datos. Si dos repeticiones no coinciden, o el agente no es determinista o los datos
cambiaron abajo, y las dos cosas hay que saberlas.
"""
from __future__ import annotations

import json
import random
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from .cliente_erp import ClienteErp, ErrorErp
from .cliente_mcp import ClienteMcp, ErrorTransporte, Respuesta
from .config import Config
from .escenarios import Escenario, cargar, evaluar, extraer
from .recolector import Recolector


@dataclass
class Corrida:
    id: str
    inicio: str
    fin: str = ""
    repeticiones: int = 1
    escenarios: int = 0
    llamadas: int = 0
    erp_url: str = ""
    mezclado: bool = False
    nota: str = ""
    sintetica: bool = False


def nuevo_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _referencias(erp: ClienteErp | None, escenarios: list[Escenario]) -> dict[str, object]:
    """Valor esperado de cada escenario que lo calcula con la API REST. Una vez por corrida."""
    valores: dict[str, object] = {}
    if erp is None:
        return valores
    for escenario in escenarios:
        if not escenario.referencia:
            continue
        try:
            cuerpo = erp.get(escenario.referencia.ruta, escenario.referencia.params)
            valores[escenario.id] = extraer(cuerpo, escenario.referencia.campo_api)
        except ErrorErp as e:
            print(f"  aviso: sin verdad de referencia para {escenario.id}: {e}")
    return valores


def ejecutar(cfg: Config, token: str, repeticiones: int = 3, familias: list[str] | None = None,
             mezclar: bool = False, pausa: float = 0.0, recursos: bool = True,
             nota: str = "") -> tuple[Path, Corrida]:
    todos = cargar()
    escenarios = [e for e in todos if not familias or e.familia in familias]
    if not escenarios:
        raise SystemExit("Ningún escenario coincide con las familias pedidas")

    corrida = Corrida(id=nuevo_id(), inicio=datetime.now(timezone.utc).isoformat(),
                      repeticiones=repeticiones, escenarios=len(escenarios), erp_url=cfg.erp_url,
                      mezclado=mezclar, nota=nota)
    destino = cfg.dir_datos("corridas") / f"{corrida.id}.jsonl"

    # Las métricas del proceso no necesitan sesión: /actuator responde a la propia máquina, o con
    # el token de observabilidad. La sesión hace falta solo para la verdad de referencia, que sale
    # de la API REST. Son dos cosas distintas y atarlas dejaba la corrida sin recursos por no tener
    # una contraseña que ese muestreo nunca usó.
    erp = ClienteErp(cfg.erp_url, cfg.observability_token)
    con_sesion = False
    if cfg.erp_email and cfg.erp_password:
        try:
            erp.entrar(cfg.erp_email, cfg.erp_password)
            con_sesion = True
        except ErrorErp as e:
            print(f"  aviso: sin sesión del ERP, no habrá verdad de referencia: {e}")
    else:
        print("  aviso: sin ERP_EMAIL/ERP_PASSWORD no se calcula la verdad de referencia")

    esperados = _referencias(erp if con_sesion else None, escenarios)
    print(f"Corrida {corrida.id}: {len(escenarios)} escenarios x {repeticiones} repeticiones")

    recolector = None
    if recursos:
        recolector = Recolector(erp, cfg.dir_datos("recursos") / f"{corrida.id}.jsonl")

    with ClienteMcp(cfg.mcp_url, token) as agente, destino.open("w", encoding="utf-8") as salida:
        if recolector:
            recolector.__enter__()
        try:
            for repeticion in range(1, repeticiones + 1):
                orden = list(escenarios)
                if mezclar:
                    # Mezclar evita que un escenario quede siempre después del mismo y herede su
                    # calentamiento de cachés y de pool de conexiones.
                    random.shuffle(orden)
                for escenario in orden:
                    fila = _una(agente, escenario, repeticion, esperados.get(escenario.id), corrida.id)
                    salida.write(json.dumps(fila, ensure_ascii=False) + "\n")
                    salida.flush()
                    corrida.llamadas += 1
                    if pausa:
                        time.sleep(pausa)
                print(f"  repetición {repeticion}/{repeticiones} lista")
        finally:
            if recolector:
                recolector.parar()
                if recolector.ultimo_error:
                    print(f"  aviso: el muestreo de recursos falló: {recolector.ultimo_error}")
                else:
                    print(f"  {recolector.muestras} muestras de recursos")
            erp.cerrar()

    corrida.fin = datetime.now(timezone.utc).isoformat()
    (destino.with_suffix(".meta.json")).write_text(json.dumps(asdict(corrida), indent=2, ensure_ascii=False),
                                                   encoding="utf-8")
    return destino, corrida


def _una(agente: ClienteMcp, escenario: Escenario, repeticion: int, esperado, corrida_id: str) -> dict:
    ts = datetime.now(timezone.utc).isoformat()
    try:
        respuesta = agente.llamar(escenario.herramienta, escenario.argumentos)
    except ErrorTransporte as e:
        # El agente no contestó: es una falla distinta de "contestó que no". Se registra como tal.
        return {
            "corrida_id": corrida_id, "ts": ts, "escenario": escenario.id, "familia": escenario.familia,
            "herramienta": escenario.herramienta, "repeticion": repeticion,
            "estado_esperado": escenario.estado, "estado_observado": "sin_respuesta",
            "acierto": False, "motivo": str(e)[:200], "latencia_ms": None, "http_estado": None,
            "trace_id": None, "resultado_chars": 0, "observado": None, "esperado": esperado,
            "volatil": escenario.volatil,
        }

    veredicto = evaluar(escenario, respuesta, esperado)
    return {
        "corrida_id": corrida_id,
        "ts": ts,
        "escenario": escenario.id,
        "familia": escenario.familia,
        "herramienta": escenario.herramienta,
        "repeticion": repeticion,
        "estado_esperado": escenario.estado,
        "estado_observado": _estado(respuesta),
        "acierto": veredicto.acierto,
        "motivo": veredicto.motivo,
        "latencia_ms": round(respuesta.latencia_ms, 2),
        "http_estado": respuesta.http_estado,
        "trace_id": respuesta.trace_id,
        "resultado_chars": respuesta.resultado_chars,
        "observado": veredicto.observado,
        "esperado": veredicto.esperado if veredicto.esperado is not None else esperado,
        "volatil": escenario.volatil,
    }


def _estado(respuesta: Respuesta) -> str:
    if not respuesta.es_error:
        return "ok"
    return "denegado" if respuesta.denegada else "error"


def leer_corrida(archivo: Path) -> list[dict]:
    return [json.loads(l) for l in archivo.read_text(encoding="utf-8").splitlines() if l.strip()]


def ultima_corrida(cfg: Config) -> Path | None:
    corridas = sorted(cfg.dir_datos("corridas").glob("*.jsonl"))
    return corridas[-1] if corridas else None
