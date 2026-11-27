"""Configuración del harness: .env, rutas de datos y secretos.

Los secretos (tokens del agente) no van al .env a mano: los escribe `obsagente auth` en
`.secretos.json`, que está en .gitignore. El .env solo lleva URLs y la cuenta del ERP.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
ARCHIVO_SECRETOS = RAIZ / ".secretos.json"
DATOS = RAIZ / "datos"


def cargar_env(archivo: Path | None = None) -> dict[str, str]:
    """Lee un .env simple (CLAVE=valor, # comentarios). Sin dependencias ni expansión de variables."""
    archivo = archivo or RAIZ / ".env"
    valores: dict[str, str] = {}
    if not archivo.exists():
        return valores
    for linea in archivo.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if not linea or linea.startswith("#") or "=" not in linea:
            continue
        clave, _, valor = linea.partition("=")
        valores[clave.strip()] = valor.strip().strip('"').strip("'")
    return valores


@dataclass
class Config:
    erp_url: str = "http://localhost:9000"
    erp_frontend_url: str = "http://localhost:5173"
    erp_email: str = ""
    erp_password: str = ""
    observability_token: str = ""
    telemetria_archivo: str = ""
    anthropic_api_key: str = ""
    datos: Path = field(default=DATOS)

    @classmethod
    def cargar(cls) -> "Config":
        env = cargar_env()

        def leer(clave: str, defecto: str = "") -> str:
            # La variable de entorno gana: así se corre contra otro ambiente sin editar el .env.
            return os.environ.get(clave) or env.get(clave) or defecto

        return cls(
            erp_url=leer("ERP_URL", "http://localhost:9000").rstrip("/"),
            erp_frontend_url=leer("ERP_FRONTEND_URL", "http://localhost:5173").rstrip("/"),
            erp_email=leer("ERP_EMAIL"),
            erp_password=leer("ERP_PASSWORD"),
            observability_token=leer("OBSERVABILITY_TOKEN"),
            telemetria_archivo=leer("TELEMETRIA_ARCHIVO"),
            anthropic_api_key=leer("ANTHROPIC_API_KEY"),
        )

    @property
    def mcp_url(self) -> str:
        return f"{self.erp_url}/api/mcp"

    @property
    def recurso(self) -> str:
        """Identificador del recurso protegido (RFC 8707): la URL exacta del endpoint MCP."""
        return self.mcp_url

    def dir_datos(self, nombre: str) -> Path:
        destino = self.datos / nombre
        destino.mkdir(parents=True, exist_ok=True)
        return destino


def leer_secretos() -> dict:
    if not ARCHIVO_SECRETOS.exists():
        return {}
    return json.loads(ARCHIVO_SECRETOS.read_text(encoding="utf-8"))


def guardar_secretos(datos: dict) -> None:
    ARCHIVO_SECRETOS.write_text(json.dumps(datos, indent=2), encoding="utf-8")
    try:
        ARCHIVO_SECRETOS.chmod(0o600)
    except OSError:
        # En Windows los permisos POSIX no aplican; el archivo queda en el perfil del usuario.
        pass
