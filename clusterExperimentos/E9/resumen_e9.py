#!/usr/bin/env python3
"""
resumen_e9.py -- junta las repeticiones de E9 en tablas.

Uso:
  python3 resumen_e9.py ~/devac_resultados/e9/completo_*      (una o varias carpetas de corrida, de uno o los dos modos)

Por modo (repetidor / directo), numero de politicas y configuracion M x K (nodos x copias por nodo):
  0. clientes: hasta que ritmo por cliente no se atrasaron (sirve para decidir cuantos nodos amd pedir)
  1. capacidad (fase A) y cuantas veces la de 1x1; las configuraciones con 8 copias en total se marcan para
     comparar juntar contra repartir
  2. mantener las copias al dia (fase B): ventana, reparto local del repetidor, reacomodo
  3. exactitud
  4. si hay corridas de los dos modos: repetidor contra directo en las mismas configuraciones
  5. desglose del tiempo de respuesta, si la corrida fue de desglose
"""
import csv
import glob
import json
import math
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path


def num(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def load(dirs, kind):
    rows = []
    for d in dirs:
        for f in sorted(glob.glob(str(Path(d) / f"e9_*_{kind}.csv"))):
            with open(f, encoding="utf-8") as fh:
                rows += list(csv.DictReader(fh))
    return rows


def clients_by_mode(dirs):
    out = {}
    for d in dirs:
        for f in glob.glob(str(Path(d) / "e9_*_meta.json")):
            m = json.loads(Path(f).read_text(encoding="utf-8"))
            out[(m["modo"], int(m["n_eventos"]))] = int(m["clientes"])
    return out


def med(vals):
    vals = [v for v in vals if v is not None]
    return st.median(vals) if vals else None


def fmt(v, d=1):
    if v is None:
        return "-"
    if abs(v) >= 1000:
        return f"{v:,.0f}"
    return f"{v:.{d}f}"


def table(head, rows):
    if not rows:
        return
    w = [max(len(str(h)), *(len(str(r[i])) for r in rows)) for i, h in enumerate(head)]
    line = lambda r: "  ".join(str(c).rjust(w[i]) for i, c in enumerate(r))  # noqa: E731
    print(line(head))
    print("  ".join("-" * x for x in w))
    for r in rows:
        print(line(r))
    print()


def cfg(r):
    return int(r["nodos"]), int(r["por_nodo"])


def order(keys):
    return sorted(keys, key=lambda c: (c[0] * c[1], c[0]))


def clients_table(esc, ncli):
    """Ritmo por cliente: el mas alto sin atraso y el mas bajo con atraso (> 50 ms de p99 al enviar)."""
    g = defaultdict(list)
    for s in esc:
        g[(s["modo"], int(s["n"]))].append(s)
    out = []
    for (modo, n), rr in sorted(g.items()):
        c = ncli.get((modo, n))
        if not c:
            continue
        # desde que E9 usa solo algunos clientes por configuracion, cada escalon dice cuantos pidieron
        per = [(num(s["ritmo_pedido_por_s"]) / (num(s.get("clientes_activos")) or c), s.get("cliente_atrasado") == "True")
               for s in rr if num(s["ritmo_pedido_por_s"])]
        ok = [p for p, late in per if not late]
        bad = [p for p, late in per if late]
        out.append([modo, n, c, fmt(max(ok)) if ok else "-", fmt(min(bad)) if bad else "nunca",
                    sum(1 for _, late in per if late), len(per)])
    print("0) Clientes: solicitudes por segundo que pidio cada proceso cliente")
    table(["modo", "politicas", "clientes (total)", "mas alto sin atraso", "mas bajo con atraso", "escalones atrasados",
           "escalones"], out)
    print("   para M x K copias hacen falta unos (capacidad esperada) / (mas alto sin atraso) clientes; un nodo amd\n"
          "   aguanta ~32 procesos cliente\n")


def breakdown(rows):
    g = defaultdict(list)
    for x in rows:
        g[(x["modo"], int(x["n"]), *cfg(x), float(x["ritmo_por_copia"]))].append(x)
    out = []
    for (modo, n, M, K, rate), rr in sorted(g.items()):
        f = lambda c: med(num(x[c]) for x in rr)  # noqa: E731
        out.append([modo, n, f"{M}x{K}", fmt(rate * M * K), fmt(f("respuesta_media_ms"), 3),
                    fmt(f("envio_cliente_media_ms"), 3), fmt(f("red_ida_vuelta_media_ms"), 3),
                    fmt(f("evaluacion_media_ms"), 3), fmt(f("copia_sin_evaluar_media_ms"), 3),
                    fmt(f("fuera_media_ms"), 3), fmt(f("copia_cpu_pct"), 0) + "%",
                    sum(int(x["inconsistentes"]) for x in rr)])
    print("5) Desglose del tiempo de respuesta (promedios en ms, mediana de las repeticiones)")
    table(["modo", "politicas", "config", "pedidas/s", "respuesta", "envio cliente", "red", "evaluacion",
           "en copia sin evaluar", "fuera de la copia", "procesador copia", "incorrectas"], out)


def main():
    dirs = [d for a in sys.argv[1:] for d in glob.glob(a)]
    if not dirs:
        sys.exit("uso: resumen_e9.py CARPETA_DE_CORRIDA [...]")
    camb, esc, desg = load(dirs, "cambios"), load(dirs, "escalones"), load(dirs, "desglose")
    ncli = clients_by_mode(dirs)
    if esc:
        clients_table(esc, ncli)
    if desg:
        breakdown(desg)
    if not camb:
        if not desg:
            sys.exit("no encontre e9_*_cambios.csv en " + ", ".join(dirs))
        return

    # mediciones descartadas: la saturacion la causo el cliente (se atraso mas de 1 s y DEvAC si atendio el 99%)
    bad = {}
    for s in esc:
        if s.get("saturado") != "True":
            continue
        lag, ped, resp = num(s.get("atraso_cliente_p99_ms")), num(s["ritmo_pedido_por_s"]), num(s["respondidas_por_s"])
        if lag and lag > 1000 and ped and resp and resp >= 0.99 * ped:
            bad.setdefault((s["modo"], int(s["n"]), int(s["rep"]), *cfg(s)), []).append(
                f"escalon {s['escalon']}: {fmt(ped)}/s pedidas, atraso del cliente {fmt(lag / 1000, 1)} s")
    if bad:
        print("Mediciones descartadas (saturacion causada por el cliente, no por DEvAC):")
        for (modo, n, rp, M, K), why in sorted(bad.items()):
            print(f"   {modo}, {n} politicas, repeticion {rp + 1}, {M}x{K} -> " + "; ".join(why))
        print()
    camb = [r for r in camb if (r["modo"], int(r["n"]), int(r["rep"]), *cfg(r)) not in bad]

    groups = defaultdict(lambda: defaultdict(list))
    for r in camb:
        groups[(r["modo"], int(r["n"]))][cfg(r)].append(r)
    cap_by = {}
    for (modo, n), g in sorted(groups.items()):
        configs = order(g)
        reps = sorted({int(r["rep"]) for rr in g.values() for r in rr})
        print(f"=== E9 {modo}, {n} politicas, {len(reps)} repeticiones, configuraciones "
              + " ".join(f"{m}x{k}" for m, k in configs) + "\n")
        ok = {c: med(num(r["ritmo_aguanto_por_s"]) for r in g[c]) for c in configs}
        sat = {c: med(num(r["ritmo_saturacion_por_s"]) for r in g[c]) for c in configs}
        cap_by[(modo, n)] = ok
        one = ok.get((1, 1))
        out = []
        for c in configs:
            R = c[0] * c[1]
            times = ok[c] / one if one and ok[c] else None
            late = sum(1 for s in esc if s["modo"] == modo and int(s["n"]) == n and cfg(s) == c
                       and s.get("cliente_atrasado") == "True")
            out.append([f"{c[0]}x{c[1]}" + (" *" if R == 8 else ""), c[0], c[1], R, len(g[c]), fmt(ok[c]), fmt(sat[c]),
                        f"{times:.1f}" if times else "-", f"{100 * times / R:.0f}%" if times else "-", late])
        print("1) Capacidad, solo preguntas (mediana de las repeticiones). * = 8 copias en total: juntar contra repartir")
        table(["config", "nodos", "copias/nodo", "copias", "reps", "aguanto/s", "se saturo/s", "veces 1x1",
               "eficiencia", "escalones con clientes atrasados"], out)

        out = []
        for c in configs:
            rr = g[c]
            vmax = [v for v in (num(r["ventana_max_ms"]) for r in rr) if v is not None]
            out.append([f"{c[0]}x{c[1]}", fmt(med(num(r["ventana_p50_ms"]) for r in rr), 2),
                        fmt(med(num(r["ventana_p95_ms"]) for r in rr), 2), fmt(max(vmax), 1) if vmax else "-",
                        fmt(med(num(r.get("reparto_local_p50_ms")) for r in rr), 2),
                        fmt(med(num(r["aplicar_cambio_copia_p50_ms"]) for r in rr), 2),
                        fmt(med(num(r["reacomodo_hasta_ultima_copia_s"]) for r in rr), 2),
                        fmt(med(num(r["p95_antes_reacomodo_ms"]) for r in rr)),
                        fmt(med(num(r["p95_durante_reacomodo_ms"]) for r in rr)),
                        sum(int(r["cambios_sin_acuse_de_todas"]) for r in rr)])
        print("2) Mantener las copias al dia, fase B (mediana; ventana = del envio de un cambio al acuse de la ultima copia)")
        table(["config", "ventana p50 ms", "ventana p95 ms", "ventana max ms", "reparto local p50 ms",
               "aplicar cambio ms", "reacomodo hasta ultima copia s", "p95 antes ms", "p95 durante reacomodo ms",
               "sin acuse"], out)
        print("   reparto local: del momento en que el repetidor recibe un cambio al acuse de su ultima copia\n"
              "   (vacio en modo directo, donde no hay repetidor)\n")

        out = []
        for c in configs:
            rr = g[c]
            fo = [num(r["final_ok_min_pct"]) for r in rr if num(r["final_ok_min_pct"]) is not None]
            out.append([f"{c[0]}x{c[1]}", sum(int(r["inconsistentes"]) for r in rr),
                        f"{min(fo):.1f}%" if fo else "-", sum(int(r["copias_desfasadas"]) for r in rr),
                        sum(int(r["errores_copias"]) for r in rr), sum(int(r["errores_principal"]) for r in rr)])
        print("3) Exactitud (suma de las repeticiones)")
        table(["config", "respuestas incorrectas", "final igual al oraculo (peor)", "copias desfasadas",
               "errores copias", "errores principal"], out)

    # ---------------- repetidor contra directo
    for n in sorted({n for _, n in groups}):
        if ("repetidor", n) in groups and ("directo", n) in groups:
            gr, gd = groups[("repetidor", n)], groups[("directo", n)]
            out = []
            for c in order(set(gr) & set(gd)):
                out.append([f"{c[0]}x{c[1]}", fmt(cap_by[("repetidor", n)][c]), fmt(cap_by[("directo", n)][c]),
                            fmt(med(num(r["ventana_p95_ms"]) for r in gr[c]), 2),
                            fmt(med(num(r["ventana_p95_ms"]) for r in gd[c]), 2),
                            fmt(med(num(r["reacomodo_hasta_ultima_copia_s"]) for r in gr[c]), 2),
                            fmt(med(num(r["reacomodo_hasta_ultima_copia_s"]) for r in gd[c]), 2)])
            print(f"4) Repetidor contra directo, {n} politicas (medianas)")
            table(["config", "aguanto/s repetidor", "aguanto/s directo", "ventana p95 ms repetidor",
                   "ventana p95 ms directo", "reacomodo s repetidor", "reacomodo s directo"], out)


if __name__ == "__main__":
    main()
