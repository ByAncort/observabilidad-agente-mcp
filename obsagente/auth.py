"""Conexión del harness al agente: OAuth 2.1 con PKCE y vuelta a un puerto local.

El harness se autentica igual que cualquier cliente de IA, y a propósito: si usara una puerta de
servicio propia estaría midiendo un camino que ningún usuario recorre, y se saltaría justo las
comprobaciones que hace el agente en cada llamada (scope, permiso del rol, plan, organización).

El flujo es el de RFC 8252 para aplicaciones de escritorio: se registra el cliente, se abre el
navegador en la pantalla de consentimiento del ERP, el usuario aprueba, el ERP redirige a
`http://127.0.0.1:<puerto>/callback` y acá se canjea el código por el token. El verificador PKCE
nunca sale de este proceso, así que interceptar el código no alcanza para obtener un token.
"""
from __future__ import annotations

import base64
import hashlib
import http.server
import secrets
import threading
import urllib.parse
import webbrowser
from dataclasses import dataclass

import httpx

from .config import Config, guardar_secretos, leer_secretos

NOMBRE_CLIENTE = "observabilidad-agente-mcp"
PUERTO = 8765
REDIRECT_URI = f"http://127.0.0.1:{PUERTO}/callback"


class ErrorAuth(RuntimeError):
    pass


@dataclass
class Tokens:
    access_token: str
    refresh_token: str | None
    scope: str
    client_id: str

    def guardar(self) -> None:
        datos = leer_secretos()
        datos.update({
            "client_id": self.client_id,
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "scope": self.scope,
        })
        guardar_secretos(datos)

    @staticmethod
    def leer() -> "Tokens | None":
        datos = leer_secretos()
        if not datos.get("access_token"):
            return None
        return Tokens(datos["access_token"], datos.get("refresh_token"), datos.get("scope", ""),
                      datos.get("client_id", ""))


def _pkce() -> tuple[str, str]:
    verificador = base64.urlsafe_b64encode(secrets.token_bytes(48)).decode().rstrip("=")
    reto = base64.urlsafe_b64encode(hashlib.sha256(verificador.encode()).digest()).decode().rstrip("=")
    return verificador, reto


def metadata(cfg: Config) -> dict:
    r = httpx.get(f"{cfg.erp_url}/.well-known/oauth-authorization-server", timeout=15)
    if r.status_code != 200:
        raise ErrorAuth(f"El ERP no publicó la metadata OAuth (HTTP {r.status_code}). "
                        "¿Está MCP_ENABLED=true en el backend?")
    return r.json()


def recurso_declarado(cfg: Config) -> str:
    """
    El identificador del recurso que el ERP espera en `resource` (RFC 8707/9728).

    No tiene por qué coincidir con la URL por la que se lo alcanza: el ERP lo arma con
    `MCP_PUBLIC_URL`, que en desarrollo puede apuntar a otro puerto o a un túnel. Si se mandara la
    URL por la que efectivamente se llega, la autorización se rechazaría por audiencia equivocada.
    Las direcciones a las que se conecta el harness salen siempre del .env; de la metadata sale
    solo este identificador.
    """
    try:
        r = httpx.get(f"{cfg.erp_url}/.well-known/oauth-protected-resource/api/mcp", timeout=15)
        if r.status_code == 200:
            declarado = r.json().get("resource")
            if declarado:
                return declarado.rstrip("/")
    except httpx.HTTPError:
        pass
    return cfg.recurso


def registrar(cfg: Config) -> str:
    r = httpx.post(f"{cfg.erp_url}/api/oauth/register", json={
        "client_name": NOMBRE_CLIENTE,
        "redirect_uris": [REDIRECT_URI],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "scope": "erp.read",
    }, timeout=20)
    if r.status_code not in (200, 201):
        raise ErrorAuth(f"El registro del cliente falló con HTTP {r.status_code}: {r.text[:200]}")
    client_id = r.json().get("client_id")
    if not client_id:
        raise ErrorAuth("El registro no devolvió client_id")
    return client_id


class _Captura(http.server.BaseHTTPRequestHandler):
    """Servidor de un solo uso: recibe la redirección del ERP y se apaga."""

    resultado: dict = {}

    def do_GET(self) -> None:  # noqa: N802 (nombre impuesto por la clase base)
        partes = urllib.parse.urlparse(self.path)
        if partes.path != "/callback":
            self.send_response(404)
            self.end_headers()
            return
        _Captura.resultado = {k: v[0] for k, v in urllib.parse.parse_qs(partes.query).items()}
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        mensaje = ("Listo, ya podés cerrar esta pestaña."
                   if "code" in _Captura.resultado else
                   f"El ERP devolvió un error: {_Captura.resultado.get('error', 'desconocido')}")
        self.wfile.write(f"<html><body style='font-family:sans-serif'><p>{mensaje}</p></body></html>"
                         .encode("utf-8"))

    def log_message(self, *_args) -> None:
        pass  # Sin log del servidor local: ensucia la salida del harness.


def autorizar(cfg: Config, escritura: bool = False) -> Tokens:
    """Flujo completo. Pide intervención del usuario una vez: aprobar en el navegador."""
    metadata(cfg)  # falla temprano y con un mensaje claro si el MCP está apagado
    recurso = recurso_declarado(cfg)
    client_id = leer_secretos().get("client_id") or registrar(cfg)
    verificador, reto = _pkce()
    estado = secrets.token_urlsafe(16)
    scope = "erp.read erp.write" if escritura else "erp.read"

    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": REDIRECT_URI,
        "scope": scope,
        "state": estado,
        "code_challenge": reto,
        "code_challenge_method": "S256",
        "resource": recurso,
    }
    # La pantalla de consentimiento vive en el frontend, no en el backend.
    url = f"{cfg.erp_frontend_url}/oauth/authorize?{urllib.parse.urlencode(params)}"

    servidor = http.server.HTTPServer(("127.0.0.1", PUERTO), _Captura)
    hilo = threading.Thread(target=servidor.handle_request, daemon=True)
    hilo.start()
    # flush: si la salida no va a una terminal, Python la deja en el buffer y la direccion
    # no se veria hasta que el proceso termine, justo cuando ya no sirve.
    print("Abrí esta dirección, iniciá sesión en el ERP y aprobá la conexión:\n", flush=True)
    print(f"  {url}\n", flush=True)
    webbrowser.open(url)
    hilo.join(timeout=300)
    servidor.server_close()

    respuesta = _Captura.resultado
    if not respuesta:
        raise ErrorAuth("No llegó la respuesta del ERP en 5 minutos")
    if respuesta.get("error"):
        raise ErrorAuth(f"El ERP rechazó la autorización: {respuesta['error']} "
                        f"{respuesta.get('error_description', '')}")
    if respuesta.get("state") != estado:
        # Sin esta comprobación, otro sitio podría inyectar su propio código en esta sesión.
        raise ErrorAuth("El state no coincide: se descarta la respuesta")

    tokens = canjear(cfg, client_id, respuesta["code"], verificador, recurso)
    tokens.guardar()
    return tokens


def canjear(cfg: Config, client_id: str, codigo: str, verificador: str, recurso: str) -> Tokens:
    r = httpx.post(f"{cfg.erp_url}/api/oauth/token", data={
        "grant_type": "authorization_code",
        "code": codigo,
        "redirect_uri": REDIRECT_URI,
        "client_id": client_id,
        "code_verifier": verificador,
        "resource": recurso,
    }, timeout=20)
    if r.status_code != 200:
        raise ErrorAuth(f"El canje del código falló con HTTP {r.status_code}: {r.text[:200]}")
    cuerpo = r.json()
    return Tokens(cuerpo["access_token"], cuerpo.get("refresh_token"), cuerpo.get("scope", ""), client_id)


def refrescar(cfg: Config) -> Tokens:
    """El access token dura una hora: una corrida larga lo renueva sin volver al navegador."""
    tokens = Tokens.leer()
    if not tokens or not tokens.refresh_token:
        raise ErrorAuth("No hay refresh token guardado: corré `obsagente auth`")
    r = httpx.post(f"{cfg.erp_url}/api/oauth/token", data={
        "grant_type": "refresh_token",
        "refresh_token": tokens.refresh_token,
        "client_id": tokens.client_id,
        "resource": recurso_declarado(cfg),
    }, timeout=20)
    if r.status_code != 200:
        raise ErrorAuth(f"No se pudo refrescar el token (HTTP {r.status_code}): corré `obsagente auth`")
    cuerpo = r.json()
    nuevos = Tokens(cuerpo["access_token"], cuerpo.get("refresh_token", tokens.refresh_token),
                    cuerpo.get("scope", tokens.scope), tokens.client_id)
    nuevos.guardar()
    return nuevos


def token_vigente(cfg: Config) -> str:
    """El token guardado, renovado si el agente ya no lo acepta."""
    tokens = Tokens.leer()
    if not tokens:
        raise ErrorAuth("No hay token guardado: corré `obsagente auth`")
    r = httpx.post(cfg.mcp_url, json={"jsonrpc": "2.0", "id": "1", "method": "tools/list"},
                   headers={"Authorization": f"Bearer {tokens.access_token}",
                            "Accept": "application/json, text/event-stream"}, timeout=20)
    if r.status_code == 401:
        return refrescar(cfg).access_token
    return tokens.access_token
