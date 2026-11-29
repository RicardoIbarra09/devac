import asyncio
import logging
import math
import threading
import time
from typing import Dict, List, Optional

import networkx as nx
from networkx.algorithms.community import modularity

from devac.events import DomainEvent
from devac.evaluator import CommunityPolicyEvaluator
from devac.graph import GraphBuilder
from devac.communities import CommunityDetector, best_scored_community
from devac.audit import audit_and_mitigate, order_by_priority
from devac.modularity import IncrementalModularity
from devac.models import Policy

log = logging.getLogger(__name__)

# lo que get_stats() repite de la ultima reconstruccion: la regla de aceptacion
GUARD_STATS = ("q_current", "q_attempts", "seeds", "attempts", "retries", "chosen", "unassigned_nodes",
               "unassigned_policies")


class ModularityMonitor:
    def __init__(
        self,
        evaluator: CommunityPolicyEvaluator,
        graph_builder: GraphBuilder,
        community_detector: CommunityDetector,
        threshold: float = 0.5,
        similarity_threshold: float = 0.3,
        audit_policies: bool = True,
        conflict_priority: str = "deny",
        verify_modularity: bool = False,
        rebuild_guard: bool = True,
        rebuild_tolerance: float = 0.10,
        rebuild_retries: int = 2,
    ):
        self.evaluator            = evaluator
        self.graph_builder        = graph_builder
        self.community_detector   = community_detector
        self.threshold            = threshold
        self.similarity_threshold = similarity_threshold
        self.audit_policies       = audit_policies
        self.conflict_priority    = conflict_priority
        self.last_audit_report    = None
        self.last_rebuild_stats: Dict[str, object] = {}  # tiempos por fase de la ultima reconstruccion
        self.verify_modularity    = verify_modularity  # tambien calcula Q completa con networkx, para comparar
        # regla de aceptacion de la reconstruccion (ver _rebuild_locked). sin ella se acepta siempre el
        # primer louvain, como antes
        if rebuild_tolerance < 0:
            raise ValueError("rebuild_tolerance no puede ser negativa")
        if rebuild_retries < 0:
            raise ValueError("rebuild_retries no puede ser negativo")
        self.rebuild_guard        = rebuild_guard
        self.rebuild_tolerance    = rebuild_tolerance
        self.rebuild_retries      = rebuild_retries
        self._kept_current: int   = 0  # reconstrucciones que conservaron la particion vigente
        self._with_retry: int     = 0  # reconstrucciones que reintentaron louvain
        self._retries: int        = 0  # reintentos en total

        self._stress: float          = 0.0  # suma de |dQ| desde la ultima reconstruccion
        self._q_current: float       = 0.0
        self._swap_count: int        = 0
        self._rebuilds: int          = 0
        self._rebuild_lock           = threading.Lock()
        self._rebuilding: bool       = False
        # grafo y Q cambian juntos: lo toman los cambios en caliente y la reconstruccion completa.
        # no protege al evaluador; quien mute politicas mientras corre una reconstruccion en
        # segundo plano tiene que serializar sus escrituras con ella (la API lo hace con write_lock)
        self.lock                    = threading.RLock()
        self._q = IncrementalModularity()

        self.history: List[Dict] = []  # un registro por cambio

        if graph_builder.graph is not None:
            self._reset_modularity()

        # se entera de cada cambio de politica y decide la comunidad de las nuevas
        evaluator.register_policy_change_hook(self.on_policy_change)
        evaluator.community_assigner = self.best_community

    @property
    def q(self) -> float:
        return self._q.q

    # el grafo sigue a lo que usa el evaluador: salen los nodos de la version anterior, entran los de
    # la nueva (menos los excluidos por la auditoria) y los liberados de otras politicas.
    # Q se actualiza solo con los vecinos de esos nodos
    def on_policy_change(self, old: Optional[Policy], new: Optional[Policy],
                         released: Optional[Dict[str, str]] = None) -> float:
        with self.lock:
            policy = new if new is not None else old
            builder = self.graph_builder
            # una politica inactiva conserva sus eventos, pero no tiene nodos
            old_events = old.events if old is not None and old.active else []
            new_events = new.events if new is not None and new.active else []
            leaving = [e.event_id for e in old_events]
            # un event_id repetido en otra politica reemplaza al nodo anterior
            leaving += [e.event_id for e in new_events if e.event_id in builder]

            t0 = time.perf_counter()
            for event_id in leaving:
                self._q.remove_node(builder.graph, event_id)
            t_incremental = time.perf_counter() - t0

            excluded = self.evaluator.excluded
            entering = []  # (politica, eventos)
            if new_events:
                entering.append((new, [e for e in new_events if e.event_id not in excluded]))
            by_owner: Dict[str, List[str]] = {}
            for event_id, owner in (released or {}).items():
                by_owner.setdefault(owner, []).append(event_id)
            for owner, event_ids in by_owner.items():
                policy_owner = self.evaluator.policies.get(owner)
                if policy_owner is not None:
                    wanted = set(event_ids)
                    entering.append((policy_owner, [e for e in policy_owner.events
                                                    if e.event_id in wanted and e.event_id not in builder]))

            t0 = time.perf_counter()
            builder.remove_events(leaving)
            added = [(p, builder.add_events(p, events)) for p, events in entering]
            t_graph = time.perf_counter() - t0

            t0 = time.perf_counter()
            for p, event_ids in added:
                comm = self.evaluator.policy_community.get(p.policy_id)
                if comm is not None:
                    for event_id in event_ids:
                        self._q.add_node(builder.graph, event_id, comm)
            t_incremental += time.perf_counter() - t0

            if old is None:
                op = "add"
            elif new is None:
                op = "remove"
            elif old.active != new.active:
                op = "activate" if new.active else "deactivate"
            else:
                op = "move" if old is new else "update"
            return self.record_swap(policy, op=op, t_incremental=t_incremental, t_graph=t_graph)

    # comunidad donde la politica nueva sube mas Q, con la ganancia de Louvain para mover un bloque B
    # (sus eventos) desde una comunidad propia a c:  dQ = K_Bc/m - D_c*K_B/(2 m^2), donde K_Bc es el
    # peso de B hacia c, K_B el grado de B y m, D_c ya cuentan las aristas de B.
    # empate: la de menor id, igual que en la reconstruccion.
    # None si ninguna ganancia es positiva: la politica abre su propia comunidad
    def best_community(self, policy: Policy) -> Optional[object]:
        with self.lock:
            builder = self.graph_builder
            if not policy.events:
                return None
            if not builder.weights:
                # nunca hubo build: sin pesos no hay aristas con que medir la ganancia
                return self.evaluator.most_similar_community(policy)

            own_ids = {e.event_id for e in policy.events}
            to_comm: Dict[object, float] = {}
            k_block = 0.0
            m = self._q.m
            for event in policy.events:
                for other_id, w in builder.similar_events(event).items():
                    comm = self._q.community.get(other_id)
                    if comm is None or other_id in own_ids:
                        continue
                    to_comm[comm] = to_comm.get(comm, 0.0) + w
                    k_block += w
                    m += w
            # aristas entre eventos de la misma politica: cuentan en K_B y en m, no en K_Bc
            events = policy.events
            for i in range(len(events)):
                for j in range(i + 1, len(events)):
                    sim = builder.event_similarity(events[i], events[j], builder.weights)
                    if sim >= builder.similarity_threshold:
                        k_block += 2 * sim
                        m += sim
            if m <= 0:
                return None

            gains: Dict[object, float] = {}
            for comm, k_in in to_comm.items():
                d_c = self._q.degree.get(comm, 0.0) + k_in
                gain = k_in / m - d_c * k_block / (2 * m * m)
                if gain > 0.0:
                    gains[comm] = gain
            return best_scored_community(gains) if gains else None

    def record_swap(self, policy: Optional[Policy] = None, *, op: Optional[str] = None,
                    t_incremental: float = 0.0, t_graph: float = 0.0) -> float:
        if self.graph_builder.graph is None:
            return 0.0

        q_new = self._q.q
        delta = abs(q_new - self._q_current)
        self._q_current = q_new
        self._stress   += delta
        self._swap_count += 1

        q_networkx = t_networkx = None
        if self.verify_modularity:
            t0 = time.perf_counter()
            q_networkx = self._compute_modularity(self.graph_builder.graph)  # O(N+E)
            t_networkx = time.perf_counter() - t0

        self.history.append({
            "swap": self._swap_count,
            "op": op,
            "policy_id": policy.policy_id if policy is not None else None,
            "q_real": q_new,  # ahora es la Q incremental, exacta para el grafo vigente
            "q_incremental": q_new,
            "q_networkx": q_networkx,
            "delta_q": delta,
            "stress_q": self._stress,
            "t_real_s": t_networkx,  # lo que costaba antes cada cambio: Q completa
            "t_networkx_s": t_networkx,
            "t_incremental_s": t_incremental,
            "t_graph_s": t_graph,  # actualizar nodos y aristas, lo necesitan los dos metodos
            "rebuilds": self._rebuilds,
        })

        log.debug(
            "Swap #%d — Q=%.4f  ΔQ=%.4f  estrés=%.4f  umbral=%.4f",
            self._swap_count, q_new, delta, self._stress, self.threshold,
        )

        # suficiente desgaste: reconstruccion nivel 4
        if self._stress >= self.threshold and not self._rebuilding:
            log.info(
                "Estrés %.4f ≥ umbral %.4f — iniciando reconstrucción de grafo en segundo plano",
                self._stress, self.threshold,
            )
            self._trigger_rebuild()

        return delta

    async def on_policy_event(self, event: DomainEvent) -> None:
        policy_id = getattr(event, "policy_id", None)
        policy = self.evaluator.policies.get(policy_id) if policy_id else None
        self.record_swap(policy)

    def get_stats(self) -> dict:
        return {
            "q_current":       round(self._q_current, 6),
            "stress":          round(self._stress, 6),
            "threshold":       self.threshold,
            "swap_count":      self._swap_count,
            "rebuilds":        self._rebuilds,
            "rebuilding":      self._rebuilding,
            "rebuild_guard":   self.rebuild_guard,
            "rebuild_tolerance": self.rebuild_tolerance,
            "rebuild_retries": self.rebuild_retries,
            "rebuilds_kept_current": self._kept_current,
            "rebuilds_with_retry": self._with_retry,
            "retries_total":   self._retries,
            "last_rebuild": {key: self.last_rebuild_stats.get(key) for key in GUARD_STATS},
        }

    def reset_stress(self) -> None:
        self._stress = 0.0

    # reconstruye en un hilo aparte para no bloquear
    def _trigger_rebuild(self) -> None:
        with self._rebuild_lock:
            if self._rebuilding:
                return
            self._rebuilding = True

        t = threading.Thread(target=self._rebuild_worker, daemon=True, name="apex-graph-rebuild")
        t.start()

    # igual pero en el mismo hilo y los errores si se propagan
    def rebuild_now(self) -> bool:
        with self._rebuild_lock:
            if self._rebuilding:
                return False
            self._rebuilding = True
        try:
            self._rebuild()
            return True
        finally:
            with self._rebuild_lock:
                self._rebuilding = False

    def _rebuild_worker(self) -> None:
        try:
            self._rebuild()
        except Exception as exc:
            log.error("[ModularityMonitor] Error en reconstrucción: %s", exc, exc_info=True)
        finally:
            with self._rebuild_lock:
                self._rebuilding = False

    # grafo -> louvain -> auditoria -> indices -> Q
    def _rebuild(self) -> None:
        with self.lock:
            self._rebuild_locked()

    def _rebuild_locked(self) -> None:
        log.info("[ModularityMonitor] Reconstruyendo grafo…")
        everything = list(self.evaluator.policies.values())
        # solo las activas entran al grafo, a louvain y a la auditoria; las inactivas siguen en el
        # evaluador, sin comunidad, con sus eventos
        policies = [p for p in everything if p.active]
        stats: Dict[str, object] = {}
        clock = time.perf_counter
        builder = self.graph_builder

        t0 = clock()
        graph = builder.build_event_graph(policies, similarity_threshold=self.similarity_threshold)
        stats["t_build_s"] = clock() - t0
        full_graph = (graph, dict(vars(builder)))  # el grafo y el estado del builder que lo produjo

        # sin particion vigente (build inicial) no hay con que comparar: se acepta el primer louvain
        has_current = bool(self.evaluator.policies_by_community)
        guard = self.rebuild_guard and has_current
        t_guard = 0.0
        q_current = None
        current = {"state": full_graph, "policies_by_community": self.evaluator.policies_by_community,
                   "excluded": self.evaluator.excluded, "report": self.last_audit_report, "policies": policies}
        if guard:
            t0 = clock()
            # un nodo del grafo nuevo sin comunidad en la vigente (deberia ser raro) va en una comunidad
            # propia; como una politica vive en una sola comunidad, es una por politica
            completed, unassigned_nodes, unassigned_policies = self._complete_partition(
                graph, current["policies_by_community"], policies)
            current["policies_by_community"] = completed
            stats["unassigned_nodes"] = unassigned_nodes
            stats["unassigned_policies"] = unassigned_policies
            if unassigned_nodes:
                log.warning("[ModularityMonitor] %d nodos (%d politicas) sin comunidad en la particion vigente: "
                            "cada politica cuenta en su propia comunidad", unassigned_nodes, unassigned_policies)
            if self.audit_policies:
                # con auditoria cada candidato se mide sobre el grafo que usaria: la vigente tambien se
                # audita (sus comunidades no cambian; los redundantes salen de los indices y del grafo)
                current.update(self._audited(policies, completed, None, full_graph))
            q_current, _ = self._partition_q(current["state"][0], current["policies_by_community"],
                                             {p.policy_id: p for p in current["policies"]})
            t_guard += clock() - t0
        else:
            stats["unassigned_nodes"] = stats["unassigned_policies"] = 0

        # intentos de louvain: el primero siempre; los reintentos solo con la regla y mientras el ultimo
        # quede por debajo de Q_actual - tolerancia * |Q_actual|
        attempts: List[dict] = []
        max_attempts = 1 + (self.rebuild_retries if guard else 0)
        while len(attempts) < max_attempts:
            attempt = self._attempt(graph, policies, full_graph)
            attempts.append(attempt)
            if not guard:
                break
            t0 = clock()
            attempt["q"], _ = self._partition_q(attempt["state"][0], attempt["policies_by_community"],
                                                {p.policy_id: p for p in attempt["policies"]})
            t_guard += clock() - t0
            if not self._is_bad(attempt["q"], q_current):
                break

        # eleccion: la de mayor Q sobre el grafo nuevo entre la vigente y todos los intentos; en empate
        # la vigente (y entre intentos, el primero)
        chosen = None  # None = la vigente
        if guard:
            best_q = q_current
            for k, attempt in enumerate(attempts):
                if attempt["q"] > best_q and not math.isclose(attempt["q"], best_q, rel_tol=1e-12, abs_tol=1e-12):
                    chosen, best_q = k, attempt["q"]
        else:
            chosen = 0

        first = attempts[0]
        stats["louvain_seed"] = first["seed"]
        stats["t_louvain_s"] = first["t_louvain_s"]  # primera pasada del primer intento
        stats["t_audit_s"] = first["t_audit_s"]
        stats["t_build_used_s"] = first["t_build_used_s"]
        stats["t_louvain_used_s"] = first["t_louvain_used_s"]
        stats["guard"] = self.rebuild_guard
        stats["q_current"] = q_current
        stats["seeds"] = [a["seed"] for a in attempts]
        stats["attempts"] = len(attempts)
        stats["retries"] = len(attempts) - 1
        stats["louvain_runs"] = sum(a["louvain_runs"] for a in attempts)
        stats["t_louvain_attempts_s"] = [a["t_louvain_s"] + a["t_louvain_used_s"] for a in attempts]
        stats["t_attempts_s"] = [a["t_s"] for a in attempts]
        stats["t_retries_s"] = sum(a["t_s"] for a in attempts[1:])

        t0 = clock()
        if chosen is None:
            # se queda la vigente: comunidades e indices no cambian (sin auditoria; con ella solo cambian
            # los excluidos), pero el grafo y sus pesos son los nuevos, asi que el estado de Q se recalcula
            # abajo sobre ellos
            vars(builder).update(current["state"][1])
            stats["chosen"] = "vigente"
            stats["t_index_s"] = 0.0
            if self.audit_policies or stats["unassigned_policies"]:
                # misma particion, con las exclusiones de su auditoria y las comunidades propias de las
                # politicas que no tenian
                self.last_audit_report = current["report"]
                audited = {p.policy_id: p for p in current["policies"]}
                self.evaluator.run([audited.get(p.policy_id, p) for p in everything],
                                   current["policies_by_community"], current["excluded"])
                stats["t_index_s"] = clock() - t0
            excluded_count = len(current["excluded"])
            communities = len(current["policies_by_community"])
            self._kept_current += 1
        else:
            attempt = attempts[chosen]
            vars(builder).update(attempt["state"][1])
            if attempt["report"] is not None:
                self.last_audit_report = attempt["report"]
            stats["chosen"] = f"intento{chosen + 1}" if has_current else "inicial"
            audited = {p.policy_id: p for p in attempt["policies"]}
            self.evaluator.run([audited.get(p.policy_id, p) for p in everything], attempt["policies_by_community"],
                               attempt["excluded"])  # swap en el evaluador
            stats["t_index_s"] = clock() - t0
            excluded_count = len(attempt["excluded"])
            communities = len(attempt["policies_by_community"])
        stats["excluded"] = excluded_count
        if guard and len(attempts) > 1:
            self._with_retry += 1
            self._retries += len(attempts) - 1

        t0 = clock()
        self._reset_modularity()  # pesos y particion nuevos: los dos desgastes vuelven a cero
        stats["t_q_s"] = clock() - t0
        stats["t_guard_s"] = t_guard
        # Q de cada intento sobre su grafo; sin la regla (o en el build inicial) solo se conoce la del
        # aceptado, que es la Q recien calculada
        stats["q_attempts"] = [a.get("q") for a in attempts] if guard else [self._q.q]
        stats["q_chosen"] = self._q.q
        stats["communities"] = communities
        self.last_rebuild_stats = stats
        self.reset_stress()
        self._rebuilds += 1

        log.info(
            "[ModularityMonitor] Reconstrucción completada — Q=%.4f  rebuilds=%d  queda %s (%d intentos)",
            self._q_current, self._rebuilds, stats["chosen"], len(attempts),
        )

    # un intento: louvain con la siguiente semilla del detector, mas la auditoria y la segunda pasada si
    # la hay (con la misma semilla). no toca el evaluador; deja el grafo que usaria y el estado del builder
    def _attempt(self, graph: nx.Graph, policies: List[Policy], full_graph: tuple) -> dict:
        clock = time.perf_counter
        t_start = clock()
        seed = self.community_detector.next_seed()
        out = {"seed": seed, "policies": policies, "excluded": {}, "report": None, "state": full_graph,
               "louvain_runs": 1, "t_audit_s": 0.0, "t_build_used_s": 0.0, "t_louvain_used_s": 0.0}

        t0 = clock()
        policies_by_community = self._louvain(graph, policies, seed)
        out["t_louvain_s"] = clock() - t0

        if self.audit_policies:
            audited = self._audited(policies, policies_by_community, seed, full_graph)
            out.update({k: v for k, v in audited.items() if k != "policies_by_community"})
            policies_by_community = audited["policies_by_community"]
        out["policies_by_community"] = policies_by_community
        out["t_s"] = clock() - t_start
        return out

    # auditoria sobre una particion. los redundantes quedan fuera de los indices, no de sus politicas.
    # la auditoria necesita comunidades, pero la particion final se calcula sobre el grafo que de verdad
    # se usa: sin los excluidos y con pesos de esos eventos. seed: la segunda pasada de louvain sobre ese
    # grafo, con la misma semilla del intento; None = se conserva la particion dada (la vigente), sin las
    # politicas que se quedaron sin eventos. una politica con todos sus eventos excluidos se queda sin
    # comunidad hasta que se libere alguno
    def _audited(self, policies: List[Policy], policies_by_community: Dict[object, List[str]],
                 seed: Optional[int], full_graph: tuple) -> dict:
        clock = time.perf_counter
        out = {"t_build_used_s": 0.0, "t_louvain_used_s": 0.0, "louvain_runs": 1, "state": full_graph}
        t0 = clock()
        out["policies"], policies_by_community, report = audit_and_mitigate(
            policies, policies_by_community, conflict_priority=self.conflict_priority
        )
        out["report"] = report
        out["excluded"] = excluded = report.exclusions()
        out["t_audit_s"] = clock() - t0
        log.info("[ModularityMonitor] Auditoría de políticas: %s", report.summary())
        if excluded:
            used = [p.model_copy(update={"events": [e for e in p.events if e.event_id not in excluded]})
                    for p in out["policies"]]
            t0 = clock()
            used_graph = self.graph_builder.build_event_graph(used, similarity_threshold=self.similarity_threshold)
            out["state"] = (used_graph, dict(vars(self.graph_builder)))
            out["t_build_used_s"] = clock() - t0
            t0 = clock()
            if seed is None:
                with_events = {p.policy_id for p in used if p.events}
                policies_by_community = {c: [pid for pid in pids if pid in with_events]
                                         for c, pids in policies_by_community.items()}
                policies_by_community = {c: pids for c, pids in policies_by_community.items() if pids}
            else:
                policies_by_community = self._louvain(used_graph, used, seed)
                policies_by_community, _ = order_by_priority(policies_by_community, report.conflicts,
                                                             self.conflict_priority)
                out["louvain_runs"] = 2
            out["t_louvain_used_s"] = clock() - t0
        out["policies_by_community"] = policies_by_community
        return out

    # malo: queda por debajo de Q_actual - tolerancia * |Q_actual|. con Q_actual <= 0 el limite no
    # pasa de Q_actual, asi que una particion igual o mejor nunca es mala
    def _is_bad(self, q: float, q_current: float) -> bool:
        return q < q_current - self.rebuild_tolerance * abs(q_current)

    # la particion vigente mas una comunidad nueva por cada politica activa con nodos en el grafo que no
    # tenia comunidad. devuelve tambien cuantos nodos y politicas eran
    @staticmethod
    def _complete_partition(graph: nx.Graph, policies_by_community: Dict[object, List[str]],
                            policies: List[Policy]) -> tuple:
        assigned = {pid for pids in policies_by_community.values() for pid in pids}
        missing = []
        nodes = 0
        for p in policies:
            if p.policy_id not in assigned:
                in_graph = sum(1 for e in p.events if e.event_id in graph)
                if in_graph:
                    missing.append(p.policy_id)
                    nodes += in_graph
        if not missing:
            return policies_by_community, 0, 0
        completed = {c: list(pids) for c, pids in policies_by_community.items()}
        numeric = all(isinstance(c, int) for c in completed)
        n = max(completed, default=-1) + 1 if numeric else len(completed)
        for pid in missing:
            if not numeric:
                while f"c{n}" in completed:
                    n += 1
            completed[n if numeric else f"c{n}"] = [pid]
            n += 1
        return completed, nodes, len(missing)

    # Q de una particion por politicas sobre un grafo: cada nodo cuenta en la comunidad de su politica,
    # como en _partition. los nodos sin comunidad van cada uno en la suya; devuelve tambien cuantos son
    @staticmethod
    def _partition_q(graph: nx.Graph, policies_by_community: Dict[object, List[str]],
                     policies: Dict[str, Policy]) -> tuple:
        node_community: Dict[str, object] = {}
        for comm, policy_ids in policies_by_community.items():
            for pid in policy_ids:
                policy = policies.get(pid)
                if policy is not None:
                    for event in policy.events:
                        if event.event_id in graph:
                            node_community[event.event_id] = comm
        unassigned = 0
        for node in graph:
            if node not in node_community:
                node_community[node] = ("sin comunidad", node)
                unassigned += 1
        return IncrementalModularity.from_partition(graph, node_community).q, unassigned

    def _louvain(self, graph: nx.Graph, policies: List[Policy], seed: Optional[int]) -> Dict[object, List[str]]:
        _, event_to_community = self.community_detector.detect_communities(graph, seed=seed)
        event_to_policy = {e.event_id: p.policy_id for p in policies for e in p.events}
        return self.community_detector.map_policies_to_communities(event_to_policy, event_to_community, graph)

    # nodo -> comunidad segun el evaluador; los nodos de politicas sin comunidad no cuentan. si louvain
    # separo los eventos de una politica, todos cuentan en la comunidad que le toco a la politica
    def _partition(self, graph: nx.Graph) -> Dict[str, object]:
        node_community = {}
        for comm, policy_ids in self.evaluator.policies_by_community.items():
            for pid in policy_ids:
                policy = self.evaluator.policies.get(pid)
                if policy:
                    for event in policy.events:
                        if event.event_id in graph:
                            node_community[event.event_id] = comm
        return node_community

    # O(N+E): solo al arrancar y despues de cada reconstruccion
    def _reset_modularity(self) -> None:
        graph = self.graph_builder.graph
        self._q = IncrementalModularity.from_partition(graph, self._partition(graph))
        self._q_current = self._q.q

    # Q completa con networkx; ya no se usa para el estres, queda para verificar la incremental
    def _compute_modularity(self, graph: nx.Graph) -> float:
        if graph.number_of_edges() == 0:
            return 0.0

        communities = []
        covered: set = set()
        for policy_ids in self.evaluator.policies_by_community.values():
            node_set = set()
            for pid in policy_ids:
                policy = self.evaluator.policies.get(pid)
                if policy:
                    for event in policy.events:
                        if event.event_id in graph.nodes:
                            node_set.add(event.event_id)
            if node_set:
                communities.append(node_set)
                covered.update(node_set)

        if not communities:
            return 0.0

        # politicas vacias dejan nodos sin comunidad y modularity() truena
        subgraph = graph.subgraph(covered) if len(covered) < graph.number_of_nodes() else graph

        try:
            return modularity(subgraph, communities, weight="weight")
        except Exception:
            return 0.0
