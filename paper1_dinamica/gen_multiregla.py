#!/usr/bin/env python3
# gen_multiregla.py -- conjunto de politicas de VARIAS reglas para D1 y D3 multirregla.
#
# Toma las mismas 2,000 reglas de W4-U (experiments/politicas_w4u_n2000_s1.json, que es gen_w4.py con
# --n 2000 --seed 1) y las agrupa en politicas de k reglas, con k uniforme en {3, 4, 5}. Asi la
# distribucion de atributos es exactamente la de W4-U y la red inicial es la misma (un nodo por regla);
# lo unico que cambia es que las operaciones mueven bloques de reglas en vez de una sola.
# Las reglas allow y deny se agrupan por separado, para que cada regla conserve su efecto.
#
# --agrupar rol (por defecto): las reglas de una politica comparten el rol, como los permisos de un rol
#     (rol_4 puede leer recurso_65 y escribir recurso_12...). Es lo realista y conserva la Q inicial.
# --agrupar azar: reglas sin relacion entre si. Como la comunidad es de la politica completa, sus reglas
#     quedan en una misma comunidad aunque no se parezcan y la Q inicial cae a ~0.05; solo como caso extremo.
#
# uso (desde la raiz del repo):
#   python3 paper1_dinamica/gen_multiregla.py
#   python3 paper1_dinamica/gen_multiregla.py --seed 1 --out experiments/politicas_w4u_multi_n2000_s1.json

import argparse
import json
import random
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FIELDS = [("subject", "rol"), ("asset", "recurso"), ("space", "ubicacion"),
          ("time", "rango_horario"), ("action", "accion")]
SIZES = (3, 4, 5)


def block_sizes(n: int, rng: random.Random):
    """tamanos k en {3,4,5} que suman n (n >= 3); al final se ajusta para no dejar 1 o 2 reglas sueltas"""
    sizes = []
    while n:
        if n in SIZES:
            k = n
        elif n in (6, 7):
            k = 3
        else:
            k = rng.choice(SIZES)
        sizes.append(k)
        n -= k
    return sizes


def _role(ev) -> str:
    return json.dumps(ev["subject"]["value"], sort_keys=True)


def group(policies, seed: int, by: str = "rol"):
    rng = random.Random(f"{seed}-multiregla")
    pools = {}
    for p in policies:
        for ev in p["events"]:
            key = (p["effect"], _role(ev) if by == "rol" else "")
            pools.setdefault(key, []).append({k: v for k, v in ev.items() if k != "event_id"})
    out, loose = [], []
    for (effect, _), pool in sorted(pools.items()):
        rng.shuffle(pool)
        if len(pool) < min(SIZES):
            loose += [(effect, ev) for ev in pool]  # un rol con 1 o 2 reglas: se suman a otra politica
            continue
        start = 0
        for k in block_sizes(len(pool), rng):
            out.append({"effect": effect, "events": pool[start:start + k]})
            start += k
    for effect, ev in loose:
        target = min((p for p in out if p["effect"] == effect), key=lambda p: len(p["events"]))
        target["events"].append(ev)
    rng.shuffle(out)
    for i, p in enumerate(out, start=1):
        pid = f"w4m-{i:06d}"
        p["policy_id"] = pid
        p["description"] = f"W4 multirregla {p['effect']} ({len(p['events'])} reglas)"
        p["events"] = [{"event_id": f"{pid}-e{j}", **ev} for j, ev in enumerate(p["events"], start=1)]
    return [{"policy_id": p["policy_id"], "description": p["description"], "events": p["events"],
             "effect": p["effect"]} for p in out]


def _key(v):
    return json.dumps(v, sort_keys=True)


def report(policies, label: str) -> dict:
    from devac import Policy
    from devac.graph import GraphBuilder
    events = [ev for p in policies for ev in p["events"]]
    combos = Counter(tuple(_key(ev[f]["value"]) for f, _ in FIELDS) for ev in events)
    loaded = [Policy.model_validate(p) for p in policies]
    gb = GraphBuilder()
    gb.build_event_graph(loaded, similarity_threshold=0.3, export=False)
    info = {
        "conjunto": label,
        "politicas": len(policies),
        "reglas": len(events),
        "reglas_por_politica": dict(sorted(Counter(len(p["events"]) for p in policies).items())),
        "deny": sum(p["effect"] == "deny" for p in policies),
        "reglas_distintas": len(combos),
        "valores_distintos": {attr: len({_key(ev[f]["value"]) for ev in events}) for f, attr in FIELDS},
        "reglas_con_valor_compuesto": sum(any(isinstance(ev[f]["value"], (dict, list)) for f, _ in FIELDS)
                                          for ev in events),
        "nodos_iniciales": gb.graph.number_of_nodes(),
        "aristas_iniciales": gb.graph.number_of_edges(),
    }
    return info


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="politicas W4-U de 3 a 5 reglas")
    ap.add_argument("--source", default="experiments/politicas_w4u_n2000_s1.json")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out", default="experiments/politicas_w4u_multi_n2000_s1.json")
    ap.add_argument("--agrupar", choices=("rol", "azar"), default="rol",
                    help="rol: las reglas de una politica comparten el rol (por defecto); azar: sin relacion")
    ap.add_argument("--no-report", action="store_true", help="no construye la red para el reporte")
    a = ap.parse_args(argv)
    src = json.loads((ROOT / a.source).read_text(encoding="utf-8"))
    out = group(src, a.seed, a.agrupar)
    (ROOT / a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{a.out}: {len(out)} politicas, {sum(len(p['events']) for p in out)} reglas "
          f"(agrupadas por {a.agrupar}, semilla {a.seed})")
    if not a.no_report:
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            rows = [report(src, Path(a.source).stem), report(out, Path(a.out).stem)]
        for r in rows:
            print(json.dumps(r, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
