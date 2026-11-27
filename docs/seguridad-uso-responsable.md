# Seguridad y uso responsable

Dos partes: lo que ya hace el agente para protegerse, y las reglas que se impuso el harness que lo
mide. Todo lo que está acá es verificable en el código o en una prueba; lo que son huecos conocidos
está en su propia sección, sin disimularlos.

## 1. Lo que hace el agente (servidor MCP del ERP)

### Identidad y autorización

| Control | Dónde | Por qué importa |
|---|---|---|
| OAuth 2.1 con PKCE obligatorio (solo `S256`) | `McpAuthorizationService` | Interceptar el código de autorización no alcanza para obtener un token: hace falta el verificador, que nunca sale del cliente. `plain` se rechaza. |
| Tokens opacos con prefijo, guardados como hash SHA-256 | `McpTokenService` | Una filtración de la base no entrega tokens usables. No valen contra el resto de la API. |
| Acceso de 1 hora, refresco de 30 días | `McpSettings` | Acota la ventana de un token robado sin obligar al usuario a reconectar cada hora. |
| Consentimiento en la propia aplicación, con sesión del usuario | `OAuthAuthorizeController` + SPA | El usuario ve qué aplicación pide acceso, a qué organización y con qué alcance, y tiene que aceptar los términos. |
| URL de retorno validada (https, loopback o esquema propio) | `RedirectUris` | Evita que la autorización se redirija a un sitio ajeno. El puerto variable en loopback es la excepción que exige la RFC 8252. |
| Dos scopes: `erp.read` y `erp.write` | `McpSettings` | Un cliente que solo consulta no puede crear nada, aunque la herramienta exista. |

### En cada llamada, no al conectar

`McpToolExecutor` es el único camino a las herramientas, y aplica en este orden: límite por
conexión, scope, **permiso del rol recargado desde la base**, módulo incluido en el plan y
suscripción operativa. Que el permiso se recargue en cada llamada es lo que hace que quitarle un
permiso a alguien rija de inmediato, y no cuando venza su token.

Lo que el agente **no** puede hacer, por diseño: emitir, pagar, anular ni enviar nada. Las
herramientas de escritura crean borradores y fichas maestras; el resto es solo lectura, y las
lecturas corren en transacción de solo lectura.

### Aislamiento entre organizaciones

Cada llamada se ejecuta dentro de `TenantScope` con la organización del token, y los repositorios
filtran por ella. Un token de una organización no puede leer datos de otra ni al cambiar un id a
mano: el filtro se aplica abajo, en las consultas.

### Datos personales en los registros

La bitácora (`mcp_call_log`) y la telemetría guardan **qué** se consultó, no **qué devolvió**:
herramienta, estado, motivo resumido, referencia del registro (`QUOTATION:123`), duración y tamaño
de la respuesta. Los argumentos no se guardan, porque ahí viajan nombres, RUT y montos de clientes y
proveedores. Retención de 90 días (`McpMaintenanceJob`).

Las métricas de `/actuator/prometheus` están etiquetadas solo por herramienta y estado. Etiquetar
por organización o por usuario habría convertido el endpoint de métricas en una lista de clientes,
y además habría multiplicado las series.

### El endpoint de métricas no es público

`/actuator/**` exige el token de observabilidad; sin token configurado solo responde desde la propia
máquina, y en ese caso se ignora la dirección que llegue por `X-Forwarded-For`, porque detrás de
nginx esa cabecera es la que define la dirección de origen y cualquiera podría declararse local.
Probado en `ActuatorTokenFilterTest`.

## 2. Reglas del harness que mide

- **Solo lectura por defecto.** `obsagente auth` pide `erp.read`. Para `erp.write` hay que pasar
  `--escritura` a mano, y el propio comando avisa de que los escenarios de control de acceso van a
  fallar a propósito.
- **Nada de escrituras en el ERP real.** Los escenarios de escritura existen para comprobar que
  estén denegadas. Si alguna pasara, es una falla que se reporta, no un dato que se guarda.
- **Secretos fuera del repositorio.** El token queda en `.secretos.json` y las credenciales en
  `.env`; los dos están en `.gitignore`. El token nunca se imprime ni se escribe en una medición.
- **Mediciones sin datos de personas.** De cada llamada se guarda estado, tiempos, tamaño, traza y
  el valor puntual que el escenario compara. El contenido no se guarda, y hay tests que fallan si
  alguien agrega un campo con la respuesta completa o si aparece algo con forma de RUT o de correo
  (`tests/test_privacidad.py`).
- **Los datos de demostración son sintéticos y están marcados.** `obsagente demo` genera números
  inventados con semilla fija para poder mostrar el tablero; cada fila lleva `sintetico: true`, el
  tablero lo avisa y ninguna de esas cifras puede usarse como evidencia.
- **La carga se corre sobre un ambiente propio.** La rampa de concurrencia golpea el servidor a
  propósito: va en desarrollo o en un ambiente de prueba, nunca contra la base de clientes reales en
  producción.
- **El modo con modelo es opcional y se informa aparte.** Manda la pregunta y el catálogo de
  herramientas a un servicio externo (la API de Anthropic); los resultados de las herramientas que
  se le devuelven al modelo se recortan. Está apagado si no hay clave.

## 3. Huecos conocidos

Esto es lo que se encontró y **no** está resuelto. Dejarlo escrito es parte del trabajo:

- **El límite por conexión vive en la memoria del proceso** (`SimpleRateLimiter`): con dos
  instancias detrás de un balanceador, el límite efectivo se duplica. Además el cliente no recibe
  ninguna indicación de cuánto esperar.
- **Una consulta de usuario por llamada**: el ejecutor carga el usuario desde la base antes de
  ejecutar cualquier cosa, también cuando la llamada va a terminar denegada.
- **Un INSERT de bitácora por llamada**, en transacción aparte, incluso para las denegadas. Es el
  precio de no perder el registro si la operación se revierte, y conviene tenerlo medido.
- **La telemetría se escribe a un archivo local**: si el proceso corre en más de una máquina, hay
  que juntar los archivos o mandarlos a un recolector.
- **No hay alertas.** Las métricas están publicadas, pero nadie avisa si la tasa de error sube: eso
  requiere Prometheus con reglas, o el panel que las lea.
- **El tablero no tiene autenticación propia.** Corre local y lee archivos del disco; publicarlo
  tal cual expondría las mediciones a cualquiera que llegue a la URL.

## 4. Marco normativo (Chile)

El ERP trata datos personales de clientes y proveedores de cada organización, así que la ley 19.628
—y la 21.719, que la reemplaza con un régimen más exigente y la Agencia de Protección de Datos—
aplican a lo que se registre acá. Dos consecuencias prácticas para la observabilidad, que es de lo
que trata este repositorio:

- **Minimización.** Se registra lo necesario para operar y medir, y nada más. Por eso no hay
  argumentos ni resultados en la bitácora: no se puede justificar guardar el detalle de un cliente
  para medir una latencia.
- **Plazo de conservación.** La bitácora se borra a los 90 días de forma automática, y las
  mediciones del harness viven en una carpeta que no se versiona.

Los textos legales del ERP (términos y política de privacidad, versión 1.1) ya describen la función
de aplicaciones de IA conectadas. Cualquier cambio en lo que se registra o en quién lo lee obliga a
revisar esos textos y subir su versión.
