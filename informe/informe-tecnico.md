# Observabilidad y trazabilidad de un agente de IA en producción

**Asignatura:** ISY1010 Ingeniería de Soluciones con IA · **Evaluación Parcial N°3**
**Integrantes:** _(nombre y apellido de cada uno)_
**Fecha:** _(fecha de entrega)_
**Repositorio:** _(URL de GitHub/GitLab)_

> **Cómo usar este esqueleto.** Las secciones y el orden siguen la pauta. Donde dice
> `[cifra: ...]` va un número tomado de `datos/metricas/<corrida>.md`; donde dice `[captura: ...]`
> va una imagen del tablero. **Los bloques marcados "escribe el equipo" no se completan con una
> herramienta**: la pauta prohíbe usar IA para conclusiones, justificaciones técnicas y reflexiones,
> y son justo las partes que se evalúan en la defensa. Borrar estas instrucciones antes de entregar.
> El límite son 5 páginas: si sobra material, va al repositorio y acá queda la síntesis.

---

## 1. El sistema observado

El agente es el **servidor MCP del ERP**: expone 31 herramientas sobre ventas, compras, inventario y
contabilidad para que un cliente de IA (Claude, ChatGPT) opere el ERP con el token, los permisos y
la organización del usuario que lo conectó. Toda llamada pasa por un único punto, `McpToolExecutor`,
que aplica límite por conexión, scope, permiso del rol, módulo del plan y suscripción, y recién
entonces ejecuta la herramienta dentro de la organización correspondiente.

_Escribe el equipo:_ por qué este componente es el que vale la pena observar y qué decisión se
quiere poder tomar con los datos. (3 o 4 líneas.)

`[captura: diagrama de la arquitectura — cliente de IA → /api/mcp → ejecutor → servicios del ERP,
con las tres salidas de observabilidad]`

## 2. Métricas de observabilidad implementadas (IE1, IE2)

Se instrumentó el ERP y se construyó un harness que lo mide desde afuera, como un cliente real.

| Métrica | Definición operativa | Dónde se mide |
|---|---|---|
| Precisión | Llamadas que terminan como el escenario espera, sobre el total | Harness, contra la API REST del ERP como fuente autorizada |
| Consistencia | Repeticiones del mismo escenario que devuelven el mismo valor | Harness, N repeticiones |
| Frecuencia de errores | Fallas reales, separadas de las denegaciones esperadas | Harness + bitácora del servidor |
| Latencia | p50/p95/p99 en el cliente y en el servidor | Harness + `mcp_tool_duration_seconds` |
| Uso de recursos | Memoria, procesador, hilos y conexiones a la base | `/actuator/prometheus` muestreado durante la corrida |
| Costo de contexto | Caracteres de cada respuesta | `mcp_tool_result_chars` |

Variabilidad de datos: el banco tiene `[cifra: cantidad]` escenarios en cuatro familias —normales,
bordes, inválidos y control de acceso— con filtros, rangos, acentos, páginas al límite, resultados
vacíos y argumentos que el agente debe rechazar.

**Resultados de la corrida `[cifra: id de corrida]`** (`[cifra: llamadas]` llamadas,
`[cifra: escenarios]` escenarios × `[cifra: repeticiones]` repeticiones):

- Precisión global: `[cifra]` — por familia: normales `[cifra]`, bordes `[cifra]`, inválidos
  `[cifra]`, acceso `[cifra]`
- Consistencia: `[cifra]` · escenarios inestables: `[cifra]`
- Tasa de error: `[cifra]` · denegaciones inesperadas: `[cifra]`
- Latencia: p50 `[cifra]` ms · p95 `[cifra]` ms · p99 `[cifra]` ms
- Recursos: heap máximo `[cifra]` MB de `[cifra]` MB · CPU máximo `[cifra]`

`[captura: pestaña Resumen del tablero]`

_Escribe el equipo:_ por qué una denegación esperada se cuenta como acierto y qué pasaría con la
tasa de error si no se separara. (Es la pregunta más probable de la defensa.)

## 3. Análisis de registros y trazabilidad (IE3)

El servidor genera un `traceId` por llamada y lo escribe en tres lugares —bitácora, telemetría JSON
y el `_meta` de la respuesta—, así que una llamada se sigue de punta a punta: lo que esperó el
cliente, lo que tardó el servidor y qué pasaba con la memoria en ese momento. En la corrida se
cruzaron `[cifra]` de `[cifra]` llamadas.

Señales detectadas (`obsagente analizar`):

| # | Señal | Evidencia | Dónde apunta |
|---|---|---|---|
| 1 | `[titulo]` | `[cifras]` | `[componente]` |
| 2 | | | |
| 3 | | | |

`[captura: pestaña Recursos y errores, con las señales desplegadas]`

_Escribe el equipo:_ de estas señales, cuáles son causa y cuáles son síntoma; cuál se investigó más
a fondo y qué se encontró al mirar el código. Mencionar al menos un caso rastreado por `traceId`,
desde la medición del cliente hasta la línea del servidor.

## 4. Dashboard (IE4)

Tablero en Streamlit, cuatro pestañas: Resumen (precisión, consistencia, errores, p95, llamadas/s),
Latencia (distribución por herramienta, serie temporal, cliente contra servidor, rampa de
concurrencia), Calidad (matriz escenario × repetición y detalle de cada falla) y Recursos y errores
(memoria, procesador, conexiones y las señales con su evidencia).

`[captura: pestaña Latencia]` `[captura: pestaña Calidad y consistencia]`

_Escribe el equipo:_ qué decisión concreta se toma mirando cada pestaña. Un tablero que no cambia
ninguna decisión es decoración.

## 5. Escalabilidad y sostenibilidad (IE7)

Rampa de concurrencia `[cifra: escalones]` × `[cifra: segundos]` s:

| En paralelo | Llamadas | OK/s | p95 ms | Limitadas |
|---|---|---|---|---|
| 1 | | | | |
| 2 | | | | |
| 4 | | | | |
| 8 | | | | |
| 16 | | | | |

_Escribe el equipo:_ dónde está el límite y cuál es (regla del agente, pool de conexiones, memoria o
procesador); qué pasaría al agregar una segunda instancia; qué se cambiaría primero y por qué, con
el costo y el riesgo de cada cambio. Las propuestas se ordenan por impacto medido, no por lo
interesante que suenen.

## 6. Seguridad y uso responsable (IE8)

Controles ya presentes: OAuth 2.1 con PKCE obligatorio, tokens opacos guardados como hash, dos
scopes, permiso de rol revalidado en cada llamada, aislamiento por organización, sin operaciones
irreversibles, bitácora sin argumentos con retención de 90 días, métricas sin etiquetas por cliente
y endpoint de métricas con token. Detalle y huecos conocidos en
`docs/seguridad-uso-responsable.md`.

_Escribe el equipo:_ qué dato personal podría haberse filtrado por la observabilidad y qué decisión
lo evita; cómo se relaciona con la ley 19.628 y la 21.719; y cuál de los huecos conocidos es el más
urgente.

## 7. Conclusiones

_Escribe el equipo, sin apoyo de IA._ Qué quedó demostrado con datos, qué quedó sin resolver y qué
se haría distinto. No repetir las cifras: interpretarlas.

### Reflexión individual — _(integrante 1)_

_Sin apoyo de IA:_ qué aprendiste y qué parte hiciste.

### Reflexión individual — _(integrante 2)_

_Sin apoyo de IA:_ qué aprendiste y qué parte hiciste.

## 8. Declaración de uso de IA

| Herramienta | Para qué se usó | Qué revisó el equipo |
|---|---|---|
| Claude (Anthropic) | `[completar: p. ej. instrumentación del backend y código del harness]` | `[completar: qué se leyó, probó y corrigió]` |
| | | |

Las conclusiones, las justificaciones técnicas y las reflexiones individuales se redactaron sin
asistencia de IA. Guía institucional: <https://bibliotecas.duoc.cl/ia>.

## 9. Referencias (APA)

- Anthropic. (2025). *Model Context Protocol specification*. https://modelcontextprotocol.io/
- Beyer, B., Jones, C., Petoff, J., & Murphy, N. R. (2016). *Site reliability engineering: How
  Google runs production systems*. O'Reilly Media.
- Biblioteca del Congreso Nacional de Chile. (1999). *Ley 19.628 sobre protección de la vida
  privada*. https://www.bcn.cl/leychile/navegar?idNorma=141599
- Biblioteca del Congreso Nacional de Chile. (2024). *Ley 21.719 que regula la protección y el
  tratamiento de los datos personales y crea la Agencia de Protección de Datos Personales*.
  https://www.bcn.cl/leychile/navegar?idNorma=1208375
- Hardt, D. (Ed.). (2012). *The OAuth 2.0 authorization framework* (RFC 6749). IETF.
  https://doi.org/10.17487/RFC6749
- Majors, C., Fong-Jones, L., & Miranda, G. (2022). *Observability engineering: Achieving production
  excellence*. O'Reilly Media.
- Sculley, D., Holt, G., Golovin, D., Davydov, E., Phillips, T., Ebner, D., Chaudhary, V., Young,
  M., Crespo, J.-F., & Dennison, D. (2015). Hidden technical debt in machine learning systems.
  *Advances in Neural Information Processing Systems, 28*, 2503–2511.

_(Agregar las fuentes que el equipo efectivamente citó y quitar las que no se usaron: una
bibliografía con material no leído se nota en la defensa.)_
