# uso:
#   poetry run python paper1_dinamica/run_dynamics.py --scenario deactivation --reps 10
#   poetry run python paper1_dinamica/run_dynamics.py --scenario deactivation --reps 10 --stress-threshold 1e9
#   poetry run python paper1_dinamica/run_dynamics.py --scenario mixed --changes 821 --reps 10
#   python3 paper1_dinamica/run_dynamics.py --scenario mixed --rep 3   (una sola repeticion, p. ej. una tarea de slurm)
#   python3 paper1_dinamica/run_dynamics.py --scenario mixed --stress-threshold 1e9 --rebuild-every 50   (periodica)
#   ... --no-rebuild-guard   (sin la regla de aceptacion: siempre se queda el primer louvain, como antes)
#
# la repeticion r usa la semilla seed*1000 + r para su secuencia de cambios y para louvain; las dos
# quedan en el meta.json. sin auditoria por defecto: en el paper 1 una reconstruccion es solo grafo +
# louvain (la auditoria es consistencia de politicas y va en el paper de devac); --audit la prende. con y sin reconstrucciones, la misma r aplica los mismos cambios.
# por cada corrida escribe <escenario>_<etiqueta>_rNN.json con una fila por cambio, y
# <escenario>_<etiqueta>_meta.json (o _rNN_meta.json con --rep) con parametros, entorno y resumen

import argparse
import contextlib
import copy
import hashlib
import io
import json
import random
import resource
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set

import networkx as nx

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

from devac.communities import CommunityDetector  # noqa: E402
from devac.evaluator import CommunityPolicyEvaluator  # noqa: E402
from devac.graph import GraphBuilder  # noqa: E402
from devac.loader import PolicyLoader  # noqa: E402
from devac.models import Policy  # noqa: E402
from devac.monitor import ModularityMonitor  # noqa: E402
from entorno import TIMING_NOT_REPORTED, environment  # noqa: E402

DIMS = ("subject", "asset", "space", "time", "action")
DEFAULT_CHANGES = {"deactivation": 1000, "mixed": 821}
MIXED_WEIGHTS = {"add": 0.25, "update": 0.25, "remove": 0.15, "deactivate": 0.2, "reactivate": 0.15}


class _QuietGraphBuilder(GraphBuilder):
    def export_graph(self, output_path: str, format: str = "gexf") -> None:
        pass  # el gexf de cada reconstruccion no hace falta aqui


# --- plan de cambios: depende solo de las politicas y de la semilla ---

# cambia un valor en cada regla de la politica, tomado de una regla de otra politica. Devuelve cuantas
# reglas cambiaron de rol (subject), para los resumenes de multirregla; no cambia el plan
def _with_value_from(policy: dict, donor: dict, rng: random.Random) -> int:
    role_changes = 0
    for event in policy["events"]:
        dim = rng.choice(DIMS)
        before = event[dim]["value"]
        event[dim]["value"] = copy.deepcopy(rng.choice(donor["events"])[dim]["value"])
        role_changes += dim == "subject" and event[dim]["value"] != before
    return role_changes


def build_plan(policies: List[dict], scenario: str, changes: int, seed: int) -> List[dict]:
    rng = random.Random(f"{seed}-plan")
    # contenido vigente de cada politica (de ahi salen las copias y los valores que se mezclan) y cuales
    # estan desactivadas; una desactivada conserva sus eventos, asi que reactivarla solo lleva su id
    current: Dict[str, dict] = {p["policy_id"]: p for p in copy.deepcopy(policies) if p["events"]}
    inactive: Set[str] = set()
    plan = []

    def active() -> List[str]:
        return sorted(set(current) - inactive)

    if scenario == "deactivation":
        if changes > len(current):
            raise SystemExit(f"solo hay {len(current)} políticas activas para {changes} desactivaciones")
        for pid in rng.sample(active(), changes):
            plan.append({"change": "deactivate", "policy_id": pid})
        return plan

    next_id = 1
    for _ in range(changes):
        kinds = [k for k in MIXED_WEIGHTS if k != "reactivate" or inactive]
        if len(active()) <= 1:
            kinds = [k for k in kinds if k in ("add", "reactivate")]  # nunca se queda sin politicas
        kind = rng.choices(kinds, [MIXED_WEIGHTS[k] for k in kinds])[0]

        if kind == "add":
            policy = copy.deepcopy(current[rng.choice(active())])
            role_changes = _with_value_from(policy, current[rng.choice(active())], rng)
            policy["policy_id"] = f"dyn-p{next_id:05d}"
            policy["description"] = "agregada por run_dynamics"
            for k, event in enumerate(policy["events"], start=1):
                event["event_id"] = f"dyn-p{next_id:05d}-e{k}"
            next_id += 1
            current[policy["policy_id"]] = policy
            plan.append({"change": kind, "policy": copy.deepcopy(policy), "role_changes": role_changes})
        elif kind == "update":
            pid = rng.choice(active())
            role_changes = _with_value_from(current[pid], current[rng.choice(active())], rng)
            plan.append({"change": kind, "policy": copy.deepcopy(current[pid]), "role_changes": role_changes})
        elif kind == "remove":
            pid = rng.choice(active())
            del current[pid]
            plan.append({"change": kind, "policy_id": pid})
        elif kind == "deactivate":
            pid = rng.choice(active())
            inactive.add(pid)
            plan.append({"change": kind, "policy_id": pid})
        else:
            pid = rng.choice(sorted(inactive))
            inactive.remove(pid)
            plan.append({"change": kind, "policy_id": pid})
    return plan


# reglas (eventos) que entran y salen de la red con el plan: con politicas de una regla es una por
# operacion; con varias, el bloque completo. update cuenta como salida de las reglas viejas y entrada de
# las nuevas. rules_role_changed: reglas a las que la mutacion de un alta o una actualizacion les cambio
# el rol (en un alta, respecto a la politica copiada; en una actualizacion, respecto a la version anterior)
def plan_rule_flow(policies: List[dict], plan: List[dict]) -> Dict[str, int]:
    size = {p["policy_id"]: len(p["events"]) for p in policies if p["events"]}
    flow = {"rules_in": 0, "rules_out": 0, "rules_role_changed": 0}
    for change in plan:
        kind = change["change"]
        if kind in ("add", "update"):
            pid = change["policy"]["policy_id"]
            n = len(change["policy"]["events"])
            if kind == "update":
                flow["rules_out"] += size[pid]
            flow["rules_in"] += n
            flow["rules_role_changed"] += change.get("role_changes", 0)
            size[pid] = n
        elif kind in ("remove", "deactivate"):
            flow["rules_out"] += size[change["policy_id"]]
        else:
            flow["rules_in"] += size[change["policy_id"]]
    return flow


# --scale-changes REF: los cambios (los de --changes o los de por defecto) estan pensados para REF
# politicas y se escalan al numero de politicas del conjunto. Sin la opcion no cambia nada.
def scaled_changes(changes: int, policies: List[dict], ref: Optional[int]) -> int:
    if not ref:
        return changes
    n = sum(1 for p in policies if p["events"])
    return max(1, round(changes * n / ref))


def apply_change(evaluator: CommunityPolicyEvaluator, change: dict) -> None:
    kind = change["change"]
    if kind == "add":
        evaluator.add_policy(Policy.model_validate(change["policy"]))
    elif kind == "update":
        evaluator.update_policy(Policy.model_validate(change["policy"]))
    elif kind == "remove":
        evaluator.remove_policy(change["policy_id"])
    elif kind == "deactivate":
        # conserva sus eventos; para el grafo y Q es lo mismo que borrarla
        evaluator.deactivate_policy(change["policy_id"])
    else:
        evaluator.activate_policy(change["policy_id"])


def rep_seed(seed: int, rep: int) -> int:
    return seed * 1000 + rep


# cambios (1..changes) en los que se calcula la Q completa: todos, ninguno (0) o n repartidos parejo
def networkx_changes(changes: int, sample: Optional[int]) -> Set[int]:
    if sample is None or sample >= changes:
        return set(range(1, changes + 1))
    return {1 + (k * changes) // sample for k in range(sample)}


# --- una corrida ---

AfterChange = Callable[[int, dict, ModularityMonitor], None]


def run_once(policies: List[dict], plan: List[dict], args, louvain_seed: int,
             after_change: Optional[AfterChange] = None) -> dict:
    loaded = [Policy.model_validate(p) for p in copy.deepcopy(policies)]
    builder = _QuietGraphBuilder()
    evaluator = CommunityPolicyEvaluator([], {})
    evaluator.run(loaded, {})
    monitor = ModularityMonitor(
        evaluator, builder, CommunityDetector(seed=louvain_seed),
        threshold=args.stress_threshold, similarity_threshold=args.similarity_threshold,
        audit_policies=args.audit, verify_modularity=True, **guard_kwargs(args),
    )

    rebuild_times, rebuild_phases = [], []
    current = {"change": 0}  # cambio en curso, para saber en cual cayo cada reconstruccion

    def timed_rebuild() -> bool:
        t0 = time.perf_counter()
        done = monitor.rebuild_now()
        rebuild_times.append(time.perf_counter() - t0)
        rebuild_phases.append({**monitor.last_rebuild_stats, "nodes": builder.graph.number_of_nodes(),
                               "edges": builder.graph.number_of_edges(), "change": current["change"]})
        return done

    monitor._trigger_rebuild = timed_rebuild  # en el mismo hilo, si no la corrida no se repite igual

    # asignaciones de una politica (alta o reactivacion) a una comunidad: cuantas no encontraron
    # ninguna con ganancia positiva y abrieron una comunidad nueva. Solo cuenta; no cambia la eleccion
    assign = {"assignments": 0, "new_community": 0}
    choose = evaluator.community_assigner

    def counted_assigner(policy):
        chosen = choose(policy)
        if policy.events:
            assign["assignments"] += 1
            assign["new_community"] += chosen is None
        return chosen

    evaluator.community_assigner = counted_assigner

    verify = networkx_changes(len(plan), getattr(args, "networkx_sample", None))
    every = getattr(args, "rebuild_every", None)
    final = None
    rows = []
    with contextlib.redirect_stdout(io.StringIO()):  # el evaluador imprime cada cambio
        timed_rebuild()  # build inicial
        for i, change in enumerate(plan, start=1):
            current["change"] = i
            monitor.verify_modularity = i in verify
            before = len(monitor.history)
            apply_change(evaluator, change)
            if len(monitor.history) != before + 1:
                raise RuntimeError(f"el cambio {i} ({change['change']}) no dejó exactamente una fila")
            # periodica: igual que la de estres, despues del cambio y con la fila ya escrita, asi que
            # q_incremental es la de antes de reconstruir en las dos reglas
            if every and i % every == 0:
                timed_rebuild()
            row = dict(monitor.history[-1])
            row["change"] = change["change"]
            stats = monitor.get_stats()
            row["rebuilds"] = stats["rebuilds"] - 1  # sin contar el build inicial
            # regla de aceptacion, acumulado hasta este cambio (el build inicial nunca cuenta)
            row["rebuilds_kept_current"] = stats["rebuilds_kept_current"]
            row["rebuilds_with_retry"] = stats["rebuilds_with_retry"]
            row["retries_total"] = stats["retries_total"]
            # que quedo, si en este cambio hubo reconstruccion: vigente o intento<k>
            row["rebuild_chosen"] = (rebuild_phases[-1]["chosen"] if rebuild_phases[-1]["change"] == i
                                     else None)
            row["nodes"] = builder.graph.number_of_nodes()
            row["edges"] = builder.graph.number_of_edges()
            rows.append(row)
            if after_change is not None:
                after_change(i, row, monitor)
        if getattr(args, "final_rebuild", False):
            # una reconstruccion mas sobre la red ya modificada, solo para medirla (D2); no cuenta en rebuilds
            current["change"] = None
            timed_rebuild()
            final = {"s": rebuild_times.pop(), **rebuild_phases.pop()}

    graph = builder.graph
    return {
        "rows": rows,
        "louvain_seed": louvain_seed,
        "initial_build_s": rebuild_times[0],
        "rebuild_s": rebuild_times[1:],
        "rebuild_phases": rebuild_phases,  # el primero es el build inicial
        "final_rebuild": final,
        "final_nodes": graph.number_of_nodes(),
        "final_edges": graph.number_of_edges(),
        "final_communities": len(evaluator.policies_by_community),
        "community_assignments": assign["assignments"],
        "new_community_assignments": assign["new_community"],
        **plan_rule_flow(policies, plan),
    }


# la regla de aceptacion de la reconstruccion, como la recibe ModularityMonitor
def guard_kwargs(args) -> dict:
    return {"rebuild_guard": getattr(args, "rebuild_guard", True),
            "rebuild_tolerance": getattr(args, "rebuild_tolerance", 0.10),
            "rebuild_retries": getattr(args, "rebuild_retries", 2)}


# lo que dejo la regla en las reconstrucciones (sin el build inicial ni la de --final-rebuild)
def guard_summary(phases: List[dict]) -> dict:
    kept = [ph for ph in phases if ph.get("chosen") == "vigente"]
    return {
        "rebuilds_kept_current": len(kept),
        "rebuilds_with_retry": sum(1 for ph in phases if ph.get("retries")),
        "retries_total": sum(ph.get("retries") or 0 for ph in phases),
        # se quedo la vigente sin que ningun intento fuera malo: todos dentro de la tolerancia, pero la
        # vigente con mayor Q
        "rebuilds_kept_current_no_bad": sum(1 for ph in kept if not ph.get("retries")),
        "louvain_runs": sum(ph.get("louvain_runs", 1) for ph in phases),
        "total_t_guard_s": sum(ph.get("t_guard_s", 0.0) for ph in phases),
        "total_t_retries_s": sum(ph.get("t_retries_s", 0.0) for ph in phases),
        "rebuild_log": [{key: ph.get(key) for key in ("change", "chosen", "q_current", "q_attempts", "seeds",
                                                       "attempts", "unassigned_nodes")} for ph in phases],
    }


def _mean(values: List[float]) -> Optional[float]:
    values = [v for v in values if v is not None]
    return statistics.fmean(values) if values else None


def summarize(run: dict) -> dict:
    rows = run["rows"]
    checked = [r for r in rows if r["q_networkx"] is not None]
    return {
        "louvain_seed": run["louvain_seed"],
        "changes": len(rows),
        "rebuilds": rows[-1]["rebuilds"] if rows else 0,
        **guard_summary(run["rebuild_phases"][1:]),
        "initial_chosen": run["rebuild_phases"][0].get("chosen"),
        "max_stress_q": max((r["stress_q"] for r in rows), default=0.0),
        "mean_q": _mean([r["q_incremental"] for r in rows]),
        "min_q": min((r["q_incremental"] for r in rows), default=None),
        "networkx_changes": len(checked),
        "max_abs_q_diff": max((abs(r["q_incremental"] - r["q_networkx"]) for r in checked), default=None),
        "mean_t_networkx_s": _mean([r["t_networkx_s"] for r in rows]),
        "mean_t_incremental_s": _mean([r["t_incremental_s"] for r in rows]),
        "mean_t_graph_s": _mean([r["t_graph_s"] for r in rows]),
        "initial_build_s": run["initial_build_s"],
        "mean_rebuild_s": _mean(run["rebuild_s"]),
        "total_rebuild_s": sum(run["rebuild_s"]),
        # costo de mantener la red entre reconstrucciones: grafo + Q incremental, sin la Q completa
        "total_update_s": sum(r["t_graph_s"] + r["t_incremental_s"] for r in rows),
        # tamano de los grafos reconstruidos (nodos + aristas), no depende de la maquina
        "rebuilt_size": sum(ph["nodes"] + ph["edges"] for ph in run["rebuild_phases"][1:]),
        "rebuild_sizes": [ph["nodes"] + ph["edges"] for ph in run["rebuild_phases"][1:]],
        # tamano medio del grafo despues de cada cambio; con los tiempos de D2 da el costo de los cambios
        "mean_size": _mean([r["nodes"] + r["edges"] for r in rows]),
        # segunda pasada: grafo sin excluidos + louvain sobre el; incluye el build inicial
        "mean_second_pass_s": _mean([ph["t_build_used_s"] + ph["t_louvain_used_s"] for ph in run["rebuild_phases"]]),
        "mean_rebuild_phases_s": {
            key: _mean([ph[key] for ph in run["rebuild_phases"]])
            for key in ("t_build_s", "t_louvain_s", "t_audit_s", "t_build_used_s", "t_louvain_used_s", "t_index_s",
                        "t_q_s", "t_guard_s", "t_retries_s")
        },
        "excluded_initial": run["rebuild_phases"][0]["excluded"],
        "initial_nodes": run["rebuild_phases"][0]["nodes"],
        "initial_edges": run["rebuild_phases"][0]["edges"],
        "final_nodes": run["final_nodes"],
        "final_edges": run["final_edges"],
        "final_communities": run["final_communities"],
        # bloques asignados a una comunidad (altas y reactivaciones) y cuantos abrieron una nueva
        "community_assignments": run.get("community_assignments"),
        "new_community_assignments": run.get("new_community_assignments"),
        # reglas que entraron y salieron de la red con el plan (update cuenta en las dos)
        "rules_in": run.get("rules_in"),
        "rules_out": run.get("rules_out"),
        "rules_role_changed": run.get("rules_role_changed"),
        # --final-rebuild: tiempo, fases y tamano de esa reconstruccion (None sin la opcion)
        "final_rebuild": run.get("final_rebuild"),
    }


GUARD_TOTALS = ("rebuilds", "rebuilds_kept_current", "rebuilds_with_retry", "retries_total",
                "rebuilds_kept_current_no_bad")


def guard_totals(summaries: List[dict]) -> dict:
    return {key: sum(s[key] for s in summaries) for key in GUARD_TOTALS}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Q completa vs Q incremental ante cambios de políticas")
    ap.add_argument("--policies", default="experiments/politicas_un_evento.json")
    ap.add_argument("--scenario", choices=sorted(DEFAULT_CHANGES), required=True,
                    help="deactivation = desactivaciones (deactivate_policy); mixed = altas, cambios, bajas, "
                         "desactivaciones y reactivaciones")
    ap.add_argument("--changes", type=int, help="por defecto 1000 (deactivation) u 821 (mixed)")
    ap.add_argument("--scale-changes", type=int, metavar="REF",
                    help="los cambios son para REF politicas: se escalan a las del conjunto "
                         "(p. ej. 2000 con ~500 politicas de varias reglas: 1000 -> ~250)")
    ap.add_argument("--stress-threshold", type=float, default=0.05,
                    help="un valor muy alto (p. ej. 1e9) da la corrida sin reconstrucciones")
    ap.add_argument("--rebuild-every", type=int,
                    help="reconstruye cada k cambios (regla periodica); con --stress-threshold 1e9 es la unica")
    ap.add_argument("--final-rebuild", action="store_true",
                    help="al terminar, mide una reconstruccion completa mas (no cuenta en rebuilds)")
    ap.add_argument("--similarity-threshold", type=float, default=0.3)
    ap.add_argument("--rebuild-tolerance", type=float, default=0.10,
                    help="regla de aceptacion: se reintenta louvain si su Q queda por debajo de "
                         "Q_actual - tolerancia * |Q_actual| (la eleccion final es siempre la de mayor Q)")
    ap.add_argument("--rebuild-retries", type=int, default=2, help="reintentos de louvain como maximo")
    ap.add_argument("--no-rebuild-guard", dest="rebuild_guard", action="store_false",
                    help="sin la regla de aceptacion: siempre se acepta el primer louvain (comportamiento anterior)")
    ap.add_argument("--audit", action=argparse.BooleanOptionalAction, default=False,
                    help="auditoria de politicas en cada reconstruccion (y segunda pasada de louvain si "
                         "excluye eventos); el paper 1 corre sin ella")
    ap.add_argument("--seed", type=int, default=1,
                    help="la repeticion r usa seed*1000 + r para sus cambios y para louvain")
    ap.add_argument("--reps", type=int, default=10, help="repeticiones")
    ap.add_argument("--rep", type=int, help="corre solo esa repeticion (mismas semillas que en una corrida "
                                            "completa) y escribe su propio _rNN_meta.json")
    ap.add_argument("--networkx-sample", type=int,
                    help="calcula la Q completa solo en n cambios repartidos parejo (0 = en ninguno); "
                         "por defecto en todos")
    ap.add_argument("--tag", help="por defecto rebuild o norebuild según el umbral, o every<k>")
    ap.add_argument("--out-dir", default="paper1_dinamica/resultados/crudo/local")
    return ap


def check_args(ap: argparse.ArgumentParser, args) -> None:
    if args.reps < 1:
        ap.error("--reps debe ser al menos 1")
    if args.rep is not None and args.rep < 1:
        ap.error("--rep debe ser al menos 1")
    if args.networkx_sample is not None and args.networkx_sample < 0:
        ap.error("--networkx-sample no puede ser negativo")
    if args.rebuild_every is not None and args.rebuild_every < 1:
        ap.error("--rebuild-every debe ser al menos 1")
    if args.rebuild_tolerance < 0:
        ap.error("--rebuild-tolerance no puede ser negativa")
    if args.rebuild_retries < 0:
        ap.error("--rebuild-retries no puede ser negativo")
    if args.scale_changes is not None and args.scale_changes < 1:
        ap.error("--scale-changes debe ser al menos 1")


def load_policies(path: str) -> List[dict]:
    return [p.model_dump() for p in PolicyLoader.from_file(str(ROOT / path))]


def plan_counts(plan: List[dict]) -> Dict[str, int]:
    return {k: sum(1 for c in plan if c["change"] == k) for k in sorted({c["change"] for c in plan})}


TIMING_COLUMNS = ["t_networkx_s", "t_real_s", "t_incremental_s", "t_graph_s"]


# lo comun a los meta.json de D1-D4: archivo de politicas, fechas y entorno
def base_meta(args, started: datetime, env: dict) -> dict:
    return {
        "policies_sha256": _sha256(ROOT / args.policies),
        # sin auditoria no hay excluidos ni segunda pasada: la reconstruccion es grafo + louvain
        "audit": args.audit,
        # regla de aceptacion de la reconstruccion
        "rebuild_guard": guard_kwargs(args),
        "started_utc": started.isoformat(timespec="seconds"),
        "finished_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        **env,
        "networkx": nx.__version__,
        "timing_columns": TIMING_COLUMNS,
        # pico de memoria del proceso (linux da kB); el cluster no tiene accounting, sacct no lo da
        "max_rss_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024,
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = parser()
    args = ap.parse_args(argv)
    check_args(ap, args)
    reps = [args.rep] if args.rep is not None else list(range(1, args.reps + 1))
    changes = args.changes or DEFAULT_CHANGES[args.scenario]
    tag = args.tag or (f"every{args.rebuild_every}" if args.rebuild_every
                       else "norebuild" if args.stress_threshold >= 1e6 else "rebuild")
    out_dir = ROOT / args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    policies = load_policies(args.policies)
    changes = scaled_changes(changes, policies, args.scale_changes)
    # flush: con la salida redirigida a un log, sin esto no se ve el avance hasta el final
    every = f", cada {args.rebuild_every} cambios" if args.rebuild_every else ""
    print(f"{args.scenario}: {changes} cambios, umbral {args.stress_threshold}{every}, repeticiones {reps}",
          flush=True)

    started = datetime.now(timezone.utc)
    env = environment()  # al arrancar: el commit con el que corre el codigo
    summaries, files = [], []
    for rep in reps:
        plan = build_plan(policies, args.scenario, changes, rep_seed(args.seed, rep))
        run = run_once(policies, plan, args, louvain_seed=rep_seed(args.seed, rep))
        path = out_dir / f"{args.scenario}_{tag}_r{rep:02d}.json"
        path.write_text(json.dumps(run["rows"], ensure_ascii=False), encoding="utf-8")
        s = {"rep": rep, "plan_seed": rep_seed(args.seed, rep), "plan_counts": plan_counts(plan), **summarize(run)}
        summaries.append(s)
        files.append(path.name)
        full = f"{s['mean_t_networkx_s'] * 1e3:.2f} ms" if s["mean_t_networkx_s"] is not None else "sin medir"
        diff = f"{s['max_abs_q_diff']:.1e}" if s["max_abs_q_diff"] is not None else "-"
        print(f"  r{rep:02d}: {s['rebuilds']} reconstrucciones ({s['rebuilds_kept_current']} con la vigente, "
              f"{s['rebuilds_with_retry']} con reintento), estrés máx {s['max_stress_q']:.4f}, "
              f"Q completa {full}, incremental {s['mean_t_incremental_s'] * 1e6:.1f} us, |dQ| máx {diff}", flush=True)

    sample = args.networkx_sample
    meta = {
        "script": "paper1_dinamica/run_dynamics.py",
        "argv": sys.argv[1:] if argv is None else argv,
        "params": {**vars(args), "changes": changes, "tag": tag,
                   "mixed_weights": MIXED_WEIGHTS if args.scenario == "mixed" else None},
        **base_meta(args, started, env),
        "plan_seeds": [s["plan_seed"] for s in summaries],
        "louvain_seeds": [s["louvain_seed"] for s in summaries],
        "rebuild_guard_totals": guard_totals(summaries),
        "networkx_sample": {
            "changes_measured": len(networkx_changes(changes, sample)),
            "note": ("Q completa en todos los cambios" if sample is None or sample >= changes else
                     f"Q completa solo en {len(networkx_changes(changes, sample))} de {changes} cambios, "
                     "repartidos parejo; en los demas q_networkx y t_networkx_s son null"),
        },
        "columns": {
            "q_incremental": "Q incremental (la que mueve el estrés); q_real es la misma. en un cambio que "
                             "reconstruye es la Q de antes de reconstruir",
            "q_networkx": "Q completa con networkx sobre el mismo grafo, solo para verificar (null si no se midio)",
            "t_networkx_s": "tiempo de la Q completa; t_real_s es el mismo",
            "t_incremental_s": "tiempo de actualizar L_c, D_c y m con los vecinos de los nodos que cambiaron",
            "t_graph_s": "tiempo de actualizar nodos y aristas; lo necesitan la Q completa y la incremental",
            "rebuilds": "reconstrucciones hechas hasta este cambio, inclusive (por estres o periodicas)",
            "rebuilds_kept_current, rebuilds_with_retry, retries_total": "regla de aceptacion, acumulado hasta "
                "este cambio: reconstrucciones que conservaron la particion vigente, reconstrucciones con "
                "reintento de louvain y reintentos en total",
            "rebuild_chosen": "si en este cambio hubo reconstruccion, que particion quedo: vigente o intento<k>",
            "change": "cambio aplicado: add, update, remove, deactivate o reactivate",
            "nodes, edges": "tamano del grafo despues del cambio",
        },
        "files": files,
        "replications": summaries,
    }
    if meta["timing"] == TIMING_NOT_REPORTED:
        meta["timing_note"] = "corrida sin TIMING=1: las columnas de tiempo se guardan pero no van al paper"
    # una sola repeticion: su meta va aparte y los resumen_dN.py los juntan
    suffix = f"_r{args.rep:02d}" if args.rep is not None else ""
    meta_path = out_dir / f"{args.scenario}_{tag}{suffix}_meta.json"
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Resultados en {out_dir}/ ({meta_path.name})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
