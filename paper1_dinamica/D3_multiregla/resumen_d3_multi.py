#!/usr/bin/env python3
# junta las repeticiones de D3 multirregla en resultados/d3_multiregla.csv: las mismas columnas que
# d3_dinamica.csv mas las de los bloques, y muestra Q media +- IC95, reconstrucciones por repeticion,
# cuantas conservaron la particion vigente y las reglas que entraron y salieron (para comparar con D3)
#
# uso:
#   python3 paper1_dinamica/D3_multiregla/resumen_d3_multi.py            (job mas reciente de resultados/crudo/d3_multi)
#   python3 paper1_dinamica/D3_multiregla/resumen_d3_multi.py resultados/crudo/d3_multi/<JOB>

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent / "D3_dinamica"))

from datos import RESULTS, ci95, job_dir_from_argv, load_runs, mean, subfolders, total, write_csv  # noqa: E402
import resumen_d3  # noqa: E402

BLOCK = ("rules_in", "rules_out", "rules_role_changed", "community_assignments", "new_community_assignments")


def collect(job_dir: Path) -> list:
    rows = resumen_d3.collect(job_dir)
    extra = {}
    for folder in subfolders(job_dir):
        for config, entry in load_runs(folder, with_rows=False).items():
            for rep in entry["reps"]:
                s = rep["summary"]
                extra[(folder.name, config, s["rep"])] = {k: s.get(k) for k in BLOCK}
    for row in rows:
        row.update(extra[(row["dataset"], row["config"], row["rep"])])
    return rows


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    job_dir = job_dir_from_argv(argv, "d3_multi")
    rows = collect(job_dir)
    if not rows:
        sys.exit(f"no hay *_meta.json en {job_dir}")
    out = Path(argv[1]) if len(argv) > 1 else RESULTS / "d3_multiregla.csv"
    write_csv(out, rows)

    print(f"{job_dir} -> {out}  (commit {rows[0]['commit'][:7]}, {rows[0]['rebuild_guard']})")
    hdr = (f"{'configuracion':<24} {'reps':>4} {'operac.':>7} {'entran':>7} {'salen':>7} {'rol':>5} {'umbral':>7} "
           f"{'recons/rep':>10} {'vigente':>7} {'Q media':>8} {'IC95':>7} {'asign.':>6} {'nuevas':>6} {'|dQ| max':>9}")
    print(hdr)
    print("-" * len(hdr))
    groups = {}
    for row in rows:
        groups.setdefault(row["config"], []).append(row)
    for config, group in sorted(groups.items()):
        diffs = [r["max_abs_q_diff"] for r in group if r["max_abs_q_diff"] is not None]
        qs = [r["mean_q"] for r in group]
        print(f"{config:<24} {len(group):>4} {group[0]['changes']:>7} {mean(r['rules_in'] for r in group):>7.0f} "
              f"{mean(r['rules_out'] for r in group):>7.0f} {mean(r['rules_role_changed'] for r in group):>5.0f} "
              f"{group[0]['stress_threshold']:>7g} "
              f"{mean(r['rebuilds'] for r in group):>10.1f} {total(group, 'rebuilds_kept_current'):>7} "
              f"{mean(qs):>8.4f} {ci95(qs):>7.4f} {sum(r['community_assignments'] for r in group):>6} "
              f"{sum(r['new_community_assignments'] for r in group):>6} {max(diffs, default=float('nan')):>9.1e}")
    print("\n'entran' y 'salen' = reglas por repeticion (promedio); en D3 con una regla por politica son ~534 y"
          "\n~495 en mixed y 0 y 1,000 en deactivation. 'rol' = reglas a las que un alta o una actualizacion les"
          "\ncambio el rol (promedio por repeticion). 'vigente' = reconstrucciones que conservaron la particion"
          "\nvigente (suma); 'asign.' = bloques asignados a una comunidad (altas y reactivaciones) y 'nuevas' ="
          "\ncuantos abrieron una comunidad nueva (sumas). Los tiempos no se reportan (nodos compartidos, TIMING=0)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
