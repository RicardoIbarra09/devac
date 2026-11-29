#!/usr/bin/env python3
# D2: tiempo por cambio de la Q completa, la Q incremental y la actualizacion del grafo segun el
# tamano de la red, y tiempo de una reconstruccion completa. escribe resultados/d2_escalamiento.csv
# (una fila por tamano y repeticion); D5 lo usa para pasar su costo a segundos
#
# uso:
#   python3 paper1_dinamica/D2_escalamiento/resumen_d2.py                  (job mas reciente de resultados/crudo/d2)
#   python3 paper1_dinamica/D2_escalamiento/resumen_d2.py resultados/crudo/d2/<JOB>

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from datos import (RESULTS, ci95, guard_label, job_dir_from_argv, load_runs, mean, subfolders,  # noqa: E402
                   warn_mixed_guard, write_csv)


# la reconstruccion final separada en lo que cuesta con un solo louvain y lo que agrega la regla de
# aceptacion (Q de la vigente y de cada intento, y los reintentos completos). sin la regla, o en corridas
# de antes de ella, el extra es 0
def split_rebuild(final: dict) -> dict:
    if not final:
        return {"rebuild_single_s": None, "rebuild_extra_s": None, "rebuild_t_guard_s": None,
                "rebuild_t_retries_s": None, "rebuild_louvain_runs": None, "rebuild_attempts": None,
                "rebuild_chosen": None}
    guard, retries = final.get("t_guard_s", 0.0), final.get("t_retries_s", 0.0)
    return {
        "rebuild_single_s": final["s"] - guard - retries,
        "rebuild_extra_s": guard + retries,
        "rebuild_t_guard_s": guard,
        "rebuild_t_retries_s": retries,
        "rebuild_louvain_runs": final.get("louvain_runs", 1),
        "rebuild_attempts": final.get("attempts", 1),
        # si se quedo la vigente no se reindexa: ese costo de un solo louvain no incluye los indices
        "rebuild_chosen": final.get("chosen"),
    }


def collect(job_dir: Path) -> list:
    rows = []
    for folder in subfolders(job_dir):
        if not folder.name.startswith("n"):
            continue  # redes/
        for config, entry in load_runs(folder, with_rows=False).items():
            for rep in entry["reps"]:
                s, meta = rep["summary"], rep["meta"]
                final = s.get("final_rebuild") or {}
                rows.append({
                    "job": job_dir.name, "events": int(folder.name[1:]), "config": config, "rep": s["rep"],
                    "plan_seed": s["plan_seed"], "louvain_seed": s["louvain_seed"], "changes": s["changes"],
                    "networkx_changes": s["networkx_changes"],
                    "initial_nodes": s["initial_nodes"], "initial_edges": s["initial_edges"],
                    "mean_t_networkx_s": s["mean_t_networkx_s"], "mean_t_incremental_s": s["mean_t_incremental_s"],
                    "mean_t_graph_s": s["mean_t_graph_s"], "initial_build_s": s["initial_build_s"],
                    "mean_size": s.get("mean_size"),
                    # reconstruccion completa sobre la red ya modificada (--final-rebuild): grafo + louvain,
                    # mas reindexar y recalcular Q desde cero
                    "rebuild_s": final.get("s"), "rebuild_nodes": final.get("nodes"),
                    "rebuild_edges": final.get("edges"), "rebuild_t_build_s": final.get("t_build_s"),
                    "rebuild_t_louvain_s": final.get("t_louvain_s"),
                    "rebuild_t_index_q_s": final["t_index_s"] + final["t_q_s"] if final else None,
                    **split_rebuild(final),
                    "rebuild_guard": guard_label(meta),
                    "audit": meta.get("audit"),
                    "max_rss_mb": meta.get("max_rss_mb"),
                    "max_abs_q_diff": s["max_abs_q_diff"], "node": meta["node"], "cpu": meta["cpu"],
                    "cpu_affinity": " ".join(map(str, meta.get("cpu_affinity") or [])),
                    "commit": meta["commit"], "timing": meta["timing"],
                })
    return sorted(rows, key=lambda r: (r["events"], r["rep"]))


def _rebuild(group, key="rebuild_single_s") -> str:
    times = [r[key] for r in group if r[key] is not None]
    return f"{mean(times):>7.2f} ± {ci95(times):<5.2f}" if times else "-"


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    job_dir = job_dir_from_argv(argv, "d2")
    rows = collect(job_dir)
    if not rows:
        sys.exit(f"no hay *_meta.json en {job_dir}/n*/")
    out = Path(argv[1]) if len(argv) > 1 else RESULTS / "d2_escalamiento.csv"
    write_csv(out, rows)

    print(f"{job_dir} -> {out}  (commit {rows[0]['commit']}, {rows[0]['node']}, {rows[0]['cpu']})")
    if any(r["timing"] != "reported" for r in rows):
        print("AVISO: hay corridas sin TIMING=1; esos tiempos no sirven para el paper")
    warn_mixed_guard(rows)
    if any(r["audit"] is not False for r in rows):
        print("AVISO: hay corridas con auditoria (o sin el campo audit); el paper 1 mide sin ella")
    hdr = (f"{'eventos':>8} {'aristas':>9} {'reps':>4} {'Q completa ms':>17} {'Q incr us':>15} "
           f"{'grafo us':>15} {'veces':>7} {'Q medidas':>9} {'recons s':>15} {'extra regla s':>15} "
           f"{'louvain':>7} {'RAM GB':>7}")
    print(hdr)
    print("-" * len(hdr))
    groups = {}
    for row in rows:
        groups.setdefault(row["events"], []).append(row)
    for n, group in sorted(groups.items()):
        full = [r["mean_t_networkx_s"] * 1e3 for r in group]
        inc = [r["mean_t_incremental_s"] * 1e6 for r in group]
        graph = [r["mean_t_graph_s"] * 1e6 for r in group]
        print(f"{n:>8} {mean(r['initial_edges'] for r in group):>9.0f} {len(group):>4} "
              f"{mean(full):>9.2f} ± {ci95(full):<5.2f} {mean(inc):>7.1f} ± {ci95(inc):<5.1f} "
              f"{mean(graph):>7.0f} ± {ci95(graph):<5.0f} {mean(full) * 1e3 / mean(inc):>7.0f} "
              f"{group[0]['networkx_changes']:>4}/{group[0]['changes']} {_rebuild(group):>15} "
              f"{_rebuild(group, 'rebuild_extra_s'):>15} "
              f"{sum(r['rebuild_louvain_runs'] or 0 for r in group):>7} "
              f"{max((r['max_rss_mb'] or 0) for r in group) / 1024:>7.1f}")
    print("\n± = IC95 entre repeticiones. 'veces' = Q completa / Q incremental."
          "\n'Q medidas' = cambios en los que se midio la Q completa (muestra con los tamanos grandes)."
          "\n'recons s' = reconstruccion completa con un solo Louvain (grafo + Louvain, sin auditoria) al final"
          "\nde los cambios; 'extra regla s' = lo que agrega la regla de aceptacion (Q de la vigente y de cada"
          "\nintento, y los reintentos); 'louvain' = corridas de Louvain en esas reconstrucciones (suma);"
          "\n'RAM GB' = pico del proceso (maximo).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
