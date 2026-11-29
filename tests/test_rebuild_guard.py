import copy
import random
import sys
from collections import defaultdict
from dataclasses import replace
from pathlib import Path

import networkx as nx
import pytest

from devac.communities import CommunityDetector
from devac.evaluator import CommunityPolicyEvaluator
from devac.graph import GraphBuilder
from devac.loader import PolicyLoader
from devac.monitor import ModularityMonitor
from tests.test_modularity_incremental import TOL, _evaluator_partition, _networkx_q, _snapshot

ROOT = Path(__file__).resolve().parents[1]
POLICIES = ROOT / "experiments/nimbuslab_policies.json"


# devuelve en orden las particiones que se le dan (nodo -> comunidad), sin correr louvain.
# cada intento pide su semilla con next_seed, asi se ve cuantas veces se llamo
class FakeDetector(CommunityDetector):
    def __init__(self, partitions):
        super().__init__()
        self.partitions = list(partitions)
        self.seeds_given = []
        self.calls = 0

    def next_seed(self):
        seed = 100 + len(self.seeds_given)
        self.seeds_given.append(seed)
        return seed

    def detect_communities(self, graph, seed=None):
        part = self.partitions[self.calls]
        self.calls += 1
        node_comm = {n: part[n] for n in graph}
        return node_comm, node_comm


def _louvain_partition(graph, seed=1):
    communities = nx.community.louvain_communities(graph, weight="weight", seed=seed)
    return {n: k for k, nodes in enumerate(communities) for n in nodes}


def _q(graph, part):
    groups = defaultdict(set)
    for n, c in part.items():
        groups[c].add(n)
    return nx.community.modularity(graph, list(groups.values()), weight="weight")


# mueve k nodos de la particion a otra comunidad (determinista)
def _perturbed(part, k, seed=0):
    rng = random.Random(seed)
    out = dict(part)
    comms = sorted(set(part.values()))
    for n in rng.sample(sorted(part), k):
        out[n] = rng.choice([c for c in comms if c != part[n]])
    return out


def _singletons(graph):
    return {n: i for i, n in enumerate(sorted(graph))}


def _policies():
    return copy.deepcopy(PolicyLoader.from_file(str(POLICIES)))


# evaluador con la particion vigente dada (nodo -> comunidad, una politica por evento en nimbuslab) y un
# monitor con el detector falso
def _setup(current, attempts, guard=True, tolerance=0.10, retries=2, audit=False):
    policies = _policies()
    builder = GraphBuilder()
    graph = builder.build_event_graph(policies, export=False)
    event_to_policy = {e.event_id: p.policy_id for p in policies for e in p.events}
    pbc = CommunityDetector().map_policies_to_communities(event_to_policy, current(graph), graph)
    evaluator = CommunityPolicyEvaluator([], {})
    evaluator.run(policies, pbc)
    detector = FakeDetector([a(graph) for a in attempts])
    monitor = ModularityMonitor(evaluator, builder, detector, threshold=1e9, audit_policies=audit,
                                rebuild_guard=guard, rebuild_tolerance=tolerance, rebuild_retries=retries)
    monitor._trigger_rebuild = monitor.rebuild_now
    return evaluator, builder, monitor, detector, graph


# lo mismo que D1 tras cualquier reconstruccion: Q incremental igual a networkx y grafo igual a un
# build completo (con pesos recalculados, no congelados); el estres vuelve a 0
def _check_after_rebuild(evaluator, builder, monitor):
    expected = _networkx_q(builder.graph, _evaluator_partition(evaluator, builder.graph))
    assert abs(monitor.q - expected) < TOL
    assert abs(monitor._compute_modularity(builder.graph) - monitor.q) < TOL
    used = [p.model_copy(update={"events": [e for e in p.events if e.event_id not in evaluator.excluded]})
            for p in copy.deepcopy([p for p in evaluator.policies.values() if p.active])]
    ref = GraphBuilder()
    ref.build_event_graph(used, similarity_threshold=builder.similarity_threshold, export=False)
    assert _snapshot(builder.graph) == _snapshot(ref.graph)
    assert builder.weights == ref.weights
    assert monitor.get_stats()["stress"] == 0.0
    assert evaluator.validate_integrity() == []


def _good(graph):
    return _louvain_partition(graph)


def _bad(graph):
    return _singletons(graph)


def test_intento_malo_y_luego_bueno(capsys):
    current = lambda g: _perturbed(_good(g), 3)  # noqa: E731
    evaluator, builder, monitor, detector, graph = _setup(current, [_bad, _good])
    assert _q(graph, _bad(graph)) < 0.9 * _q(graph, current(graph))  # el primero si es malo
    monitor.rebuild_now()
    stats = monitor.last_rebuild_stats
    assert stats["attempts"] == 2 and stats["retries"] == 1 and stats["chosen"] == "intento2"
    assert stats["seeds"] == [100, 101] and detector.calls == 2
    assert stats["q_attempts"][1] == pytest.approx(_q(graph, _good(graph)), abs=1e-12)
    assert monitor.q == pytest.approx(_q(graph, _good(graph)), abs=1e-12)
    s = monitor.get_stats()
    assert (s["rebuilds_kept_current"], s["rebuilds_with_retry"], s["retries_total"]) == (0, 1, 1)
    assert s["last_rebuild"]["chosen"] == "intento2"
    _check_after_rebuild(evaluator, builder, monitor)
    capsys.readouterr()


# todos malos: queda la vigente, pero el estado de Q se recalcula sobre el grafo nuevo. antes de
# reconstruir se desactivan politicas, asi el grafo nuevo tiene otros pesos que el incremental
def test_todos_malos_queda_la_vigente(capsys):
    evaluator, builder, monitor, detector, graph = _setup(_good, [_bad, _bad, _bad])
    for pid in sorted(evaluator.policies)[:6]:
        evaluator.deactivate_policy(pid)
    weights_before = dict(builder.weights)
    communities_before = dict(evaluator.policy_community)
    state_before = evaluator._state
    assert monitor.get_stats()["stress"] > 0

    monitor.rebuild_now()
    stats = monitor.last_rebuild_stats
    assert stats["attempts"] == 3 and stats["retries"] == 2 and stats["chosen"] == "vigente"
    assert detector.calls == 3 and stats["seeds"] == [100, 101, 102]
    assert evaluator._state is state_before  # ni comunidades ni indices cambian
    assert evaluator.policy_community == communities_before
    assert builder.weights != weights_before  # la reconstruccion recalculo los pesos
    assert stats["q_chosen"] == pytest.approx(stats["q_current"], abs=1e-12)
    s = monitor.get_stats()
    assert (s["rebuilds_kept_current"], s["rebuilds_with_retry"], s["retries_total"]) == (1, 1, 2)
    _check_after_rebuild(evaluator, builder, monitor)
    capsys.readouterr()


def test_intento_dentro_de_tolerancia_pero_peor_queda_la_vigente(capsys):
    worse = lambda g: _perturbed(_good(g), 2)  # noqa: E731
    evaluator, builder, monitor, detector, graph = _setup(_good, [worse, _good, _good])
    q_cur, q_worse = _q(graph, _good(graph)), _q(graph, worse(graph))
    assert 0.9 * q_cur <= q_worse < q_cur
    state_before = evaluator._state
    monitor.rebuild_now()
    stats = monitor.last_rebuild_stats
    assert stats["attempts"] == 1 and stats["retries"] == 0 and stats["chosen"] == "vigente"
    assert detector.calls == 1
    assert evaluator._state is state_before
    s = monitor.get_stats()
    assert (s["rebuilds_kept_current"], s["rebuilds_with_retry"], s["retries_total"]) == (1, 0, 0)
    _check_after_rebuild(evaluator, builder, monitor)
    capsys.readouterr()


def test_intento_con_mayor_q_que_la_vigente(capsys):
    current = lambda g: _perturbed(_good(g), 2)  # noqa: E731
    evaluator, builder, monitor, detector, graph = _setup(current, [_good])
    monitor.rebuild_now()
    stats = monitor.last_rebuild_stats
    assert stats["q_attempts"][0] > stats["q_current"]
    assert stats["attempts"] == 1 and stats["chosen"] == "intento1"
    assert monitor.q == pytest.approx(_q(graph, _good(graph)), abs=1e-12)
    _check_after_rebuild(evaluator, builder, monitor)
    capsys.readouterr()


def _all_in_one(graph):
    return {n: 0 for n in graph}


# Q_actual negativa (todos solos) o cero (todos juntos): una particion igual no se rechaza (no hay
# reintento) y en el empate queda la vigente; una mejor si queda
@pytest.mark.parametrize("current", [_singletons, _all_in_one])
def test_q_actual_negativa_o_cero(current, capsys):
    evaluator, builder, monitor, detector, graph = _setup(current, [current])
    q_cur = _q(graph, current(graph))
    assert q_cur < 0 if current is _singletons else q_cur == pytest.approx(0.0, abs=1e-12)
    monitor.rebuild_now()
    stats = monitor.last_rebuild_stats
    assert stats["attempts"] == 1 and stats["chosen"] == "vigente"
    _check_after_rebuild(evaluator, builder, monitor)

    evaluator, builder, monitor, detector, graph = _setup(current, [_good])
    monitor.rebuild_now()
    stats = monitor.last_rebuild_stats
    assert stats["attempts"] == 1 and stats["chosen"] == "intento1"
    _check_after_rebuild(evaluator, builder, monitor)
    capsys.readouterr()


def test_is_bad_con_q_actual_no_positiva():
    monitor = ModularityMonitor.__new__(ModularityMonitor)
    monitor.rebuild_tolerance = 0.10
    for q_cur in (-0.3, -1e-9, 0.0):
        assert not monitor._is_bad(q_cur, q_cur)  # igual
        assert not monitor._is_bad(q_cur + 0.05, q_cur)  # mejor
    assert monitor._is_bad(-0.34, -0.3)  # peor que -0.3 - 0.03
    assert not monitor._is_bad(-0.32, -0.3)
    assert monitor._is_bad(-1e-6, 0.0)
    assert monitor._is_bad(0.17, 0.2) and not monitor._is_bad(0.19, 0.2)


# sin la regla: el primer louvain se acepta siempre, con una sola semilla por reconstruccion, aunque
# sea malo
def test_sin_regla_acepta_el_primero(capsys):
    evaluator, builder, monitor, detector, graph = _setup(_good, [_bad, _good], guard=False)
    monitor.rebuild_now()
    stats = monitor.last_rebuild_stats
    assert detector.calls == 1 and stats["seeds"] == [100] and stats["chosen"] == "intento1"
    assert stats["q_current"] is None and stats["t_guard_s"] == 0.0
    assert monitor.q == pytest.approx(_q(graph, _bad(graph)), abs=1e-12)
    s = monitor.get_stats()
    assert (s["rebuilds_kept_current"], s["rebuilds_with_retry"], s["retries_total"]) == (0, 0, 0)
    _check_after_rebuild(evaluator, builder, monitor)
    capsys.readouterr()


# sin la regla, con louvain de verdad: la particion es la del camino anterior (louvain con la siguiente
# semilla del detector y el mapeo a politicas), reconstruccion tras reconstruccion
def test_sin_regla_igual_que_el_camino_anterior(capsys):
    policies = _policies()
    builder = GraphBuilder()
    evaluator = CommunityPolicyEvaluator([], {})
    evaluator.run(policies, {})
    monitor = ModularityMonitor(evaluator, builder, CommunityDetector(seed=7), threshold=1e9,
                                audit_policies=False, rebuild_guard=False)
    twin = CommunityDetector(seed=7)
    rng = random.Random(3)
    for k in range(4):
        monitor.rebuild_now()
        active = [p for p in evaluator.policies.values() if p.active]
        graph = GraphBuilder().build_event_graph(copy.deepcopy(active), export=False)
        _, e2c = twin.detect_communities(graph, seed=twin.next_seed())
        e2p = {e.event_id: p.policy_id for p in active for e in p.events}
        expected = twin.map_policies_to_communities(e2p, e2c, graph)
        assert {c: sorted(p) for c, p in evaluator.policies_by_community.items()} == \
               {c: sorted(p) for c, p in expected.items()}, k
        assert monitor.last_rebuild_stats["chosen"] == ("inicial" if k == 0 else "intento1")
        for pid in rng.sample(sorted(p.policy_id for p in active), 3):
            evaluator.deactivate_policy(pid)
    capsys.readouterr()


# el build inicial no tiene vigente: se acepta el primer louvain, aunque sea malo, y queda como "inicial"
def test_build_inicial_sin_regla(capsys):
    policies = _policies()
    builder = GraphBuilder()
    graph = GraphBuilder().build_event_graph(copy.deepcopy(policies), export=False)
    evaluator = CommunityPolicyEvaluator([], {})
    evaluator.run(policies, {})
    detector = FakeDetector([_bad(graph)])
    monitor = ModularityMonitor(evaluator, builder, detector, threshold=1e9, audit_policies=False)
    monitor.rebuild_now()
    stats = monitor.last_rebuild_stats
    assert stats["chosen"] == "inicial" and stats["attempts"] == 1 and stats["q_current"] is None
    assert monitor.get_stats()["rebuilds_kept_current"] == 0
    _check_after_rebuild(evaluator, builder, monitor)
    capsys.readouterr()


# un nodo sin comunidad en la vigente va en una comunidad propia (una por politica) para Q_actual, y si
# queda la vigente, la politica se queda en esa comunidad nueva
def test_nodo_sin_comunidad_en_la_vigente(capsys):
    evaluator, builder, monitor, detector, graph = _setup(_good, [_bad, _bad, _bad])
    pid = sorted(evaluator.policies)[4]
    # a mano: la politica sale de su comunidad sin pasar por el monitor (el caso raro)
    st = evaluator._state
    comm = evaluator.policy_community[pid]
    evaluator._state = evaluator._rebuild_all_indices(replace(
        st,
        policies_by_community={c: [p for p in pids if p != pid] for c, pids in st.policies_by_community.items()},
        policy_community={p: c for p, c in st.policy_community.items() if p != pid},
    ))
    assert comm not in evaluator.policies_by_community or pid not in evaluator.policies_by_community[comm]
    monitor.rebuild_now()
    stats = monitor.last_rebuild_stats
    assert stats["unassigned_nodes"] == len(evaluator.policies[pid].events)
    assert stats["unassigned_policies"] == 1
    assert stats["chosen"] == "vigente"
    assert evaluator.policies_by_community[evaluator.policy_community[pid]] == [pid]
    _check_after_rebuild(evaluator, builder, monitor)
    capsys.readouterr()


# con louvain de verdad y cambios al azar: tras cada reconstruccion (aceptada o no) Q y grafo cuadran.
# con auditoria la vigente tambien se audita
@pytest.mark.parametrize("audit", [False, True])
@pytest.mark.parametrize("seed", [1, 2])
def test_reconstrucciones_reales_cuadran(seed, audit, capsys):
    policies = _policies()
    builder = GraphBuilder()
    evaluator = CommunityPolicyEvaluator([], {})
    evaluator.run(policies, {})
    monitor = ModularityMonitor(evaluator, builder, CommunityDetector(seed=seed), threshold=1e9,
                                audit_policies=audit)
    monitor.rebuild_now()
    rng = random.Random(seed)
    originals = {pid: copy.deepcopy(p) for pid, p in evaluator.policies.items()}
    inactive = set()
    chosen = []
    for step in range(60):
        if inactive and rng.random() < 0.4:
            pid = rng.choice(sorted(inactive))
            inactive.discard(pid)
            evaluator.activate_policy(pid)
        else:
            pid = rng.choice(sorted(set(originals) - inactive))
            inactive.add(pid)
            evaluator.deactivate_policy(pid)
        if step % 6 == 5:
            monitor.rebuild_now()
            chosen.append(monitor.last_rebuild_stats["chosen"])
            _check_after_rebuild(evaluator, builder, monitor)
    s = monitor.get_stats()
    assert s["rebuilds_kept_current"] == chosen.count("vigente")
    assert s["retries_total"] >= s["rebuilds_with_retry"]
    capsys.readouterr()


# caso real de D5 (paper1_dinamica): politicas_un_evento, desactivacion, --rebuild-every 50, --seed 1,
# --rep 6. sin la regla, la reconstruccion #14 (en el cambio 700) da 28 comunidades y Q = 0.066 en el
# cambio siguiente; con la regla se queda >= 0.2. depende de la implementacion de louvain y de su
# generador, por eso solo corre con networkx 3.7
@pytest.mark.slow
def test_caso_real_d5_rep6(capsys):
    print(f"networkx {nx.__version__}")
    if nx.__version__ != "3.7":
        pytest.skip(f"necesita networkx 3.7 (hay {nx.__version__})")
    sys.path.insert(0, str(ROOT / "paper1_dinamica"))
    import run_dynamics as rd

    args = rd.parser().parse_args(["--policies", "experiments/politicas_un_evento.json", "--scenario",
                                   "deactivation", "--stress-threshold", "1e9", "--rebuild-every", "50",
                                   "--networkx-sample", "0", "--seed", "1", "--rep", "6"])
    policies = rd.load_policies(args.policies)
    # el plan de 1,000 desactivaciones, cortado: con changes=701 el muestreo daria otro orden
    plan = rd.build_plan(policies, "deactivation", 1000, rd.rep_seed(1, 6))[:701]
    run = rd.run_once(policies, plan, args, louvain_seed=rd.rep_seed(1, 6))
    rows = run["rows"]
    assert rows[699]["rebuilds"] == 14  # la #14 cae en el cambio 700
    # la fila 700 trae la Q de antes de reconstruir; la de la #14 se ve justo despues y en sus estadisticas
    assert run["rebuild_phases"][14]["change"] == 700
    assert run["rebuild_phases"][14]["q_chosen"] >= 0.2
    assert rows[700]["q_incremental"] >= 0.2
    capsys.readouterr()
