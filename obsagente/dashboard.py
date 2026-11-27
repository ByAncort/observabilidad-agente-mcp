"""Tablero de observabilidad del agente (Streamlit).

Cuatro pestañas, una por pregunta: ¿contesta bien?, ¿cuánto tarda?, ¿repite lo mismo?, ¿qué le
cuesta al servidor? Cada gráfico sale de un archivo que se puede abrir aparte, y arriba siempre se
dice de qué corrida salen los números: un tablero sin esa línea invita a mostrar una cifra vieja o,
peor, una sintética.

    streamlit run obsagente/dashboard.py
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st

# Importaciones absolutas: streamlit ejecuta este archivo como script, sin contexto de paquete, así
# que las relativas (from .config import ...) fallarían. El paquete está instalado (pip install -e .).
from obsagente.analisis_logs import analizar, leer_jsonl
from obsagente.config import Config
from obsagente.metricas import calcular

st.set_page_config(page_title="Observabilidad del agente", page_icon="📊", layout="wide")


# ------------------------------------------------------------------ carga de datos


def corridas_disponibles(cfg: Config) -> dict[str, dict[str, Path]]:
    """Cada corrida con sus archivos. La demo sintética aparece al final y marcada."""
    disponibles: dict[str, dict[str, Path]] = {}
    carpeta = cfg.datos / "corridas"
    if carpeta.exists():
        for archivo in sorted(carpeta.glob("*.jsonl"), reverse=True):
            if archivo.name.endswith(".meta.json"):
                continue
            nombre = archivo.stem
            disponibles[nombre] = {
                "corrida": archivo,
                "recursos": cfg.datos / "recursos" / f"{nombre}.jsonl",
                "meta": archivo.with_suffix(".meta.json"),
            }
    demo = cfg.datos / "demo"
    if (demo / "corrida.jsonl").exists():
        disponibles["DEMO (datos sintéticos)"] = {
            "corrida": demo / "corrida.jsonl",
            "recursos": demo / "recursos.jsonl",
            "telemetria": demo / "telemetria.jsonl",
            "carga": demo / "carga.resumen.json",
        }
    return disponibles


@st.cache_data(show_spinner=False)
def cargar_filas(ruta: str) -> list[dict]:
    return leer_jsonl(Path(ruta))


def telemetria_de(cfg: Config, archivos: dict[str, Path]) -> list[dict]:
    """Del archivo de la demo, o del JSONL que escribe el backend si está configurado."""
    if "telemetria" in archivos:
        return cargar_filas(str(archivos["telemetria"]))
    bitacora = cfg.datos / "bitacora" / f"{archivos['corrida'].stem}.jsonl"
    if bitacora.exists():
        return cargar_filas(str(bitacora))
    if cfg.telemetria_archivo and Path(cfg.telemetria_archivo).exists():
        return cargar_filas(cfg.telemetria_archivo)
    return []


def escalones_de(cfg: Config, archivos: dict[str, Path]) -> list[dict]:
    if "carga" in archivos and archivos["carga"].exists():
        return json.loads(archivos["carga"].read_text(encoding="utf-8")).get("escalones", [])
    carpeta = cfg.datos / "carga"
    resumenes = sorted(carpeta.glob("*.resumen.json"), reverse=True) if carpeta.exists() else []
    if resumenes:
        return json.loads(resumenes[0].read_text(encoding="utf-8")).get("escalones", [])
    return []


# ------------------------------------------------------------------ interfaz

cfg = Config.cargar()
st.title("Observabilidad del agente de IA del ERP")

disponibles = corridas_disponibles(cfg)
if not disponibles:
    st.warning("No hay corridas todavía. Corré `obsagente correr` contra el ERP, o "
               "`obsagente demo` para generar datos sintéticos y ver cómo se ve el tablero.")
    st.stop()

elegida = st.sidebar.selectbox("Corrida", list(disponibles.keys()))
archivos = disponibles[elegida]
filas = cargar_filas(str(archivos["corrida"]))
if not filas:
    st.error("La corrida elegida no tiene llamadas.")
    st.stop()

sintetica = any(f.get("sintetico") for f in filas)
if sintetica:
    st.error("**Datos sintéticos.** Generados con `obsagente demo` para mostrar el tablero. "
             "No son mediciones del ERP y no sirven como evidencia.")

herramientas = sorted({f["herramienta"] for f in filas})
familias = sorted({f["familia"] for f in filas})
sel_familias = st.sidebar.multiselect("Familias", familias, default=familias)
sel_herramientas = st.sidebar.multiselect("Herramientas", herramientas, default=herramientas)
filas = [f for f in filas if f["familia"] in sel_familias and f["herramienta"] in sel_herramientas]
if not filas:
    st.warning("El filtro dejó la corrida vacía.")
    st.stop()

recursos = cargar_filas(str(archivos.get("recursos", Path("/no"))))
telemetria = telemetria_de(cfg, archivos)
escalones = escalones_de(cfg, archivos)
m = calcular(filas, archivos.get("recursos"))

df = pd.DataFrame(filas)
st.caption(f"Corrida **{elegida}** · {m['llamadas']} llamadas · {m['escenarios']} escenarios · "
           f"{m['duracion_s']} s · ERP: {cfg.erp_url}")

resumen, latencia, calidad, recursos_tab = st.tabs(
    ["Resumen", "Latencia", "Calidad y consistencia", "Recursos y errores"])

# --- Resumen ---
with resumen:
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Precisión", f"{m['precision']:.1%}")
    c2.metric("Consistencia", "sin datos" if m["consistencia"] is None else f"{m['consistencia']:.1%}")
    c3.metric("Tasa de error", f"{m['tasa_error']:.2%}")
    c4.metric("Latencia p95", f"{m['latencia']['p95_ms']:.0f} ms" if m["latencia"]["p95_ms"] else "—")
    c5.metric("Llamadas/s", m["llamadas_por_segundo"] or "—")

    izquierda, derecha = st.columns(2)
    familias_df = pd.DataFrame([
        {"familia": familia, "precision": datos["precision"], "llamadas": datos["llamadas"]}
        for familia, datos in m["precision_por_familia"].items()])
    izquierda.plotly_chart(
        px.bar(familias_df, x="familia", y="precision", text="llamadas", range_y=[0, 1],
               title="Precisión por familia de escenarios",
               labels={"precision": "precisión", "familia": ""}),
        use_container_width=True)

    estados = df["estado_observado"].value_counts().reset_index()
    estados.columns = ["estado", "llamadas"]
    derecha.plotly_chart(
        px.pie(estados, names="estado", values="llamadas", hole=0.45,
               title="Cómo terminó cada llamada"),
        use_container_width=True)

    st.subheader("Por herramienta")
    tabla = pd.DataFrame([{"herramienta": k, **v} for k, v in m["por_herramienta"].items()])
    st.dataframe(tabla.sort_values("p95_ms", ascending=False), use_container_width=True,
                 hide_index=True)

# --- Latencia ---
with latencia:
    con_latencia = df[df["latencia_ms"].notna()]
    if con_latencia.empty:
        st.info("Esta corrida no tiene latencias medidas.")
    else:
        st.plotly_chart(
            px.box(con_latencia, x="herramienta", y="latencia_ms", points="outliers",
                   title="Distribución de la latencia por herramienta (medida en el cliente)",
                   labels={"latencia_ms": "ms", "herramienta": ""}),
            use_container_width=True)

        con_latencia = con_latencia.sort_values("ts")
        st.plotly_chart(
            px.scatter(con_latencia, x="ts", y="latencia_ms", color="familia",
                       hover_data=["escenario", "trace_id"],
                       title="Latencia en el tiempo: cada punto es una llamada",
                       labels={"latencia_ms": "ms", "ts": ""}),
            use_container_width=True)

        if telemetria:
            servidor = pd.DataFrame(telemetria)[["trace_id", "duration_ms"]]
            unido = con_latencia.merge(servidor, on="trace_id", how="inner")
            if not unido.empty:
                unido["brecha_ms"] = unido["latencia_ms"] - unido["duration_ms"]
                st.plotly_chart(
                    px.bar(unido.groupby("herramienta")[["latencia_ms", "duration_ms"]].median()
                           .reset_index().melt(id_vars="herramienta"),
                           x="herramienta", y="value", color="variable", barmode="group",
                           title="Mediana por herramienta: lo que espera el cliente contra lo que "
                                 "tarda el servidor",
                           labels={"value": "ms", "variable": "", "herramienta": ""}),
                    use_container_width=True)
                st.caption(f"La diferencia es lo que no se explica por el trabajo del servidor "
                           f"(mediana {unido['brecha_ms'].median():.0f} ms sobre "
                           f"{len(unido)} llamadas unidas por traza).")
            else:
                st.info("No hay trazas en común entre el cliente y el servidor para esta corrida.")

        if escalones:
            carga_df = pd.DataFrame(escalones)
            st.subheader("Rampa de concurrencia")
            st.plotly_chart(
                px.line(carga_df, x="concurrencia", y=["p50_ms", "p95_ms", "p99_ms"], markers=True,
                        title="Percentiles según la cantidad de llamadas en paralelo",
                        labels={"value": "ms", "variable": "", "concurrencia": "en paralelo"}),
                use_container_width=True)
            st.plotly_chart(
                px.bar(carga_df, x="concurrencia", y=["ok", "limitadas", "errores"],
                       title="Qué pasó con cada llamada en cada escalón",
                       labels={"value": "llamadas", "variable": "", "concurrencia": "en paralelo"}),
                use_container_width=True)

# --- Calidad ---
with calidad:
    consistencia = pd.DataFrame([{"escenario": k, **v}
                                 for k, v in m["consistencia_por_escenario"].items()])
    st.subheader("Repeticiones del mismo escenario")
    matriz = df.pivot_table(index="escenario", columns="repeticion", values="acierto",
                            aggfunc="first")
    st.plotly_chart(
        px.imshow(matriz.astype(float), color_continuous_scale=["#c0392b", "#27ae60"],
                  aspect="auto", title="Acierto por escenario y repetición (verde = acertó)",
                  labels={"x": "repetición", "y": "", "color": "acierto"}),
        use_container_width=True)

    st.subheader("Estabilidad del valor devuelto")
    st.dataframe(consistencia[["escenario", "familia", "herramienta", "repeticiones",
                               "valores_distintos", "fraccion_igual", "volatil",
                               "latencia_promedio_ms", "latencia_cv"]]
                 .sort_values(["fraccion_igual", "latencia_cv"], ascending=[True, False]),
                 use_container_width=True, hide_index=True)
    st.caption("`fraccion_igual` por debajo de 1 significa que el mismo pedido devolvió valores "
               "distintos. Los escenarios volátiles quedan fuera de la métrica global.")

    fallas = df[~df["acierto"].astype(bool)]
    st.subheader(f"Fallas ({len(fallas)})")
    if fallas.empty:
        st.success("Todas las llamadas terminaron como el escenario esperaba.")
    else:
        st.dataframe(fallas[["escenario", "familia", "herramienta", "repeticion",
                             "estado_esperado", "estado_observado", "observado", "esperado",
                             "motivo", "trace_id"]],
                     use_container_width=True, hide_index=True)

# --- Recursos ---
with recursos_tab:
    if recursos:
        rec = pd.DataFrame([r for r in recursos if "error" not in r])
        if not rec.empty:
            rec["momento"] = pd.to_datetime(rec["ts"], unit="s")
            c1, c2, c3 = st.columns(3)
            c1.metric("Heap máximo", f"{rec['heap_usado_mb'].max():.0f} MB")
            if "cpu_proceso" in rec:
                c2.metric("CPU del proceso (máx.)", f"{rec['cpu_proceso'].max():.0%}")
            if "conexiones_pendientes" in rec:
                c3.metric("Conexiones en espera (máx.)", int(rec["conexiones_pendientes"].max()))
            st.plotly_chart(
                px.line(rec, x="momento", y=[c for c in ("heap_usado_mb", "so_rss_mb") if c in rec],
                        title="Memoria durante la corrida",
                        labels={"value": "MB", "variable": "", "momento": ""}),
                use_container_width=True)
            st.plotly_chart(
                px.line(rec, x="momento",
                        y=[c for c in ("cpu_proceso", "conexiones_activas", "conexiones_pendientes")
                           if c in rec],
                        title="Procesador y conexiones a la base",
                        labels={"value": "", "variable": "", "momento": ""}),
                use_container_width=True)
    else:
        st.info("Sin muestras de recursos: hacen falta ERP_EMAIL/ERP_PASSWORD y, fuera de la propia "
                "máquina, OBSERVABILITY_TOKEN.")

    st.subheader("Señales encontradas en los registros")
    analisis = analizar(filas, telemetria, recursos, escalones)
    st.caption(f"{analisis['trazas_cruzadas']} de {analisis['llamadas_cliente']} llamadas del cliente "
               f"se pudieron unir con su línea del servidor por traza.")
    if not analisis["hallazgos"]:
        st.success("Ninguna señal por encima de los umbrales configurados.")
    for hallazgo in analisis["hallazgos"]:
        with st.expander(hallazgo["titulo"]):
            st.json(hallazgo["evidencia"])
            if hallazgo.get("a_revisar"):
                st.markdown(f"**Dónde mirar:** {hallazgo['a_revisar']}")
            if hallazgo.get("trazas"):
                st.code(" ".join(hallazgo["trazas"]))
    st.info("Son señales con su evidencia, no conclusiones: la interpretación y las propuestas las "
            "escribe el equipo en el informe.")
