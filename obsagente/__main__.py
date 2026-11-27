"""Línea de comandos del harness.

    python -m obsagente <comando>

El orden normal de trabajo es: `auth` una vez, `correr` para medir, `bitacora` para traerse lo que
registró el servidor, `metricas` y `analizar` para los números, `carga` para la rampa y `tablero`
para verlo todo.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import analisis_logs, carga as carga_mod, demo as demo_mod, metricas as metricas_mod, runner
from .auth import ErrorAuth, autorizar, token_vigente
from .cliente_erp import ClienteErp, ErrorErp
from .cliente_mcp import ClienteMcp, ErrorTransporte
from .config import Config
from .escenarios import FAMILIAS, cargar


def _token(cfg: Config) -> str:
    try:
        return token_vigente(cfg)
    except ErrorAuth as e:
        raise SystemExit(f"{e}")


def cmd_auth(cfg: Config, args) -> int:
    tokens = autorizar(cfg, escritura=args.escritura)
    print(f"Listo. Scopes concedidos: {tokens.scope or '(ninguno)'}")
    if args.escritura:
        print("Ojo: con erp.write las herramientas de escritura dejan de estar denegadas, y los "
              "escenarios de la familia 'acceso' van a fallar a propósito.")
    return 0


def cmd_herramientas(cfg: Config, args) -> int:
    with ClienteMcp(cfg.mcp_url, _token(cfg)) as agente:
        herramientas = agente.listar_herramientas()
    print(f"{len(herramientas)} herramientas publicadas por el agente:\n")
    for h in sorted(herramientas, key=lambda x: x["name"]):
        print(f"  {h['name']:32} {h.get('description', '')[:90]}")
    return 0


def cmd_escenarios(cfg: Config, args) -> int:
    escenarios = cargar()
    publicadas: set[str] = set()
    if args.verificar:
        try:
            with ClienteMcp(cfg.mcp_url, _token(cfg)) as agente:
                publicadas = {h["name"] for h in agente.listar_herramientas()}
        except (ErrorTransporte, SystemExit) as e:
            print(f"aviso: no se pudo verificar contra el agente ({e})")

    for familia in FAMILIAS:
        de_la_familia = [e for e in escenarios if e.familia == familia]
        print(f"\n{familia} ({len(de_la_familia)})")
        for e in de_la_familia:
            marca = ""
            if publicadas and e.herramienta not in publicadas:
                marca = "  <- el agente no publica esta herramienta"
            print(f"  {e.id:34} {e.herramienta:28} espera {e.estado}{marca}")
    print(f"\nTotal: {len(escenarios)} escenarios")
    return 0


def cmd_correr(cfg: Config, args) -> int:
    archivo, corrida = runner.ejecutar(cfg, _token(cfg), repeticiones=args.repeticiones,
                                       familias=args.familia or None, mezclar=args.mezclar,
                                       pausa=args.pausa, recursos=not args.sin_recursos,
                                       nota=args.nota)
    print(f"\n{corrida.llamadas} llamadas en {archivo}")
    print(f"Metadatos en {archivo.with_suffix('.meta.json')}")
    print("Ahora: `python -m obsagente metricas` y `python -m obsagente bitacora`")
    return 0


def cmd_bitacora(cfg: Config, args) -> int:
    """Baja del ERP lo que el servidor registró de la corrida, para poder cruzarlo por traza."""
    corrida = Path(args.corrida) if args.corrida else runner.ultima_corrida(cfg)
    if not corrida:
        raise SystemExit("No hay corridas: corré `obsagente correr` primero")
    meta_archivo = corrida.with_suffix(".meta.json")
    if not meta_archivo.exists():
        raise SystemExit(f"Falta {meta_archivo}: no se sabe qué ventana de tiempo pedir")
    meta = json.loads(meta_archivo.read_text(encoding="utf-8"))

    if not (cfg.erp_email and cfg.erp_password):
        raise SystemExit("Hacen falta ERP_EMAIL y ERP_PASSWORD en el .env")
    with ClienteErp(cfg.erp_url, cfg.observability_token) as erp:
        try:
            erp.entrar(cfg.erp_email, cfg.erp_password)
            llamadas = erp.bitacora_completa(meta["inicio"], meta["fin"])
        except ErrorErp as e:
            raise SystemExit(str(e))

    destino = cfg.dir_datos("bitacora") / f"{corrida.stem}.jsonl"
    normalizadas = analisis_logs.bitacora_por_traza(llamadas)
    with destino.open("w", encoding="utf-8") as salida:
        for fila in normalizadas.values():
            salida.write(json.dumps(fila, ensure_ascii=False) + "\n")
    print(f"{len(normalizadas)} llamadas del servidor en {destino}")
    return 0


def _archivos(cfg: Config, args) -> tuple[Path, Path | None, list[dict]]:
    if args.demo:
        carpeta = cfg.datos / "demo"
        if not (carpeta / "corrida.jsonl").exists():
            raise SystemExit("No hay datos de demostración: corré `obsagente demo`")
        return carpeta / "corrida.jsonl", carpeta / "recursos.jsonl", analisis_logs.leer_jsonl(
            carpeta / "telemetria.jsonl")
    corrida = Path(args.corrida) if args.corrida else runner.ultima_corrida(cfg)
    if not corrida:
        raise SystemExit("No hay corridas: corré `obsagente correr`, o `obsagente demo` para "
                         "generar datos sintéticos")
    recursos = cfg.datos / "recursos" / f"{corrida.stem}.jsonl"
    servidor = analisis_logs.leer_jsonl(cfg.datos / "bitacora" / f"{corrida.stem}.jsonl")
    if not servidor and cfg.telemetria_archivo:
        # El archivo del backend es acumulativo: se recorta a la ventana de esta corrida para no
        # mezclarla con las anteriores ni con lo que dejaron las pruebas.
        todas = analisis_logs.leer_jsonl(Path(cfg.telemetria_archivo))
        meta_archivo = corrida.with_suffix(".meta.json")
        if meta_archivo.exists():
            meta = json.loads(meta_archivo.read_text(encoding="utf-8"))
            servidor = analisis_logs.en_ventana(todas, meta.get("inicio"), meta.get("fin"))
        else:
            servidor = todas
    return corrida, recursos if recursos.exists() else None, servidor


def cmd_metricas(cfg: Config, args) -> int:
    corrida, recursos, _ = _archivos(cfg, args)
    filas = runner.leer_corrida(corrida)
    m = metricas_mod.calcular(filas, recursos)
    resumen = metricas_mod.resumen_markdown(m, corrida.stem)
    # Primero a disco y después a pantalla: medir cuesta una corrida entera, imprimir no cuesta nada.
    destino = cfg.dir_datos("metricas")
    (destino / f"{corrida.stem}.json").write_text(json.dumps(m, indent=2, ensure_ascii=False,
                                                             default=str), encoding="utf-8")
    (destino / f"{corrida.stem}.md").write_text(resumen, encoding="utf-8")
    print(resumen)
    if any(f.get("sintetico") for f in filas):
        print("AVISO: estos números salen de datos sintéticos (obsagente demo).\n")
    print(f"Guardado en {destino / (corrida.stem + '.json')} y .md")
    return 0


def cmd_analizar(cfg: Config, args) -> int:
    corrida, recursos, servidor = _archivos(cfg, args)
    filas = runner.leer_corrida(corrida)
    muestras = analisis_logs.leer_jsonl(recursos) if recursos else []
    escalones = []
    resumenes = sorted((cfg.datos / "carga").glob("*.resumen.json"), reverse=True) \
        if (cfg.datos / "carga").exists() else []
    if args.demo:
        demo_carga = cfg.datos / "demo" / "carga.resumen.json"
        if demo_carga.exists():
            escalones = json.loads(demo_carga.read_text(encoding="utf-8"))["escalones"]
    elif resumenes:
        escalones = json.loads(resumenes[0].read_text(encoding="utf-8"))["escalones"]

    analisis = analisis_logs.analizar(filas, servidor, muestras, escalones)
    texto = analisis_logs.resumen_markdown(analisis)
    destino = cfg.dir_datos("metricas") / f"{corrida.stem}-analisis.md"
    destino.write_text(texto, encoding="utf-8")
    print(texto)
    print(f"Guardado en {destino}")
    return 0


def cmd_carga(cfg: Config, args) -> int:
    escalones = [int(x) for x in args.concurrencia.split(",")]
    archivo, resumenes = carga_mod.ejecutar(cfg, _token(cfg), escalones, segundos=args.segundos,
                                            recursos=not args.sin_recursos)
    print(f"\nDetalle en {archivo}\nResumen en {archivo.with_suffix('.resumen.json')}")
    for r in resumenes:
        print(f"  {r['concurrencia']:3} en paralelo · {r['ok_por_segundo']} ok/s · "
              f"p95 {r['p95_ms']} ms · {r['limitadas']} limitadas")
    return 0


def cmd_agente(cfg: Config, args) -> int:
    from . import agente_llm
    archivo, resumen = agente_llm.ejecutar(cfg, _token(cfg), vueltas_maximas=args.vueltas)
    print(f"\nElección correcta de herramienta: {resumen['aciertos']}/{resumen['preguntas']} "
          f"({resumen['precision_eleccion']:.1%})")
    print(f"Detalle en {archivo}")
    return 0


def cmd_demo(cfg: Config, args) -> int:
    archivos = demo_mod.generar(cfg, repeticiones=args.repeticiones)
    print("Datos SINTÉTICOS generados (no son mediciones):")
    for nombre, ruta in archivos.items():
        print(f"  {nombre:11} {ruta}")
    print("\nVerlos: streamlit run obsagente/dashboard.py  (elegí la corrida DEMO)")
    return 0


def cmd_tablero(cfg: Config, args) -> int:
    import subprocess
    destino = Path(__file__).resolve().parent / "dashboard.py"
    return subprocess.call([sys.executable, "-m", "streamlit", "run", str(destino)])


def construir_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="obsagente", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="comando", required=True)

    p = sub.add_parser("auth", help="conecta el harness al agente por OAuth (abre el navegador)")
    p.add_argument("--escritura", action="store_true",
                   help="pide también erp.write (por defecto solo lectura)")
    p.set_defaults(func=cmd_auth)

    p = sub.add_parser("herramientas", help="lista las herramientas que publica el agente")
    p.set_defaults(func=cmd_herramientas)

    p = sub.add_parser("escenarios", help="lista el banco de escenarios")
    p.add_argument("--verificar", action="store_true",
                   help="comprueba contra el agente que las herramientas existan")
    p.set_defaults(func=cmd_escenarios)

    p = sub.add_parser("correr", help="ejecuta los escenarios y mide cada llamada")
    p.add_argument("--repeticiones", type=int, default=3)
    p.add_argument("--familia", action="append", choices=list(FAMILIAS),
                   help="se puede repetir; por defecto, todas")
    p.add_argument("--mezclar", action="store_true", help="desordena los escenarios en cada repetición")
    p.add_argument("--pausa", type=float, default=0.0, help="segundos entre llamadas")
    p.add_argument("--sin-recursos", action="store_true", help="no muestrear /actuator")
    p.add_argument("--nota", default="", help="para qué era esta corrida")
    p.set_defaults(func=cmd_correr)

    p = sub.add_parser("bitacora", help="baja del ERP lo que el servidor registró de la corrida")
    p.add_argument("--corrida", help="archivo .jsonl; por defecto, la última")
    p.set_defaults(func=cmd_bitacora)

    for nombre, funcion, ayuda in (
            ("metricas", cmd_metricas, "precisión, consistencia, errores, latencia y recursos"),
            ("analizar", cmd_analizar, "cruza cliente, servidor y recursos y lista las señales")):
        p = sub.add_parser(nombre, help=ayuda)
        p.add_argument("--corrida", help="archivo .jsonl; por defecto, la última")
        p.add_argument("--demo", action="store_true", help="usar los datos sintéticos")
        p.set_defaults(func=funcion)

    p = sub.add_parser("carga", help="rampa de concurrencia")
    p.add_argument("--concurrencia", default="1,2,4,8,16")
    p.add_argument("--segundos", type=int, default=20, help="duración de cada escalón")
    p.add_argument("--sin-recursos", action="store_true")
    p.set_defaults(func=cmd_carga)

    p = sub.add_parser("agente", help="modo con modelo real: mide la elección de herramienta")
    p.add_argument("--vueltas", type=int, default=4, help="máximo de vueltas por pregunta")
    p.set_defaults(func=cmd_agente)

    p = sub.add_parser("demo", help="genera datos SINTÉTICOS para ver el tablero sin el ERP")
    p.add_argument("--repeticiones", type=int, default=5)
    p.set_defaults(func=cmd_demo)

    p = sub.add_parser("tablero", help="abre el tablero (streamlit)")
    p.set_defaults(func=cmd_tablero)
    return parser


def main(argv: list[str] | None = None) -> int:
    # La consola de Windows usa cp1252: un mensaje del ERP con una flecha o una comilla tipográfica
    # la haría fallar con UnicodeEncodeError en medio de un informe ya calculado.
    for flujo in (sys.stdout, sys.stderr):
        try:
            flujo.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass
    args = construir_parser().parse_args(argv)
    cfg = Config.cargar()
    try:
        return args.func(cfg, args)
    except KeyboardInterrupt:
        print("\nInterrumpido.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
