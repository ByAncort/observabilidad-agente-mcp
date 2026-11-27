"""Banco de escenarios: qué se le pide al agente y qué se considera una respuesta correcta.

La parte difícil de medir precisión en un agente sobre datos reales es que el valor correcto cambia
todos los días. Por eso un escenario no trae el número esperado escrito a mano, sino **cómo
obtenerlo**: o es una propiedad que tiene que cumplirse siempre (una página de 5 no puede traer 6
elementos), o es un valor que se calcula con la API REST del ERP, que es la fuente autorizada. Si el
agente y la aplicación web no dicen lo mismo sobre las mismas facturas, ese desacuerdo es el
hallazgo, y no hay que mantener ningún número a mano.

Las familias separan cosas que se miden distinto:

- `normales`: el camino feliz, con variedad de filtros y rangos.
- `bordes`: resultado vacío, páginas al límite, acentos, rangos de un día.
- `invalidos`: lo que el agente **debe** rechazar. Un error acá es un acierto.
- `acceso`: lo que el agente **debe** denegar por scope, permiso o plan. Una denegación acá es un
  acierto, y distinguirlo de una falla es lo que evita leer la tasa de error al revés.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

CARPETA = Path(__file__).resolve().parent / "escenarios"
FAMILIAS = ("normales", "bordes", "invalidos", "acceso")


@dataclass
class Referencia:
    """Cómo calcular el valor esperado con la API REST del ERP."""

    ruta: str
    campo_api: str
    campo_mcp: str
    params: dict[str, Any] = field(default_factory=dict)


@dataclass
class Escenario:
    id: str
    familia: str
    herramienta: str
    argumentos: dict[str, Any] = field(default_factory=dict)
    estado: str = "ok"
    claves: list[str] = field(default_factory=list)
    reglas: list[dict[str, Any]] = field(default_factory=list)
    referencia: Referencia | None = None
    observar: str | None = None
    volatil: bool = False
    nota: str = ""

    @staticmethod
    def de_dict(datos: dict) -> "Escenario":
        espera = datos.get("espera", {}) or {}
        referencia = espera.get("referencia")
        if datos.get("familia") not in FAMILIAS:
            raise ValueError(f"{datos.get('id')}: familia desconocida {datos.get('familia')!r}")
        return Escenario(
            id=datos["id"],
            familia=datos["familia"],
            herramienta=datos["herramienta"],
            argumentos=datos.get("argumentos", {}) or {},
            estado=espera.get("estado", "ok"),
            claves=espera.get("claves", []) or [],
            reglas=espera.get("reglas", []) or [],
            referencia=Referencia(**referencia) if referencia else None,
            observar=espera.get("observar"),
            volatil=bool(datos.get("volatil", False)),
            nota=datos.get("nota", ""),
        )


def cargar(carpeta: Path | None = None) -> list[Escenario]:
    carpeta = carpeta or CARPETA
    escenarios: list[Escenario] = []
    for archivo in sorted(carpeta.glob("*.yaml")):
        datos = yaml.safe_load(archivo.read_text(encoding="utf-8")) or {}
        for crudo in datos.get("escenarios", []):
            escenarios.append(Escenario.de_dict(crudo))
    ids = [e.id for e in escenarios]
    repetidos = {i for i in ids if ids.count(i) > 1}
    if repetidos:
        raise ValueError(f"Hay escenarios con el mismo id: {sorted(repetidos)}")
    return escenarios


# ------------------------------------------------------------------ evaluación


def extraer(estructura: Any, ruta: str) -> Any:
    """Camino con puntos: `items.0.total`. Devuelve None si no existe."""
    actual = estructura
    for parte in ruta.split("."):
        if isinstance(actual, dict):
            actual = actual.get(parte)
        elif isinstance(actual, list) and parte.isdigit() and int(parte) < len(actual):
            actual = actual[int(parte)]
        else:
            return None
    return actual


def huella(estructura: Any) -> str:
    """Huella del resultado, para comparar repeticiones sin guardar los datos de nadie."""
    texto = json.dumps(estructura, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()[:16]


@dataclass
class Veredicto:
    acierto: bool
    motivo: str
    observado: Any = None
    esperado: Any = None


def _estado_observado(respuesta) -> str:
    if not respuesta.es_error:
        return "ok"
    return "denegado" if respuesta.denegada else "error"


def evaluar(escenario: Escenario, respuesta, valor_referencia: Any = None) -> Veredicto:
    """Compara una respuesta con lo que el escenario espera. No conoce HTTP ni el agente."""
    observado_estado = _estado_observado(respuesta)
    if observado_estado != escenario.estado:
        return Veredicto(False, f"se esperaba {escenario.estado} y la respuesta fue {observado_estado}: "
                                f"{respuesta.texto[:120]}", observado_estado, escenario.estado)

    if escenario.estado != "ok":
        # Un rechazo o una denegación esperada: alcanza con que el estado coincida. El mensaje se
        # guarda igual para poder revisar si es el motivo correcto.
        return Veredicto(True, respuesta.texto[:120], observado_estado, escenario.estado)

    datos = respuesta.estructurado or {}
    faltantes = [c for c in escenario.claves if extraer(datos, c) is None]
    if faltantes:
        return Veredicto(False, f"faltan claves en la respuesta: {', '.join(faltantes)}")

    for regla in escenario.reglas:
        ok, motivo = _aplicar(datos, regla)
        if not ok:
            return Veredicto(False, motivo)

    if escenario.referencia and valor_referencia is not None:
        del_agente = extraer(datos, escenario.referencia.campo_mcp)
        if not _mismo_numero(del_agente, valor_referencia):
            return Veredicto(False, f"el agente dice {del_agente} y la API del ERP {valor_referencia} "
                                    f"en {escenario.referencia.campo_mcp}", del_agente, valor_referencia)

    observado = extraer(datos, escenario.observar) if escenario.observar else huella(datos)
    return Veredicto(True, "", observado, valor_referencia)


def _aplicar(datos: dict, regla: dict) -> tuple[bool, str]:
    ruta = regla["ruta"]
    valor = extraer(datos, ruta)
    if "igual" in regla and valor != regla["igual"]:
        return False, f"{ruta} es {valor} y se esperaba {regla['igual']}"
    if "longitud_maxima" in regla:
        largo = len(valor) if isinstance(valor, (list, dict, str)) else None
        if largo is None or largo > regla["longitud_maxima"]:
            return False, f"{ruta} tiene {largo} elementos, más de {regla['longitud_maxima']}"
    if "longitud_minima" in regla:
        largo = len(valor) if isinstance(valor, (list, dict, str)) else None
        if largo is None or largo < regla["longitud_minima"]:
            return False, f"{ruta} tiene {largo} elementos, menos de {regla['longitud_minima']}"
    if "minimo" in regla and not (isinstance(valor, (int, float)) and valor >= regla["minimo"]):
        return False, f"{ruta} es {valor} y se esperaba al menos {regla['minimo']}"
    if "tipo" in regla:
        tipos = {"lista": list, "objeto": dict, "numero": (int, float), "texto": str}
        if not isinstance(valor, tipos[regla["tipo"]]):
            return False, f"{ruta} no es {regla['tipo']} (es {type(valor).__name__})"
    return True, ""


def _mismo_numero(a: Any, b: Any) -> bool:
    try:
        return abs(float(a) - float(b)) < 0.5
    except (TypeError, ValueError):
        return a == b
