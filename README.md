# Observabilidad del agente de IA del ERP

Mide el **servidor MCP del ERP** (`erp_modular`), que es el agente de IA de la organización: 31
herramientas sobre ventas, compras, inventario y contabilidad que un cliente de IA (Claude, por
ejemplo) usa con el token, los permisos y la organización del usuario que lo conectó.

El harness lo mide **desde afuera, como un cliente real** —se autentica por OAuth 2.1 con PKCE y
llama a las mismas herramientas— y cruza esa medición con lo que el propio servidor registra de sí
mismo. De ahí salen cinco cosas: precisión, consistencia, frecuencia de errores, latencia y uso de
recursos, más el análisis de los registros y un tablero para verlo.

> **Lo que esta herramienta no hace:** no escribe las conclusiones. El análisis entrega señales con
> su evidencia y el lugar del código al que apuntan; interpretar, priorizar y justificar es trabajo
> de quien firma el informe.

## Qué mide, y cómo está definido

| Métrica | Definición |
|---|---|
| **Precisión** | Llamadas que terminaron como el escenario esperaba, sobre el total. Un rechazo esperado y una denegación esperada también son respuestas correctas. Cuando se puede, el valor esperado se calcula con la API REST del ERP, que es la fuente autorizada: si el agente y la aplicación web no dicen lo mismo, eso es el hallazgo. |
| **Consistencia** | Fracción de repeticiones del mismo escenario que devolvieron el mismo valor, más el coeficiente de variación de su latencia. Los escenarios volátiles (indicadores del día) quedan fuera. |
| **Frecuencia de errores** | Fallas reales, separadas de las denegaciones esperadas. Un agente que deniega bien no puede medirse peor que uno que deja pasar todo. |
| **Latencia** | p50, p95 y p99, medidos en el cliente y en el servidor, y la diferencia entre ambos. |
| **Uso de recursos** | Memoria de la JVM, procesador, hilos y conexiones a la base durante la corrida, más el tamaño de cada respuesta, que es el costo en contexto que la herramienta le pasa al modelo. |

Las cuatro familias de escenarios (`obsagente/escenarios/*.yaml`) se miden distinto a propósito:
`normales` (camino feliz), `bordes` (vacío, acentos, páginas al límite), `invalidos` (lo que el
agente **debe** rechazar) y `acceso` (lo que **debe** denegar por scope, permiso o plan).

## Puesta en marcha

### 1. El backend, con el agente y las métricas encendidas

En `erp_modular/back-erp`, con la rama `feat/observabilidad-agente-mcp`:

```powershell
$env:MCP_ENABLED = "true"
$env:OBSERVABILITY_TOKEN = "un-token-largo-y-propio"   # opcional en la propia máquina
./mvnw spring-boot:run
```

Comprobar que responde:

```powershell
curl -H "Authorization: Bearer $env:OBSERVABILITY_TOKEN" http://localhost:9000/actuator/prometheus | Select-String mcp_tool
```

### 2. El harness

```powershell
cd ..\observabilidad-agente-mcp
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
copy .env.example .env    # completar ERP_EMAIL, ERP_PASSWORD y OBSERVABILITY_TOKEN
```

La cuenta del `.env` se usa para calcular la verdad de referencia y para descargar la bitácora;
para lo segundo necesita el permiso `INTEGRATIONS:MANAGE`.

### 3. Conectarlo al agente (una vez)

```powershell
.\.venv\Scripts\python.exe -m obsagente auth
```

Abre el navegador en la pantalla de consentimiento del ERP. Al aprobar, el token queda en
`.secretos.json` (fuera del repositorio). Por defecto pide **solo lectura**: así los escenarios de
la familia `acceso` comprueban de verdad que las escrituras estén denegadas.

## Uso

```powershell
# Qué publica el agente y qué escenarios hay
.\.venv\Scripts\python.exe -m obsagente herramientas
.\.venv\Scripts\python.exe -m obsagente escenarios --verificar

# Medir: 5 repeticiones de todos los escenarios, en orden mezclado
.\.venv\Scripts\python.exe -m obsagente correr --repeticiones 5 --mezclar

# Traer lo que registró el servidor de esa corrida (para cruzar por traza)
.\.venv\Scripts\python.exe -m obsagente bitacora

# Números y señales
.\.venv\Scripts\python.exe -m obsagente metricas
.\.venv\Scripts\python.exe -m obsagente analizar

# Rampa de concurrencia
.\.venv\Scripts\python.exe -m obsagente carga --concurrencia 1,2,4,8,16 --segundos 20

# Tablero
.\.venv\Scripts\python.exe -m obsagente tablero
```

### Ver el tablero sin tener el ERP

```powershell
.\.venv\Scripts\python.exe -m obsagente demo
.\.venv\Scripts\python.exe -m obsagente tablero     # elegir la corrida "DEMO (datos sintéticos)"
```

`demo` genera números inventados con semilla fija, marcados `sintetico: true` en cada fila. El
tablero lo avisa en rojo arriba y **ninguna de esas cifras sirve como evidencia**.

### Modo con modelo real (opcional)

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[llm]"
.\.venv\Scripts\python.exe -m obsagente agente
```

Mide algo distinto: si el modelo **elige** la herramienta correcta a partir de su nombre y su
descripción (`obsagente/preguntas.yaml`). Necesita `ANTHROPIC_API_KEY`, gasta tokens y no es
determinista, por eso se informa aparte de la precisión principal.

## Qué queda en disco

```
datos/
├─ corridas/<corrida>.jsonl        una línea por llamada, medida por el cliente
├─ corridas/<corrida>.meta.json    ventana de tiempo y parámetros de la corrida
├─ bitacora/<corrida>.jsonl        lo que registró el servidor, por traza
├─ recursos/<corrida>.jsonl        muestras de memoria, CPU y conexiones
├─ carga/<corrida>.jsonl           detalle de la rampa + .resumen.json
├─ metricas/<corrida>.json|.md     métricas calculadas y resumen para el informe
└─ demo/                           datos SINTÉTICOS (lo único versionado)
```

Las corridas reales no se versionan (`.gitignore`): llevan referencias a registros de la
organización. Lo que sí se guarda de cada llamada es estado, tiempos, tamaños, la traza y el valor
puntual que el escenario compara; **nunca el contenido de la respuesta**. Hay tests que lo
comprueban (`tests/test_privacidad.py`).

## Pruebas

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Cubren la evaluación de escenarios, el cálculo de las métricas sobre una corrida de resultado
conocido, el cruce de registros, la lectura del formato Prometheus, el cliente MCP contra un
servidor falso y el límite de privacidad.

## Cómo se correlaciona una llamada

El servidor genera un `traceId` corto por llamada y lo pone en tres lugares: la bitácora de la
organización, la línea JSON de telemetría y el `_meta` de la respuesta MCP (y, si algo falla por
dentro, el mensaje que ve el usuario). El harness se queda con ese identificador, así que una
llamada se puede seguir entre lo que midió el cliente, lo que tardó el servidor y lo que estaba
pasando con la memoria en ese momento.

## Seguridad y uso responsable

En [docs/seguridad-uso-responsable.md](docs/seguridad-uso-responsable.md): los controles que ya
tiene el agente (OAuth 2.1 con PKCE, tokens opacos guardados como hash, scopes, permiso de rol
revalidado en cada llamada, aislamiento por organización, límite por conexión, bitácora sin
argumentos) y las reglas del harness (solo lectura por defecto, secretos fuera del repositorio,
mediciones sin datos personales).

## Si algo no sale

**"No hay token guardado" o la autorización se rechaza.** El ERP declara su recurso con
`MCP_PUBLIC_URL`, que puede apuntar a otro puerto o a un túnel y no a la dirección por la que se lo
alcanza (en desarrollo acá: declara `localhost:9001` y escucha en `9000`). El harness ya lo
contempla: el `resource` lo toma de la metadata del recurso protegido y las direcciones a las que se
conecta salen del `.env`. Lo que no puede adivinar es `ERP_URL`: tiene que ser donde el backend
responde de verdad.

**Muchas llamadas vuelven "Demasiadas llamadas seguidas".** El agente limita cada conexión a 60 por
minuto. Una corrida de 36 escenarios × 5 repeticiones son 180 llamadas: hay que pasar
`--pausa 1.1`, o la medición de latencia queda contaminada por el límite. Medir por encima de ese
techo es trabajo de `obsagente carga`, que lo reporta aparte.

**La corrida no calcula precisión contra el ERP.** Faltan `ERP_EMAIL` y `ERP_PASSWORD` en el `.env`:
sin ellos no hay verdad de referencia (se mide igual todo lo demás) ni se puede descargar la
bitácora con `obsagente bitacora`. El muestreo de recursos sí funciona sin credenciales, porque
`/actuator` responde a la propia máquina.

**La consola corta un informe a la mitad.** La salida se fuerza a UTF-8, y las métricas se guardan
en `datos/metricas/` antes de imprimirse: el archivo está aunque la terminal falle.

## Informe

El esqueleto está en [informe/informe-tecnico.md](informe/informe-tecnico.md), con las secciones de
la pauta y los lugares donde van las cifras y las capturas. Las conclusiones, las justificaciones
técnicas y las reflexiones individuales las escribe el equipo.
