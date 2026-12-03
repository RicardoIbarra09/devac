#!/usr/bin/env python3
# junta las tareas de D1 multirregla en resultados/d1_multiregla.csv: las mismas columnas que
# d1_exactitud.csv mas las de los bloques (reglas que entraron y salieron, asignaciones a comunidad y
# cuantas abrieron una comunidad nueva)
#
# uso:
#   python3 paper1_dinamica/D1_multiregla/resumen_d1_multi.py            (job mas reciente de resultados/crudo/d1_multi)
#   python3 paper1_dinamica/D1_multiregla/resumen_d1_multi.py resultados/crudo/d1_multi/<JOB>

import csv
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent / "D1_exactitud"))

from datos import RESULTS, job_dir_from_argv, write_csv  # noqa: E402
from run_d1 import CSV_COLUMNS  # noqa: E402

BLOCK = ("policies_changed", "rules_in", "rules_out", "rules_role_changed", "community_assignments",
         "new_community_assignments")


def collect(job_dir: Path) -> list:
    rows = []
    for path in sorted(job_dir.rglob("*_r[0-9][0-9].csv")):
        meta = json.loads(path.with_name(path.stem + "_meta.json").read_text(encoding="utf-8"))
        s = meta["replications"][0]
        with open(path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                rows.append({"job": job_dir.name, **row, "policies_changed": s["changes"],
                             **{k: s.get(k) for k in BLOCK[1:]}, "commit": meta["commit"]})
    return rows


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    job_dir = job_dir_from_argv(argv, "d1_multi")
    rows = collect(job_dir)
    if not rows:
        sys.exit(f"no hay *_rNN.csv en {job_dir}")
    out = Path(argv[1]) if len(argv) > 1 else RESULTS / "d1_multiregla.csv"
    write_csv(out, rows)

    print(f"{job_dir} -> {out}  (commit {rows[0]['commit'][:7]})")
    hdr = (f"{'escenario':<13} {'reps':>4} {'operac.':>7} {'entran':>7} {'salen':>7} {'rol':>5} {'|Q inc - Q nx|':>15} "
           f"{'nodos dif':>9} {'aristas dif':>11} {'|dpeso|':>9} {'|Q - Q recons|':>15} {'asign.':>6} {'nuevas':>6}")
    print(hdr)
    print("-" * len(hdr))
    groups = {}
    for row in rows:
        groups.setdefault(row["scenario"], []).append(row)
    for scenario, group in sorted(groups.items()):
        def worst(key):
            return max(float(r[key]) for r in group)

        def avg(key):
            return sum(float(r[key]) for r in group) / len(group)
        print(f"{scenario:<13} {len(group):>4} {int(group[0]['changes']):>7} {avg('rules_in'):>7.0f} "
              f"{avg('rules_out'):>7.0f} {avg('rules_role_changed'):>5.0f} {worst('max_abs_q_incremental_vs_networkx'):>15.1e} "
              f"{sum(int(r['node_mismatches']) for r in group):>9} {sum(int(r['edge_mismatches']) for r in group):>11} "
              f"{worst('max_abs_weight_diff'):>9.1e} {worst('max_abs_q_vs_rebuilt_graph'):>15.1e} "
              f"{sum(int(r['community_assignments']) for r in group):>6} "
              f"{sum(int(r['new_community_assignments']) for r in group):>6}")
    print("\n'entran' y 'salen' = reglas por repeticion (promedio); 'rol' = reglas a las que un alta o una"
          "\nactualizacion les cambio el rol (promedio); 'asign.' = bloques asignados a una comunidad"
          "\n(altas y reactivaciones) y 'nuevas' = cuantos abrieron una comunidad nueva, sumados entre repeticiones")
    return 0


if __name__ == "__main__":
    sys.exit(main())
