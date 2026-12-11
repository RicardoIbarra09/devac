#!/usr/bin/env python3
"""
E9: DEvAC en varias computadoras con varias copias en cada una (hibrido de E7 y E8).

M nodos de copias, cada uno con K copias de DEvAC (M x K copias en total). Las copias, los clientes y las
mediciones son los de E8 (run_e8.py): este archivo agrega el principal que maneja configuraciones M x K y el
papel "nodo", que corre en cada nodo de copias y lanza ahi sus copias, cada una fija en su propio nucleo fisico.

Dos modos de mandar los cambios a las copias (--modo, uno por corrida):
  repetidor  el principal le manda cada cambio una sola vez a cada nodo; el proceso "nodo" (el repetidor) lo
             reparte a sus K copias por la red local del nodo y le contesta al principal con un solo acuse cuando
             todas sus copias ya lo aplicaron. El principal espera M acuses por cambio.
  directo    cada copia se conecta al principal como en E8; el principal manda cada cambio a las M x K copias y
             espera M x K acuses. Sirve para medir que tanto ayuda el repetidor.
En los dos modos los clientes le piden directo a cada copia (cada una tiene su direccion), por turnos entre las
M x K copias, alternando nodos.

Por cada repeticion y configuracion M x K: fase A (escalones de carga hasta saturar) y fase B (carga fija con
cambios y un reacomodo), igual que E8; o el desglose del tiempo de respuesta si se pide --desglose.

Uso (lo lanza e9_enviar.sh):
  run_e9.py principal --rendezvous DIR --modo repetidor --configs 1x1 2x4 ... --clients 64 --n 2000 --out-dir DIR
  run_e9.py nodo      --rendezvous DIR --modo repetidor --por-nodo 8
  run_e8.py cliente   --rendezvous DIR          (los clientes son los de E8)
"""
import os
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")

import argparse  # noqa: E402
import csv  # noqa: E402
import json  # noqa: E402
import math  # noqa: E402
import selectors  # noqa: E402
import socket  # noqa: E402
import statistics as st  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import pickle  # noqa: E402
from collections import Counter, defaultdict  # noqa: E402
from datetime import datetime, timezone  # noqa: E402
from pathlib import Path  # noqa: E402

import numpy as np  # noqa: E402

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "E8"))
import run_e8 as e8  # noqa: E402

RELAY_PORT = int(os.environ.get("E9_RELAY_PORT", "5700"))   # donde el repetidor escucha a sus copias
DATA_BASE = int(os.environ.get("E9_DATA_PORT", "5660"))     # la copia i de un nodo atiende clientes en DATA_BASE + i
mono, now = e8.mono, e8.now


# ---------------------------------------------------------------- nucleos
def physical_cores():
    """Un CPU logico por nucleo fisico (sin los hermanos de hyperthreading), alternando sockets, dentro de los
    que este proceso tiene permitidos."""
    allowed = sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else list(range(os.cpu_count()))
    seen, by_socket = set(), defaultdict(list)
    for cpu in allowed:
        base = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology")
        try:
            pkg = int((base / "physical_package_id").read_text())
            core = int((base / "core_id").read_text())
        except OSError:
            pkg, core = 0, cpu
        if (pkg, core) not in seen:
            seen.add((pkg, core))
            by_socket[pkg].append(cpu)
    out = []
    lists = [by_socket[k] for k in sorted(by_socket)]
    for i in range(max(map(len, lists), default=0)):
        out += [lst[i] for lst in lists if i < len(lst)]
    return out


def spawn_copies(k_max, cores, env_extra):
    """Lanza k_max copias de E8 (run_e8.py copia), la i en el nucleo cores[i] y atendiendo en DATA_BASE + i."""
    procs = []
    for i in range(k_max):
        env = {**os.environ, **env_extra, "E8_DATA_PORT": str(DATA_BASE + i)}
        core = cores[i % len(cores)]
        procs.append(subprocess.Popen(
            [sys.executable, str(HERE.parent / "E8" / "run_e8.py"), "copia", "--rendezvous", env_extra["_RDV"]],
            env=env, preexec_fn=(lambda c=core: os.sched_setaffinity(0, {c})) if hasattr(os, "sched_setaffinity") else None))
    return procs


# ---------------------------------------------------------------- nodo (repetidor)
class Frames:
    """Lee mensajes completos de un socket sin bloquear y devuelve (objeto, bytes del mensaje) para reenviarlos
    tal cual, sin volver a empaquetarlos."""

    def __init__(self, sock):
        self.sock, self.buf = sock, bytearray()

    def poll(self):
        try:
            chunk = self.sock.recv(1 << 20)
            if not chunk:
                raise ConnectionError("conexion cerrada")
            self.buf += chunk
        except BlockingIOError:
            pass
        out = []
        while len(self.buf) >= 4:
            (n,) = e8.LEN.unpack_from(self.buf)
            if len(self.buf) < 4 + n:
                break
            raw = bytes(self.buf[:4 + n])
            out.append((pickle.loads(raw[4:]), raw))
            del self.buf[:4 + n]
        return out


def blocking_send(sock, data):
    sock.setblocking(True)
    sock.sendall(data)
    sock.setblocking(False)


def role_node(args):
    name = os.environ.get("E8_NOMBRE_NODO") or socket.gethostname()
    log = lambda m: print(f"[E9 nodo {name}] {m}", flush=True)  # noqa: E731
    cores = physical_cores()
    if hasattr(os, "sched_setaffinity") and cores:
        os.sched_setaffinity(0, {cores[0]})          # el repetidor en el primer nucleo; las copias en los siguientes
    copy_cores = cores[1:] or cores
    if len(copy_cores) < args.por_nodo:
        log(f"OJO: {args.por_nodo} copias y solo {len(copy_cores)} nucleos fisicos libres; algunas compartiran nucleo")
    log(f"nucleos fisicos permitidos {len(cores)}; repetidor en {cores[:1]}, copias en {copy_cores[:args.por_nodo]}")

    if args.modo == "directo":
        # las copias se conectan al principal como en E8; este proceso solo las lanza y espera a que terminen
        procs = spawn_copies(args.por_nodo, copy_cores, {"_RDV": args.rendezvous, "E8_NOMBRE_NODO": name})
        codes = [p.wait() for p in procs]
        log(f"copias terminadas (codigos {codes})")
        return

    # modo repetidor: las copias se conectan a este proceso, que hace de principal local
    local = Path(tempfile.mkdtemp(prefix="e9_rdv_"))
    (local / "principal.addr").write_text("127.0.0.1")
    lsock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    lsock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    lsock.bind(("127.0.0.1", RELAY_PORT))
    lsock.listen(64)
    procs = spawn_copies(args.por_nodo, copy_cores,
                         {"_RDV": str(local), "E8_PORT": str(RELAY_PORT), "E8_NOMBRE_NODO": name})
    kids = []
    lsock.settimeout(600)
    while len(kids) < args.por_nodo:
        s, _ = lsock.accept()
        s.settimeout(None)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        _, _, host, addr, via = e8.recv_msg(s)
        kids.append({"sock": s, "addr": addr, "via": via})
    kids.sort(key=lambda k: k["addr"][1])
    log(f"{len(kids)} copias listas: {[k['addr'] for k in kids]} ({kids[0]['via']})")

    prim = e8.connect_primary(args.rendezvous)
    e8.send_msg(prim, ("hola", "nodo", name, [k["addr"] for k in kids], kids[0]["via"]))
    prim.setblocking(False)
    pr = Frames(prim)
    sel = selectors.DefaultSelector()
    sel.register(prim, selectors.EVENT_READ, None)
    for i, k in enumerate(kids):
        k["sock"].setblocking(False)
        k["frames"] = Frames(k["sock"])
        sel.register(k["sock"], selectors.EVENT_READ, i)

    active = kids[:1]
    pend = {}        # que se espera de las copias activas: clave -> [respuestas, valor acumulado, momento]

    def up(obj):
        blocking_send(prim, e8.LEN.pack(len(d := pickle.dumps(obj, pickle.HIGHEST_PROTOCOL))) + d)

    def down(raw, who):
        for k in who:
            blocking_send(k["sock"], raw)

    def collect(key, val, done):
        slot = pend.setdefault(key, [0, [], mono()])
        slot[0] += 1
        slot[1].append(val)
        if slot[0] == len(active):
            del pend[key]
            done(slot[1], slot[2])

    running = True
    while running:
        for key, _ in sel.select(timeout=0.5):
            if key.data is None:
                for msg, raw in pr.poll():
                    kind = msg[0]
                    if kind == "activas":
                        active = kids[:msg[1]]
                        up(("activas", [k["addr"] for k in active]))
                    elif kind in ("sync", "rebuild"):
                        k_id = msg[1] if kind == "sync" else msg[2]
                        pend[(kind, k_id)] = [0, [], mono()]   # el reparto local se mide desde aqui
                        down(raw, active)
                    elif kind in ("snapshot", "estadisticas", "final"):
                        pend[(kind,)] = [0, [], mono()]
                        down(raw, active)
                    elif kind == "fase":
                        down(raw, active)
                    elif kind == "salir":
                        down(raw, kids)
                        running = False
            else:
                for msg, _ in kids[key.data]["frames"].poll():
                    kind = msg[0]
                    if kind == "lista":
                        collect(("snapshot",), msg[1], lambda v, t: up(("lista", max(v))))
                    elif kind == "acuse":
                        # un solo acuse al principal cuando todas las copias activas aplicaron el cambio k:
                        # (k, lo que mas tardo una copia en aplicarlo, reparto local: de recibirlo a su ultimo acuse)
                        collect(("sync", msg[1]), msg[2],
                                lambda v, t, k_id=msg[1]: up(("acuse", k_id, max(v), round((mono() - t) * 1e3, 4))))
                    elif kind == "acuse_reacomodo":
                        collect(("rebuild", msg[1]), msg[2],
                                lambda v, t, k_id=msg[1]: up(("acuse_reacomodo", k_id, max(v))))
                    elif kind == "estadisticas":
                        collect(("estadisticas",), msg, lambda v, t: up((
                            "estadisticas", np.concatenate([x[1] for x in v]), np.concatenate([x[2] for x in v]),
                            round(st.mean(x[3] for x in v), 1), [sum(x[4][g] for x in v) for g in range(3)], v[0][5])))
                    elif kind == "final":
                        collect(("final",), msg, lambda v, t: up(("final_grupo", v)))
    codes = []
    for p in procs:
        try:
            codes.append(p.wait(timeout=60))
        except subprocess.TimeoutExpired:
            p.kill()
            codes.append("matada")
    log(f"terminado (copias: {codes})")


# ---------------------------------------------------------------- principal
def parse_configs(items):
    out = []
    for it in items:
        m, k = it.lower().split("x")
        out.append((int(m), int(k)))
    return out


def accept(lsock, modo, n_nodes, k_max, n_cli, log, timeout):
    """En modo repetidor espera n_nodes nodos; en directo, n_nodes x k_max copias. Y los clientes."""
    nodes, copies, clis = [], [], []
    want_copies = n_nodes * k_max if modo == "directo" else 0
    want_nodes = n_nodes if modo == "repetidor" else 0
    lsock.settimeout(timeout)
    while len(nodes) < want_nodes or len(copies) < want_copies or len(clis) < n_cli:
        s, _ = lsock.accept()
        s.settimeout(None)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        _, kind, host, addr, via = e8.recv_msg(s)
        p = e8.Peer(s, kind, host, addr, via)
        {"nodo": nodes, "copia": copies}.get(kind, clis).append(p)
        log(f"conectado {kind} {host} ({len(nodes)}/{want_nodes} nodos, {len(copies)}/{want_copies} copias, "
            f"{len(clis)}/{n_cli} clientes)")
    nodes.sort(key=lambda p: p.host)
    by_cli = defaultdict(list)
    for p in clis:
        by_cli[p.host].append(p)
    clis = interleave([by_cli[h] for h in sorted(by_cli)])   # los primeros C activos quedan en todos los nodos
    by_host = defaultdict(list)
    for p in copies:
        by_host[p.host.split(":")[0]].append(p)
    for h in by_host:
        by_host[h].sort(key=lambda p: p.addr[1])
    return nodes, dict(sorted(by_host.items())), clis


def interleave(groups):
    """[[a1, a2], [b1, b2]] -> [a1, b1, a2, b2]: los turnos de los clientes van alternando nodos."""
    return [g[i] for i in range(max(map(len, groups))) for g in groups if i < len(g)]


CONNS_PER_COPY = 8     # clientes conectados a cada copia (se cambia con --clientes-por-copia)


def run_load(clis, addrs, phase, total_rate, duration, warm, pool_n, grace, on_start=None):
    """Como e8.run_load, pero cada copia recibe solicitudes de solo CONNS_PER_COPY clientes (8, como en el
    piloto) en vez de todos. En E8 cada cliente hablaba con todas las copias; con 128 clientes eso son 128
    conexiones por copia, y con una copia el p95 sube de ~2 ms a ~10 ms aunque la carga sea baja. Aqui se usan
    min(clientes, 8 x copias) clientes, repartidos entre los nodos de clientes; si hay al menos tantos clientes
    activos como copias, cada cliente habla con una copia, y si no, con varias."""
    R = len(addrs)
    C = min(len(clis), max(1, CONNS_PER_COPY * R))
    active = clis[:C]                         # clis ya viene intercalado por nodo (ver accept)
    for c_id, c in enumerate(active):
        mine = [addrs[c_id % R]] if C >= R else addrs[c_id::C]
        e8.send_msg(c.sock, ("escalon", {"copias_addr": mine, "fase": phase, "ritmo_cliente": total_rate / C,
                                         "duracion": duration, "calentamiento": warm, "pool": pool_n,
                                         "cid": c_id, "espera_final": grace}))
    extra = on_start() if on_start else None
    res = []
    for c in active:
        r = e8.recv_msg(c.sock)[1]
        r["_host"] = c.host
        res.append(r)
    return res, extra


e8.run_load = run_load       # el desglose de E8 (e8.run_breakdown) tambien reparte asi


def by_client_node(res):
    """p50 y p95 (ms) de las respuestas de los clientes de cada nodo: muestra si un nodo de clientes va lento."""
    lat = defaultdict(list)
    for r in res:
        if "lat_ms" in r:
            lat[r["_host"]].append(r["lat_ms"])
    out = {}
    for h, arrs in sorted(lat.items()):
        v = np.concatenate(arrs)
        v = v[~np.isnan(v)]
        out[h] = [e8.pct(v, 50), e8.pct(v, 95)]
    return out


def write_outputs(out_dir, tag, tables):
    """Escribe los CSV con lo que va hasta ahora (se llama despues de cada configuracion)."""
    for name, rows in tables:
        if rows:
            with open(out_dir / f"{tag}_{name}.csv", "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=list(dict.fromkeys(k for r in rows for k in r)), restval="")
                w.writeheader()
                w.writerows(rows)


def role_primary(args):
    for sub in ("E6", "E5", "E2", "E1"):
        sys.path.insert(0, str(HERE.parent / sub))
    import run_e5 as e5
    from run_e5 import quiet, run_e1
    from run_e6 import new_engine
    from gen_w4 import DEFAULTS as W4_DEFAULTS, generate_w4, variant_label
    from devac import Policy

    global CONNS_PER_COPY
    CONNS_PER_COPY = args.clientes_por_copia
    configs = parse_configs(args.configs)
    m_max, k_max = max(m for m, _ in configs), max(k for _, k in configs)
    sys.setswitchinterval(0.0005)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rdv = Path(args.rendezvous)
    rdv.mkdir(parents=True, exist_ok=True)
    w4 = {**W4_DEFAULTS, "mode": "uniforme", "p_mix": W4_DEFAULTS["p_mix"]}
    carga = f"W4-{variant_label(w4)}"
    log = lambda m: print(f"[E9 {args.modo} n={args.n}] {m}", flush=True)  # noqa: E731

    addr, via = e8.my_address()
    lsock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    lsock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    lsock.bind(("0.0.0.0", e8.CTRL_PORT))
    lsock.listen(4096)
    (rdv / "principal.addr").write_text(addr)
    log(f"principal en {socket.gethostname()} ({addr}, red: {via}); configuraciones {args.configs}; esperando "
        f"{m_max} nodos{f' x {k_max} copias' if args.modo == 'directo' else ''} y {args.clients} clientes")
    nodes_all, copies_by_host, clis = accept(lsock, args.modo, m_max, k_max, args.clients, log, args.wait_peers)
    if args.modo == "repetidor":
        log("nodos: " + ", ".join(f"{p.host} ({len(p.addr)} copias, {p.via})" for p in nodes_all))
    else:
        log("copias por nodo: " + ", ".join(f"{h}={len(v)}" for h, v in copies_by_host.items()))
    log(f"clientes: {dict(Counter(c.host for c in clis))}")

    def endpoints(M, K):
        """A quien le habla el principal (nodos o copias) y las direcciones de las M x K copias para los clientes."""
        if args.modo == "repetidor":
            eps = nodes_all[:M]
            groups = []
            for p in eps:
                e8.send_msg(p.sock, ("activas", K))
                groups.append(e8.recv_msg(p.sock)[1])
            return eps, interleave(groups)
        hosts = list(copies_by_host)[:M]
        groups = [copies_by_host[h][:K] for h in hosts]
        eps = [p for g in groups for p in g]
        return eps, [p.addr for p in interleave(groups)]

    tag = f"e9_{carga}_n{args.n}_{args.modo}" + ("_desglose" if args.desglose else "")
    base = [Policy.model_validate(p) for p in generate_w4(args.n, seed=args.data_seed, **w4)]
    n_ops = int(args.wrate * args.window)
    steps_rows, change_rows, details, breakdown_rows = [], [], [], []
    phase_counter = iter(range(10_000, 60_000))
    phase_id = 0

    for rep in range(args.reps):
        ops = e5.make_ops(args.op, base, rep, n_ops, w4)
        pool = e5.request_pool(base, ops, rep, args.pool)
        reqs = [run_e1.to_access_request(v) for v in pool]
        D = e5.reference_states(base, ops, pool)
        for M, K in configs:
            R = M * K
            cfg = {"modo": args.modo, "nodos": M, "por_nodo": K, "copias": R}
            label = f"rep {rep + 1} {M}x{K}"
            eps, addrs = endpoints(M, K)
            t_build = mono()
            ev, mon = new_engine(base, args.theta, rep + 1, math.inf)
            t_build = mono() - t_build
            snap = ("snapshot", list(ev.policies.values()), dict(ev.policies_by_community), reqs)
            t0 = mono()
            for p in eps:
                e8.send_msg(p.sock, snap)
            ready = [e8.recv_msg(p.sock) for p in eps]
            log(f"{label}: motor armado en {t_build:.1f} s; foto enviada y {R} copias listas en {mono() - t0:.1f} s "
                f"(lo mas lento de un armado: {max(r[1] for r in ready)} s)")

            if args.desglose:
                rows = e8.run_breakdown(args, rep, R, eps, clis, addrs, reqs, D, carga, log, lambda: next(phase_counter))
                breakdown_rows.extend({**r, **cfg} for r in rows)
                continue

            # ---------------- fase A: escalones sin cambios (igual que E8, con R = M x K copias)
            rate = args.rate0 * R
            base_p95, best, sat_rate, ok_rate = None, None, None, None
            s, refining, n_ref = 0, False, 0
            while s < args.max_steps + args.refine:
                phase_id += 1
                for p in eps:
                    e8.send_msg(p.sock, ("fase", phase_id))
                res, _ = run_load(clis, addrs, phase_id, rate, args.step, args.step_warmup, len(reqs), args.grace)
                m, fails = e8.merge(res)
                if fails:
                    log(f"{label} escalon {s + 1}: FALLO {fails[:2]}")
                    break
                j = e8.judge(m, D[:1], args.step - args.step_warmup)
                if base_p95 is None:
                    base_p95 = j["p95_ms"] or 1e-3
                razon = round(j["p95_ms"] / base_p95, 2) if j["p95_ms"] != "" else math.inf
                saturado = (razon > args.sat_factor) or (j["sin_respuesta_pct"] + 100.0 * j["errores"] /
                                                         max(j["solicitudes"], 1) > 1.0)
                cliente_lento = j["atraso_cliente_p99_ms"] > args.client_lag_ms
                per_node = by_client_node(res)
                steps_rows.append({"carga": carga, "n": args.n, "rep": rep, **cfg, "escalon": s + 1,
                                   "tipo": "afinar" if refining else "subir", "ritmo_pedido_por_s": round(rate, 1),
                                   "clientes_activos": len(res), **j, "razon_p95_vs_primero": razon, "saturado": saturado,
                                   "cliente_atrasado": cliente_lento,
                                   "p50_p95_por_nodo_cliente": json.dumps(per_node)})
                if s == 0:
                    log(f"{label} escalon 1, {len(res)} clientes activos; p50/p95 ms por nodo de clientes: "
                        + ", ".join(f"{h} {v[0]}/{v[1]}" for h, v in per_node.items()))
                log(f"{label} escalon {s + 1}{' (afinar)' if refining else ''}: pedido {rate:.0f}/s, respondidas "
                    f"{j['respondidas_por_s']}/s, p50 {j['p50_ms']} p95 {j['p95_ms']} p99 {j['p99_ms']} ms (x{razon}), sin respuesta "
                    f"{j['sin_respuesta_pct']}%, inconsistentes {j['inconsistentes']}, atraso cliente p99 "
                    f"{j['atraso_cliente_p99_ms']} ms{' SATURADO' if saturado else ''}"
                    f"{' (OJO: clientes atrasados)' if cliente_lento else ''}")
                s += 1
                if saturado:
                    sat_rate = rate
                    time.sleep(args.grace)
                else:
                    best, ok_rate = max(best or 0, j["respondidas_por_s"]), max(ok_rate or 0, rate)
                if not refining:
                    if not saturado:
                        rate *= args.step_factor
                        if s >= args.max_steps:
                            break
                        continue
                    if ok_rate is None or args.refine == 0:
                        break
                    refining = True
                else:
                    n_ref += 1
                    if n_ref >= args.refine:
                        break
                rate = math.sqrt(ok_rate * sat_rate)
            capacity = best
            log(f"{label}: capacidad {capacity}/s (aguanto {ok_rate and round(ok_rate)}/s, "
                f"se saturo en {sat_rate and round(sat_rate)}/s)")

            # ---------------- fase B: carga fija con cambios y un reacomodo
            phase_id += 1
            for p in eps:
                e8.send_msg(p.sock, ("fase", phase_id))
            b_rate = max(args.rate0, (capacity or args.rate0 * R) * args.b_fraction)
            acks, rb_acks, apply_ms, local_ms = {}, [], [], []

            def ack_reader(p):
                while True:
                    msg = e8.recv_msg(p.sock)
                    t = mono()
                    if msg[0] == "acuse":
                        acks.setdefault(msg[1], []).append(t)
                        apply_ms.append(msg[2])
                        if len(msg) > 3:
                            local_ms.append(msg[3])
                    elif msg[0] == "acuse_reacomodo":
                        rb_acks.append((p.host, t, msg[2]))
                    elif msg[0] in ("final", "final_grupo"):
                        p.final = [msg] if msg[0] == "final" else msg[1]
                        return

            pub, rebuild = {}, {}
            w_err = Counter()

            def writer():
                threads = [threading.Thread(target=ack_reader, args=(p,), daemon=True) for p in eps]
                for th in threads:
                    th.start()
                time.sleep(0.2 + args.b_warmup)
                rebuild_at = int(len(ops) * args.rebuild_at)
                base_t, j0 = mono(), 0
                with quiet():
                    for k, op in enumerate(ops):
                        target = base_t + (k - j0) / args.wrate
                        while mono() < target:
                            time.sleep(max(0.0, target - mono() - 0.0002))
                        try:
                            e5.apply_op(ev, op)
                        except Exception as ex:  # noqa: BLE001
                            w_err[type(ex).__name__] += 1
                        pid = (op[2] or op[1]).policy_id
                        msg = ("sync", k, pid, ev.policies.get(pid), ev.policy_community.get(pid))
                        pub[k] = mono()
                        for p in eps:
                            e8.send_msg(p.sock, msg, p.lock)
                        if k + 1 == rebuild_at:
                            rebuild["inicio_pared"] = now()
                            r0 = mono()
                            try:
                                mon.rebuild_now()
                            except Exception as ex:  # noqa: BLE001
                                w_err["reacomodo:" + type(ex).__name__] += 1
                            rebuild["principal_s"] = mono() - r0
                            rebuild["enviado"] = mono()
                            for p in eps:
                                e8.send_msg(p.sock, ("rebuild", dict(ev.policies_by_community), k), p.lock)
                            base_t, j0 = mono(), k + 1
                return threads

            box = {}
            wt = threading.Thread(target=lambda: box.update(threads=writer()), daemon=True)
            b_dur = args.b_warmup + args.window + 1.5 * t_build + 5
            res, _ = run_load(clis, addrs, phase_id, b_rate, b_dur, args.b_warmup, len(reqs), args.grace,
                                 on_start=wt.start)
            wt.join()
            for p in eps:
                e8.send_msg(p.sock, ("final",), p.lock)
            for th in box.get("threads", []):
                th.join()
            m, fails = e8.merge(res)
            if fails:
                log(f"{label} fase B: FALLO {fails[:2]}")
                continue
            n_pub, n_eps = len(pub), len(eps)
            j = e8.judge(m, D, b_dur - args.b_warmup)
            ventana = [(max(acks[k]) - pub[k]) * 1e3 for k in pub if len(acks.get(k, [])) == n_eps]
            unico = [(t - pub[k]) * 1e3 for k in pub for t in acks.get(k, [])]
            perdidos = sum(1 for k in pub if len(acks.get(k, [])) < n_eps)
            t_rb0 = rebuild.get("inicio_pared")
            rb_end_all = max((t for _, t, _ in rb_acks), default=None)
            rb_total = (rb_end_all - (rebuild["enviado"] - rebuild["principal_s"])) if rb_end_all else None
            lat, ts = m["lat_ms"], m["t_sched"]
            ans = ~np.isnan(lat)
            if t_rb0 and rb_total:
                during = ans & (ts >= t_rb0) & (ts < t_rb0 + rb_total)
                before = ans & (ts < t_rb0)
                after = ans & (ts >= t_rb0 + rb_total)
            else:
                during = before = after = np.zeros_like(ans)
            finals = [f for p in eps for f in p.final]
            final_ok = [100.0 * float(np.mean(f[1] == D[min(f[2], D.shape[0] - 1)])) for f in finals]
            desfasadas = sum(1 for f in finals if f[2] != n_pub)
            r_err = Counter()
            for f in finals:
                r_err.update(f[3])
            pct = e8.pct
            row = {"carga": carga, "n": args.n, "rep": rep, **cfg, "capacidad_fase_a_por_s": capacity,
                   "ritmo_aguanto_por_s": ok_rate and round(ok_rate, 1),
                   "ritmo_saturacion_por_s": sat_rate and round(sat_rate, 1), "ritmo_fase_b_por_s": round(b_rate, 1),
                   **j,
                   "p95_antes_reacomodo_ms": pct(lat[before], 95), "p95_durante_reacomodo_ms": pct(lat[during], 95),
                   "p95_despues_reacomodo_ms": pct(lat[after], 95),
                   "cambios_enviados": n_pub, "cambios_sin_acuse_de_todas": perdidos,
                   "ventana_p50_ms": pct(ventana, 50), "ventana_p95_ms": pct(ventana, 95),
                   "ventana_max_ms": round(max(ventana), 3) if ventana else "",
                   # en modo repetidor un acuse es de un nodo completo; en directo, de una copia
                   "acuse_uno_p50_ms": pct(unico, 50),
                   "reparto_local_p50_ms": pct(local_ms, 50), "reparto_local_p95_ms": pct(local_ms, 95),
                   "aplicar_cambio_copia_p50_ms": pct(apply_ms, 50),
                   "reacomodo_principal_s": round(rebuild.get("principal_s", float("nan")), 3),
                   "reacomodo_hasta_ultima_copia_s": round(rb_total, 3) if rb_total else "",
                   "reacomodo_aplicar_copia_s": round(st.median([x[2] for x in rb_acks]) / 1e3, 3) if rb_acks else "",
                   "final_ok_min_pct": round(min(final_ok), 3) if final_ok else "", "copias_respondieron_final": len(finals),
                   "copias_desfasadas": desfasadas,
                   "errores_copias": sum(r_err.values()), "errores_principal": sum(w_err.values())}
            change_rows.append(row)
            details.append({"rep": rep, **cfg, "errores_copias": dict(r_err), "errores_principal": dict(w_err)})
            log(f"{label} fase B: {j['respondidas_por_s']}/s a {b_rate:.0f}/s pedidas; p95 "
                f"{row['p95_antes_reacomodo_ms']} -> {row['p95_durante_reacomodo_ms']} (reacomodo) -> "
                f"{row['p95_despues_reacomodo_ms']} ms; ventana p95 {row['ventana_p95_ms']} ms, max "
                f"{row['ventana_max_ms']} ms; reparto local p50 {row['reparto_local_p50_ms']} ms; reacomodo "
                f"{row['reacomodo_principal_s']} s en el principal, {row['reacomodo_hasta_ultima_copia_s']} s hasta "
                f"la ultima copia; inconsistentes {j['inconsistentes']}; final ok {row['final_ok_min_pct']}% "
                f"({len(finals)} copias); errores {row['errores_copias']}/{row['errores_principal']}")
            write_outputs(out_dir, tag, (("escalones", steps_rows), ("cambios", change_rows)))

    for p in nodes_all + [p for v in copies_by_host.values() for p in v] + clis:
        try:
            e8.send_msg(p.sock, ("salir",))
        except OSError:
            pass
    write_outputs(out_dir, tag, (("escalones", steps_rows), ("cambios", change_rows), ("desglose", breakdown_rows)))
    meta = {
        "experimento": "E9", "modo": args.modo, "carga": carga, "n_eventos": args.n, "repeticiones": args.reps,
        "configuraciones": args.configs, "clientes": args.clients, "clientes_por_copia": args.clientes_por_copia, "operacion": args.op,
        "fase_a": {"ritmo_inicial_por_copia": args.rate0, "factor": args.step_factor, "escalon_s": args.step,
                   "calentamiento_s": args.step_warmup, "afinar": args.refine,
                   "saturacion": f"p95 > {args.sat_factor}x primer escalon o > 1% sin respuesta/error",
                   "max_escalones": args.max_steps},
        "fase_b": {"fraccion_capacidad": args.b_fraction, "cambios_por_s": args.wrate, "ventana_s": args.window,
                   "reacomodo_en_fraccion": args.rebuild_at},
        "principal": socket.gethostname(), "red": via,
        "nodos": [p.host for p in nodes_all] or list(copies_by_host),
        "clientes_nodos": dict(Counter(c.host for c in clis)), "detalle": details,
        "fecha_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "cpu_principal": run_e1.cpu_model(), "python": sys.version.split()[0],
        "commit_demo": os.environ.get("DEVAC_COMMIT", "desconocido"), "slurm_job_id": os.environ.get("SLURM_JOB_ID"),
    }
    with open(out_dir / f"{tag}_meta.json", "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2, ensure_ascii=False, default=str)
    log("listo")


def main():
    ap = argparse.ArgumentParser(description="E9: varias computadoras con varias copias en cada una")
    ap.add_argument("papel", choices=["principal", "nodo"])
    ap.add_argument("--rendezvous", required=True, help="carpeta compartida donde el principal deja su direccion")
    ap.add_argument("--modo", choices=["repetidor", "directo"], default="repetidor")
    ap.add_argument("--por-nodo", type=int, default=8, help="(nodo) copias que lanza este nodo: la K mas grande")
    ap.add_argument("--configs", nargs="+", default=["1x1", "1x2", "2x1", "2x2"],
                    help="(principal) configuraciones NODOSxCOPIAS_POR_NODO, en este orden")
    ap.add_argument("--out-dir", default=".")
    ap.add_argument("--n", type=int, default=2000)
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--clients", type=int, default=32, help="procesos cliente en total")
    ap.add_argument("--clientes-por-copia", type=int, default=8,
                    help="clientes que le piden a cada copia; se usan min(clientes, este numero x copias)")
    ap.add_argument("--rate0", type=float, default=200.0, help="ritmo del primer escalon, por copia (solicitudes/s)")
    ap.add_argument("--step-factor", type=float, default=1.5)
    ap.add_argument("--step", type=float, default=30.0, help="segundos de cada escalon")
    ap.add_argument("--step-warmup", type=float, default=5.0)
    ap.add_argument("--max-steps", type=int, default=14)
    ap.add_argument("--refine", type=int, default=3)
    ap.add_argument("--sat-factor", type=float, default=10.0)
    ap.add_argument("--grace", type=float, default=3.0)
    ap.add_argument("--client-lag-ms", type=float, default=50.0)
    ap.add_argument("--b-fraction", type=float, default=0.5)
    ap.add_argument("--b-warmup", type=float, default=10.0)
    ap.add_argument("--window", type=float, default=60.0)
    ap.add_argument("--wrate", type=float, default=20.0)
    ap.add_argument("--rebuild-at", type=float, default=0.5)
    ap.add_argument("--op", choices=["toggle", "update", "add", "remove"], default="toggle")
    ap.add_argument("--theta", type=float, default=0.3)
    ap.add_argument("--pool", type=int, default=400)
    ap.add_argument("--data-seed", type=int, default=1)
    ap.add_argument("--desglose", nargs="+", type=float, default=None)
    ap.add_argument("--ping-n", type=int, default=2000)
    ap.add_argument("--wait-peers", type=float, default=7200.0)
    args = ap.parse_args()
    {"principal": role_primary, "nodo": role_node}[args.papel](args)


if __name__ == "__main__":
    main()
