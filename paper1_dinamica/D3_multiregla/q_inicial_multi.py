#!/usr/bin/env python3
# Q inicial de las politicas de varias reglas, para citarla en el texto. Para cada agrupacion de las
# mismas 2,000 reglas de W4-U (una regla por politica = W4-U original, agrupadas por rol, agrupadas al
# azar) y cada semilla de Louvain de D3 (1001 a 1010):
#   q_politica:      Q del build inicial de DEvAC, donde cada politica queda completa en una comunidad
#                    (la Q de la que arrancan D1 y D3)
#   q_louvain_reglas: Q de la particion de Louvain sobre las reglas, sin la restriccion de politica
#                    (la red es la misma en las tres agrupaciones; solo cambia el orden de los nodos, y con
#                    eso Louvain da valores un poco distintos)
# La agrupacion al azar se genera en memoria con gen_multiregla.py --agrupar azar (semilla 1); no se
# corre D1 ni D3 con ella.
#
# uso (desde la raiz del repo, con el entorno activado):
#   PYTHONHASHSEED=0 python3 paper1_dinamica/D3_multiregla/q_inicial_multi.py
#   -> paper1_dinamica/resultados/multiregla_q_inicial.csv

import contextlib
import copy
import io
import json
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import networkx as nx  # noqa: E402

import run_dynamics as rd  # noqa: E402
from datos import RESULTS, write_csv  # noqa: E402
from gen_multiregla import group  # noqa: E402
from devac import Policy  # noqa: E402
from devac.communities import CommunityDetector  # noqa: E402
from devac.evaluator import CommunityPolicyEvaluator  # noqa: E402
from devac.monitor import ModularityMonitor  # noqa: E402

SEEDS = range(1001, 1011)
W4U = "experiments/politicas_w4u_n2000_s1.json"
MULTI = "experiments/politicas_w4u_multi_n2000_s1.json"


def initial_q(policies, seed):
    loaded = [Policy.model_validate(p) for p in copy.deepcopy(policies)]
    builder = rd._QuietGraphBuilder()
    evaluator = CommunityPolicyEvaluator([], {})
    evaluator.run(loaded, {})
    monitor = ModularityMonitor(evaluator, builder, CommunityDetector(seed=seed), threshold=1e9,
                                similarity_threshold=0.3, audit_policies=False, verify_modularity=False,
                                rebuild_guard=True, rebuild_tolerance=0.10, rebuild_retries=2)
    monitor.rebuild_now()
    graph = builder.graph
    q_policy = monitor._compute_modularity(graph)
    communities = nx.community.louvain_communities(graph, weight="weight", resolution=1, seed=seed)
    q_rules = nx.community.modularity(graph, communities, weight="weight")
    return {"q_politica": q_policy, "q_louvain_reglas": q_rules,
            "comunidades_politica": len(evaluator.policies_by_community), "comunidades_louvain": len(communities),
            "nodos": graph.number_of_nodes(), "aristas": graph.number_of_edges()}


def main() -> int:
    w4u = json.loads((rd.ROOT / W4U).read_text(encoding="utf-8"))
    sets = [("una regla (W4-U)", W4U, rd.load_policies(W4U)),
            ("por rol", MULTI, rd.load_policies(MULTI)),
            ("al azar", "gen_multiregla.py --agrupar azar --seed 1 (en memoria)", group(w4u, 1, "azar"))]
    rows = []
    for label, source, policies in sets:
        for seed in SEEDS:
            with contextlib.redirect_stdout(io.StringIO()):
                r = initial_q(policies, seed)
            rows.append({"agrupacion": label, "conjunto": source, "politicas": len(policies),
                         "louvain_seed": seed, **r})
    out = RESULTS / "multiregla_q_inicial.csv"
    write_csv(out, rows)
    print(f"-> {out}")
    print(f"{'agrupacion':<18} {'politicas':>9} {'Q politica (media, min-max)':>30} {'Q Louvain reglas (media, min-max)':>36}")
    for label, _, policies in sets:
        g = [r for r in rows if r["agrupacion"] == label]
        qp, ql = [r["q_politica"] for r in g], [r["q_louvain_reglas"] for r in g]
        print(f"{label:<18} {len(policies):>9} {statistics.fmean(qp):>12.4f} ({min(qp):.4f}-{max(qp):.4f}) "
              f"{statistics.fmean(ql):>18.4f} ({min(ql):.4f}-{max(ql):.4f})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
