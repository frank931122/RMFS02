from __future__ import annotations

import math
import random
import sys
import time
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

# ------------------------------------------------------------
# Make sibling imports robust (run from repo root or pythonProject5)
# ------------------------------------------------------------
_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

# ------------------------------------------------------------
# Optional dependency: gurobipy (for per-stage ERRRP MIP)
# ------------------------------------------------------------
try:
    import gurobipy as gp  # type: ignore
    from gurobipy import GRB  # type: ignore

    _HAS_GUROBI = True
except Exception:
    gp = None
    GRB = None
    _HAS_GUROBI = False


# ------------------------------------------------------------
# Project structure: InitialSolution (safe fallback)
# ------------------------------------------------------------
try:
    # prefer local-style import (when pythonProject5 is on sys.path)
    from solution_exports.solution_structures import InitialSolution  # type: ignore
except Exception:
    try:
        # fallback (when pythonProject5 is treated as a package)
        from pythonProject5.solution_exports.solution_structures import InitialSolution  # type: ignore
    except Exception:

        @dataclass
        class InitialSolution:
            routes: Dict[int, List[int]]
            shelf_seq: Dict[int, List[int]]
            place: Dict[int, int]


# ------------------------------------------------------------
# Config
# ------------------------------------------------------------
@dataclass
class ERHConfig:
    Q: int = 3                       # racks decided per stage
    D_setup: float = 2.0             # workstation setup time (flat)
    store_cand_k: int = 30           # candidate storage cells per returning rack for stage MIP
    errrp_time_limit: float = 10.0   # seconds
    use_gurobi: bool = True
    seed: int = 0
    verbose: bool = False


@dataclass
class SAConfig:
    enable: bool = True
    time_limit: float = 60.0     # seconds (paper uses 1800; you can set larger)
    T0: float = 1.0              # initial temperature
    Tmin: float = 0.01           # stopping temperature
    cool: float = 0.9            # temperature multiplier per epoch
    epoch_init: int = 10         # Θ_I
    learn_alpha: float = 0.15    # α
    seed: int = 0
    verbose: bool = False


# ------------------------------------------------------------
# Helpers: shelf_seq fixed construction (deterministic)
# ------------------------------------------------------------
def build_fixed_shelf_seq_from_ws(
    *,
    task_shelf_mapping: Dict[int, object],
    ws_fixed_seq: Dict[int, List[int]],
    shelf_ids: List[int],
    tasks: Set[int],
) -> Dict[int, List[int]]:
    """
    Build deterministic shelf order from:
      - task -> shelf mapping
      - global workstation fixed order (ws_fixed_seq)
    Missing tasks are appended by task id within their shelf chain.
    """
    out: Dict[int, List[int]] = {int(c): [] for c in shelf_ids}
    seen: Set[int] = set()
    task_set = set(int(j) for j in tasks)

    def _safe_chain(j: int) -> Optional[int]:
        v = task_shelf_mapping.get(int(j), None)
        try:
            if v is None:
                return None
            return int(v)
        except Exception:
            return None

    for ws in sorted(int(w) for w in ws_fixed_seq.keys()):
        for j_raw in (ws_fixed_seq.get(int(ws), []) or []):
            j = int(j_raw)
            if (j in seen) or (j not in task_set):
                continue
            c = _safe_chain(j)
            if c is None:
                continue
            out.setdefault(int(c), []).append(int(j))
            seen.add(int(j))

    for j in sorted(task_set):
        if j in seen:
            continue
        c = _safe_chain(j)
        if c is None:
            continue
        out.setdefault(int(c), []).append(int(j))
        seen.add(int(j))

    return out


def rebuild_shelf_seq_from_routes(
    *,
    routes: Dict[int, List[int]],
    task_shelf_mapping: Dict[int, object],
) -> Dict[int, List[int]]:
    """
    Rebuild shelf sequences by task first-appearance order in routes.
    This keeps shelf chains consistent with actual execution order.
    """
    rank: Dict[int, Tuple[int, int, int]] = {}
    agvs = sorted(int(r) for r in routes.keys())
    agv_rank = {int(r): int(i) for i, r in enumerate(agvs)}

    for r in agvs:
        seq = routes.get(int(r), []) or []
        for pos, j_raw in enumerate(seq):
            j = int(j_raw)
            cur = (int(pos), int(agv_rank[int(r)]), int(j))
            old = rank.get(int(j), None)
            if old is None or cur < old:
                rank[int(j)] = cur

    out: Dict[int, List[int]] = defaultdict(list)
    for j_raw, c_raw in task_shelf_mapping.items():
        try:
            j = int(j_raw)
            c = int(c_raw)
        except Exception:
            continue
        if int(j) in rank:
            out[int(c)].append(int(j))

    for c in list(out.keys()):
        out[int(c)].sort(key=lambda jj: rank.get(int(jj), (10**9, 10**9, int(jj))))

    return {int(c): [int(x) for x in seq] for c, seq in out.items()}


# ------------------------------------------------------------
# Distance access (robust)
# ------------------------------------------------------------
def _coord_dist(a: int, b: int, S: Dict[int, Tuple[int, int]]) -> float:
    ca = S.get(int(a), None)
    cb = S.get(int(b), None)
    if ca is None or cb is None:
        return 0.0
    return float(abs(int(ca[0]) - int(cb[0])) + abs(int(ca[1]) - int(cb[1])))


def d_s_s(a: int, b: int, dss: Dict[Tuple[int, int], float], S: Dict[int, Tuple[int, int]]) -> float:
    try:
        return float(dss[(int(a), int(b))])
    except Exception:
        return _coord_dist(a, b, S)


def d_s_pi(s: int, j: int, dsp: Dict[Tuple[int, int], float]) -> float:
    try:
        return float(dsp[(int(s), int(j))])
    except Exception:
        return 0.0


def d_pi_s(j: int, s: int, dps: Dict[Tuple[int, int], float]) -> float:
    try:
        return float(dps[(int(j), int(s))])
    except Exception:
        return 0.0


# ------------------------------------------------------------
# Stage record (for SA overrides)
# ------------------------------------------------------------
@dataclass
class StagePlan:
    stage_index: int
    F: List[int]                       # returning tasks
    W: List[int]                       # newly fetched tasks
    open_cells_before: Tuple[int, ...] # snapshot for operator o2
    place_map: Dict[int, int]          # i -> storage cell
    next_map: Dict[int, Optional[int]] # i -> j (or None)


# ------------------------------------------------------------
# Select next tasks W_l (paper's logic + feasibility-aware selection)
# ------------------------------------------------------------
def _remaining_tasks(ws_fixed_seq: Dict[int, List[int]], ws_ptr: Dict[int, int]) -> int:
    total = 0
    for k, seq in ws_fixed_seq.items():
        total += max(0, len(seq) - int(ws_ptr.get(int(k), 0)))
    return total


def _select_W_tasks_feasible(
    *,
    ws_fixed_seq: Dict[int, List[int]],
    ws_ptr: Dict[int, int],
    ws_end: Dict[int, float],
    m: int,
    is_feasible_task,
) -> List[int]:
    """
    从 ws_fixed_seq 的“队头任务”里挑最多 m 个。
    关键：只挑选 is_feasible_task(j)=True 的任务，且只有真正选中时才推进 ws_ptr。
    这样就不需要任何 rollback。
    """
    ws_ids = sorted(int(k) for k in ws_fixed_seq.keys())
    W: List[int] = []
    chosen_ws: Set[int] = set()

    restarted = 0
    while len(W) < int(m):
        candidates = [
            k for k in ws_ids
            if ws_ptr.get(int(k), 0) < len(ws_fixed_seq[int(k)])
            and int(k) not in chosen_ws
        ]
        if not candidates:
            if restarted >= 1:
                break
            chosen_ws.clear()
            restarted += 1
            continue

        # 选最早结束的工作站
        k = min(candidates, key=lambda kk: (float(ws_end.get(int(kk), 0.0)), int(kk)))
        idx = int(ws_ptr.get(int(k), 0))
        j = int(ws_fixed_seq[int(k)][idx])

        if bool(is_feasible_task(int(j))):
            W.append(int(j))
            ws_ptr[int(k)] = idx + 1

        chosen_ws.add(int(k))

    return W


# ------------------------------------------------------------
# ERRRP stage solver (idle-time objective) with Gurobi
# 说明：当前 MIP 只支持“W 里的 rack 已在库位”的情况。
# 若 W 里包含“本阶段 returning rack”，会自动回退到 greedy。
# ------------------------------------------------------------
def _solve_errrp_stage_idle_gurobi(
    *,
    F_pair: List[int],
    W: List[int],
    open_cells: List[int],
    q_of_task: Dict[int, float],            # q_i for returning tasks
    rack_loc: Dict[int, Optional[int]],     # rack -> current storage cell (None if out)
    task_shelf_mapping: Dict[int, object],  # task -> rack
    pi: Dict[int, int],
    D: Dict[int, float],
    ws_end_before: Dict[int, float],
    ws_pos: Dict[int, int],
    S_coords: Dict[int, Tuple[int, int]],
    d_s_pi_tbl: Dict[Tuple[int, int], float],
    d_pi_s_tbl: Dict[Tuple[int, int], float],
    d_s_s_tbl: Dict[Tuple[int, int], float],
    cfg: ERHConfig,
) -> Tuple[Dict[int, int], Dict[int, int]]:
    """
    Return:
      place_map: i -> storage cell
      pair_map : i -> j
    """
    if not _HAS_GUROBI or gp is None:
        raise RuntimeError("Gurobi is not available")

    F_pair = [int(x) for x in F_pair]
    W = [int(x) for x in W]
    if not F_pair or not W:
        return {}, {}

    # IMPORTANT: MIP assumes each W task rack is already in storage.
    for j in W:
        rack_raw = task_shelf_mapping.get(int(j), None)
        if rack_raw is None:
            raise ValueError(f"task {j} has no shelf mapping")
        rack = int(rack_raw)
        if rack_loc.get(rack, None) is None:
            raise RuntimeError("MIP skipped: W contains rack not in storage (returning-in-stage not supported).")

    # Candidate storage cells per returning rack: nearest to its picking station
    open_set = [int(s) for s in open_cells]
    cand_S: Dict[int, List[int]] = {}
    for i in F_pair:
        ranked = sorted(open_set, key=lambda s: d_pi_s(i, s, d_pi_s_tbl))
        cand = ranked[: min(len(ranked), max(5, int(cfg.store_cand_k)))]
        cand_S[i] = cand if cand else ranked[: min(len(ranked), 10)]

    # predecessor mapping among W tasks per workstation (within this stage)
    W_by_ws: Dict[int, List[int]] = {}
    for j in W:
        W_by_ws.setdefault(int(pi[j]), []).append(int(j))
    for ws in W_by_ws:
        W_by_ws[ws].sort(key=lambda jj: ws_pos.get(int(jj), 10**9))

    prev_in_stage: Dict[int, Optional[int]] = {}
    for ws, lst in W_by_ws.items():
        for t, j in enumerate(lst):
            prev_in_stage[j] = lst[t - 1] if t > 0 else None

    # omega_j (current storage location of rack for task j)
    omega: Dict[int, int] = {}
    for j in W:
        rack = int(task_shelf_mapping[int(j)])
        s0 = rack_loc.get(rack, None)
        if s0 is None:
            raise ValueError(f"task {j} requires rack {rack} but rack is not in storage now")
        omega[j] = int(s0)

    M = 1e6

    m = gp.Model("ERRRP_idle")
    m.Params.OutputFlag = 0
    m.Params.TimeLimit = float(cfg.errrp_time_limit)

    # x[i,j,s]
    x = {}
    for i in F_pair:
        for j in W:
            for s in cand_S[i]:
                x[(i, j, s)] = m.addVar(vtype=GRB.BINARY, name=f"x_{i}_{j}_{s}")

    # Continuous times
    g = {i: m.addVar(lb=0.0, vtype=GRB.CONTINUOUS, name=f"g_{i}") for i in F_pair}
    h = {j: m.addVar(lb=0.0, vtype=GRB.CONTINUOUS, name=f"h_{j}") for j in W}
    p = {j: m.addVar(lb=0.0, vtype=GRB.CONTINUOUS, name=f"p_{j}") for j in W}
    q = {j: m.addVar(lb=0.0, vtype=GRB.CONTINUOUS, name=f"q_{j}") for j in W}
    idle = {j: m.addVar(lb=0.0, vtype=GRB.CONTINUOUS, name=f"idle_{j}") for j in W}

    # each i chooses one (j,s)
    for i in F_pair:
        m.addConstr(gp.quicksum(x[(i, j, s)] for j in W for s in cand_S[i] if (i, j, s) in x) == 1)

    # each j assigned once
    for j in W:
        m.addConstr(
            gp.quicksum(
                x[(i, j, s)]
                for i in F_pair
                for s in cand_S[i]
                if (i, j, s) in x
            )
            == 1
        )

    # each storage cell used at most once
    for s in open_set:
        m.addConstr(
            gp.quicksum(
                x[(i, j, s)]
                for i in F_pair
                for j in W
                if (i, j, s) in x
            )
            <= 1
        )

    # g_i >= q_i + d_pi_i_s  (activated by x)
    for i in F_pair:
        qi = float(q_of_task[i])
        for j in W:
            for s in cand_S[i]:
                if (i, j, s) not in x:
                    continue
                m.addConstr(g[i] >= qi + d_pi_s(i, s, d_pi_s_tbl) - M * (1 - x[(i, j, s)]))

    # h_j >= g_i + d_s_omega_j (activated by x)
    for i in F_pair:
        for j in W:
            oj = omega[j]
            for s in cand_S[i]:
                if (i, j, s) not in x:
                    continue
                m.addConstr(h[j] >= g[i] + d_s_s(s, oj, d_s_s_tbl, S_coords) - M * (1 - x[(i, j, s)]))

    # Arrival constraint: p_j >= h_j + d_omega_pi + D_setup
    for j in W:
        oj = omega[j]
        m.addConstr(p[j] >= h[j] + d_s_pi(oj, j, d_s_pi_tbl) + float(cfg.D_setup))

    # Workstation sequencing
    for j in W:
        ws = int(pi[j])
        prev_j = prev_in_stage.get(j, None)
        if prev_j is None:
            m.addConstr(p[j] >= float(ws_end_before.get(ws, 0.0)) + float(cfg.D_setup))
            m.addConstr(idle[j] >= p[j] - float(ws_end_before.get(ws, 0.0)))
        else:
            m.addConstr(p[j] >= q[int(prev_j)] + float(cfg.D_setup))
            m.addConstr(idle[j] >= p[j] - q[int(prev_j)])

    # q_j = p_j + D_j
    for j in W:
        m.addConstr(q[j] == p[j] + float(D[j]))

    # Objective: minimize sum idle time
    m.setObjective(gp.quicksum(idle[j] for j in W), GRB.MINIMIZE)
    m.optimize()

    if int(m.SolCount) <= 0:
        raise RuntimeError("ERRRP stage infeasible or no solution found within time limit")

    place_map: Dict[int, int] = {}
    pair_map: Dict[int, int] = {}
    used_j: Set[int] = set()

    for i in F_pair:
        chosen = None
        for j in W:
            for s in cand_S[i]:
                v = x.get((i, j, s), None)
                if v is None:
                    continue
                if float(v.X) > 0.5:
                    chosen = (j, s)
                    break
            if chosen is not None:
                break
        if chosen is None:
            raise RuntimeError("ERRRP: cannot decode solution")
        j, s = chosen
        place_map[int(i)] = int(s)
        pair_map[int(i)] = int(j)
        used_j.add(int(j))

    if len(used_j) != len(W):
        raise RuntimeError("ERRRP: assignment is not bijective on tasks W")

    return place_map, pair_map


# ------------------------------------------------------------
# Execute one stage assignment -> update times/state
# ------------------------------------------------------------
def _execute_stage(
    *,
    F: List[int],
    W: List[int],
    r_of_task: Dict[int, int],
    q_of_task: Dict[int, float],
    place_map: Dict[int, int],
    pair_map: Dict[int, Optional[int]],
    open_cells: Set[int],
    rack_loc: Dict[int, Optional[int]],
    ws_end: Dict[int, float],
    ws_pos: Dict[int, int],
    pi: Dict[int, int],
    D: Dict[int, float],
    task_shelf_mapping: Dict[int, object],
    S_coords: Dict[int, Tuple[int, int]],
    d_s_pi_tbl: Dict[Tuple[int, int], float],
    d_pi_s_tbl: Dict[Tuple[int, int], float],
    d_s_s_tbl: Dict[Tuple[int, int], float],
    cfg: ERHConfig,
    routes: Dict[int, List[int]],
) -> Dict[int, float]:
    """
    Apply decisions:
      - store each returning rack i to place_map[i]
      - then the robot goes to execute pair_map[i] if not None
    Update open_cells, rack_loc, ws_end, routes, q_of_task, r_of_task.
    Return q_new for newly created tasks.
    """
    F = [int(x) for x in F]
    W = [int(x) for x in W]

    open_before = set(open_cells)
    ws_end_before = {int(k): float(v) for k, v in ws_end.items()}

    # 1) apply storage decisions (rack returns to storage)
    for i in F:
        s_raw = place_map.get(int(i), None)
        if s_raw is None:
            # Safety fallback: if stage planner missed i, pick nearest currently open cell.
            if open_before:
                s_raw = min(open_before, key=lambda ss: d_pi_s(i, ss, d_pi_s_tbl))
                place_map[int(i)] = int(s_raw)
            else:
                raise RuntimeError("No open cells to store returning racks")
        s = int(s_raw)
        if s not in open_before:
            # hard fallback
            if open_before:
                s = min(open_before)
                place_map[i] = s
            else:
                raise RuntimeError("No open cells to store returning racks")
        open_before.remove(s)
        open_cells.discard(s)

        rack_raw = task_shelf_mapping.get(int(i), None)
        if rack_raw is None:
            raise ValueError(f"returning task {i} has no shelf mapping")
        rack = int(rack_raw)
        rack_loc[rack] = s  # rack now in storage at s

    # 2) compute g_i and h_j (pickup time) for assigned new tasks
    g_i: Dict[int, float] = {}
    h_j: Dict[int, float] = {}

    for i in F:
        s = int(place_map[i])
        qi = float(q_of_task[i])
        g_i[i] = qi + d_pi_s(i, s, d_pi_s_tbl)

    for i in F:
        j = pair_map.get(i, None)
        if j is None:
            continue
        j = int(j)
        rack_raw = task_shelf_mapping.get(j, None)
        if rack_raw is None:
            raise ValueError(f"new task {j} has no shelf mapping")
        rack = int(rack_raw)
        omega = rack_loc.get(rack, None)
        if omega is None:
            raise ValueError(f"new task {j} requires rack {rack} but rack is not in storage")
        s_return = int(place_map[i])
        h_j[j] = float(g_i[i]) + d_s_s(s_return, int(omega), d_s_s_tbl, S_coords)

    # 3) workstation sequencing: compute p/q for W tasks
    q_new: Dict[int, float] = {}

    W_by_ws: Dict[int, List[int]] = {}
    for j in W:
        W_by_ws.setdefault(int(pi[j]), []).append(int(j))
    for ws in W_by_ws:
        W_by_ws[ws].sort(key=lambda jj: ws_pos.get(int(jj), 10**9))

    for ws, lst in W_by_ws.items():
        prev_end = float(ws_end_before.get(int(ws), 0.0))
        for j in lst:
            if int(j) not in h_j:
                raise KeyError(int(j))  # should never happen after A+B+C
            rack = int(task_shelf_mapping[j])
            omega = rack_loc.get(rack, None)
            if omega is None:
                raise ValueError(f"task {j} rack {rack} is not in storage when computing arrival")
            arrival = float(h_j[j]) + d_s_pi(int(omega), int(j), d_s_pi_tbl)
            p = max(arrival, prev_end) + float(cfg.D_setup)
            qv = p + float(D[j])
            prev_end = qv
            q_new[j] = qv
        ws_end[int(ws)] = prev_end

    # 4) pickup new racks -> free omega cells -> mark rack out; create ongoing tasks
    for i in F:
        j = pair_map.get(i, None)
        if j is None:
            continue
        j = int(j)
        r = int(r_of_task[i])
        routes.setdefault(r, []).append(j)
        r_of_task[j] = r
        q_of_task[j] = float(q_new[j])

        rack = int(task_shelf_mapping[j])
        omega = rack_loc.get(rack, None)
        if omega is None:
            continue
        open_cells.add(int(omega))
        rack_loc[rack] = None

    return q_new


# ------------------------------------------------------------
# ERH core: build a full solution + stage plans + simulated makespan
# ------------------------------------------------------------
def solve_ERH(
    *,
    evaluator: Any,
    task_shelf_mapping: Dict[int, object],
    ws_fixed_seq: Dict[int, List[int]],
    shelf_ids: List[int],
    cfg: Optional[ERHConfig] = None,
    stage_overrides: Optional[Dict[int, StagePlan]] = None,
) -> Tuple[InitialSolution, float, List[StagePlan]]:
    """
    Rolling-horizon ERH.
    Returns:
      (solution, simulated_makespan, stage_plans)
    """
    cfg = cfg or ERHConfig()
    rng = random.Random(int(cfg.seed))

    # --- pull data from evaluator ---
    J: Set[int] = set(int(x) for x in getattr(evaluator, "J"))
    pi: Dict[int, int] = {int(k): int(v) for k, v in (getattr(evaluator, "pi", {}) or {}).items()}
    D: Dict[int, float] = {int(k): float(v) for k, v in (getattr(evaluator, "D", {}) or {}).items()}
    S_coords: Dict[int, Tuple[int, int]] = {int(s): tuple(v) for s, v in (getattr(evaluator, "S", {}) or {}).items()}
    d_s_pi_tbl = getattr(evaluator, "d_s_pi", {}) or {}
    d_pi_s_tbl = getattr(evaluator, "d_pi_s", {}) or {}
    d_s_s_tbl = getattr(evaluator, "d_s_s", {}) or {}

    shelf_data = getattr(evaluator, "shelf_data", None) or getattr(evaluator, "shelf_init", None) or {}
    shelf_data = {int(k): int(v) for k, v in shelf_data.items()}

    agv_data = getattr(evaluator, "agv_data", None) or getattr(evaluator, "agv_init", None) or {}
    agv_data = {int(k): int(v) for k, v in agv_data.items()}

    R_ids = sorted(agv_data.keys())
    ws_ids = sorted(int(k) for k in ws_fixed_seq.keys())

    # --- fixed shelf sequence for evaluator ---
    shelf_seq = build_fixed_shelf_seq_from_ws(
        task_shelf_mapping=task_shelf_mapping,
        ws_fixed_seq=ws_fixed_seq,
        shelf_ids=[int(x) for x in shelf_ids],
        tasks=J,
    )

    # --- ws_pos for ordering tasks inside a workstation ---
    ws_pos: Dict[int, int] = {}
    for ws, seq in ws_fixed_seq.items():
        for idx, j in enumerate(seq):
            ws_pos[int(j)] = idx

    # --- init rack locations and open cells ---
    rack_loc: Dict[int, Optional[int]] = {int(c): int(shelf_data[int(c)]) for c in shelf_data}
    occupied = set(int(v) for v in shelf_data.values())
    open_cells: Set[int] = set(int(s) for s in S_coords.keys()) - occupied

    # --- state: ws pointers and end times ---
    ws_ptr: Dict[int, int] = {int(ws): 0 for ws in ws_ids}
    ws_end: Dict[int, float] = {int(ws): 0.0 for ws in ws_ids}

    # --- routes and task->robot/time bookkeeping ---
    routes: Dict[int, List[int]] = {int(r): [] for r in R_ids}
    r_of_task: Dict[int, int] = {}
    q_of_task: Dict[int, float] = {}

    # --- ongoing tasks: list of (q, ws, task, robot) ---
    ongoing: List[Tuple[float, int, int, int]] = []

    # ------------------------------------------------------------
    # Stage l=0: assign the first R tasks evenly to workstations (paper)
    # ------------------------------------------------------------
    K = max(1, len(ws_ids))
    R = len(R_ids)
    base = R // K
    extra = R % K

    initial_tasks: List[int] = []
    for idx, ws in enumerate(ws_ids):
        take = base + (1 if idx < extra else 0)
        seq = ws_fixed_seq.get(ws, []) or []
        take = min(int(take), len(seq))
        initial_tasks.extend(int(x) for x in seq[:take])
        ws_ptr[ws] = take

    for rid, j in zip(R_ids, initial_tasks):
        j = int(j)
        if j not in J:
            continue
        routes[int(rid)].append(j)
        r_of_task[j] = int(rid)

        rack = int(task_shelf_mapping[j])
        omega = rack_loc.get(rack, None)
        if omega is None:
            raise ValueError(f"Initial task {j} needs rack {rack} but rack not in storage.")
        r0 = int(agv_data[int(rid)])
        h = d_s_s(r0, int(omega), d_s_s_tbl, S_coords)
        arrival = float(h) + d_s_pi(int(omega), j, d_s_pi_tbl)
        ws = int(pi[j])
        p = max(arrival, float(ws_end.get(ws, 0.0))) + float(cfg.D_setup)
        q = p + float(D[j])

        ws_end[ws] = q
        q_of_task[j] = q

        open_cells.add(int(omega))
        rack_loc[rack] = None

        ongoing.append((q, ws, j, int(rid)))

    # ------------------------------------------------------------
    # Stage l>=1: solve ERRRP iteratively
    # ------------------------------------------------------------
    stage_plans: List[StagePlan] = []
    stage_idx = 1

    while ongoing:
        # ========== 改动 B：每阶段开始重建 open_cells（防漂移）==========
        occupied_now = set(int(v) for v in rack_loc.values() if v is not None)
        open_cells = set(int(s) for s in S_coords.keys()) - occupied_now

        ongoing.sort(key=lambda t: (float(t[0]), int(t[1]), int(t[2])))

        # 存储位不够就别取太多 returning tasks
        Q_now = min(int(cfg.Q), len(ongoing), len(open_cells) if open_cells else 0)
        if Q_now <= 0:
            break

        F = [int(t[2]) for t in ongoing[:Q_now]]
        open_before_tuple = tuple(sorted(open_cells))

        # returning racks in this stage
        returning_racks: Set[int] = set()
        for i in F:
            rack_raw = task_shelf_mapping.get(int(i), None)
            if rack_raw is None:
                continue
            try:
                returning_racks.add(int(rack_raw))
            except Exception:
                pass

        # ========== 改动 A：用可行 W 选择（不 rollback）==========
        rem = _remaining_tasks(ws_fixed_seq, ws_ptr)
        m = min(len(F), rem)

        def _is_feasible_task(j: int) -> bool:
            rack_raw = task_shelf_mapping.get(int(j), None)
            if rack_raw is None:
                return False
            try:
                rack = int(rack_raw)
            except Exception:
                return False
            return (rack_loc.get(rack, None) is not None) or (rack in returning_racks)

        W = _select_W_tasks_feasible(
            ws_fixed_seq=ws_fixed_seq,
            ws_ptr=ws_ptr,
            ws_end=ws_end,
            m=m,
            is_feasible_task=_is_feasible_task,
        )

        place_map: Dict[int, int] = {}
        next_map: Dict[int, Optional[int]] = {int(i): None for i in F}

        # If stage override exists, use it
        ov = stage_overrides.get(stage_idx) if stage_overrides else None
        if ov is not None:
            used_s: Set[int] = set()
            used_j: Set[int] = set()
            open_set = set(open_cells)
            valid_W = set(int(x) for x in W)

            for i in F:
                s = ov.place_map.get(int(i), None)
                j = ov.next_map.get(int(i), None)

                if s is not None and int(s) in open_set and int(s) not in used_s:
                    place_map[int(i)] = int(s)
                    used_s.add(int(s))

                if j is not None and int(j) in valid_W and int(j) not in used_j:
                    next_map[int(i)] = int(j)
                    used_j.add(int(j))

            for i in F:
                if i in place_map:
                    continue
                if not open_set - used_s:
                    raise RuntimeError("No open storage cells left in override stage.")
                s = min(open_set - used_s, key=lambda ss: d_pi_s(i, ss, d_pi_s_tbl))
                place_map[i] = int(s)
                used_s.add(int(s))

            free_is = [i for i in F if next_map.get(i, None) is None]
            free_js = [j for j in W if j not in used_j]
            for i, j in zip(free_is, free_js):
                next_map[i] = int(j)

        else:
            # Normal ERH stage
            open_list = sorted(open_cells)
            ws_end_before = {int(k): float(v) for k, v in ws_end.items()}

            # Pair only |W| robots
            F_pair = F[: len(W)]

            solved = False
            if F_pair and W and cfg.use_gurobi and _HAS_GUROBI:
                try:
                    pm, pr = _solve_errrp_stage_idle_gurobi(
                        F_pair=F_pair,
                        W=W,
                        open_cells=open_list,
                        q_of_task=q_of_task,
                        rack_loc=rack_loc,
                        task_shelf_mapping=task_shelf_mapping,
                        pi=pi,
                        D=D,
                        ws_end_before=ws_end_before,
                        ws_pos=ws_pos,
                        S_coords=S_coords,
                        d_s_pi_tbl=d_s_pi_tbl,
                        d_pi_s_tbl=d_pi_s_tbl,
                        d_s_s_tbl=d_s_s_tbl,
                        cfg=cfg,
                    )
                    for i in pm:
                        place_map[i] = pm[i]
                    for i in pr:
                        next_map[i] = pr[i]
                    solved = True
                except Exception:
                    solved = False

            if solved:
                # Stage MIP only decides F_pair; all returning tasks in F still need storage cells.
                used_s: Set[int] = set(int(v) for v in place_map.values())
                for i in F:
                    ii = int(i)
                    if ii in place_map:
                        continue
                    avail = open_cells - used_s
                    if not avail:
                        solved = False
                        break
                    s = min(avail, key=lambda ss: d_pi_s(ii, ss, d_pi_s_tbl))
                    place_map[ii] = int(s)
                    used_s.add(int(s))

                # Hard safety: ensure every j in W has an assigned robot.
                if solved:
                    assigned_j = set(int(v) for v in next_map.values() if v is not None)
                    missing = [int(j) for j in W if int(j) not in assigned_j]
                    if missing:
                        free_is = [int(i) for i in F if next_map.get(int(i), None) is None]
                        for j in missing:
                            if not free_is:
                                solved = False
                                break
                            i = free_is.pop()
                            next_map[int(i)] = int(j)

            if not solved:
                place_map.clear()
                next_map = {int(i): None for i in F}
                # -------- fallback greedy --------
                # 1) assign return cells for ALL F greedily
                used_s: Set[int] = set()
                for i in F:
                    if not (open_cells - used_s):
                        raise RuntimeError("No open storage cells left to store returning racks.")
                    s = min(open_cells - used_s, key=lambda ss: d_pi_s(i, ss, d_pi_s_tbl))
                    place_map[int(i)] = int(s)
                    used_s.add(int(s))

                # ========== 改动 C：支持“本阶段 returning rack”给 W 用（omega=place_map[ret_i]）==========
                returning_task_by_rack: Dict[int, int] = {}
                for i in F:
                    rack_raw = task_shelf_mapping.get(int(i), None)
                    if rack_raw is None:
                        continue
                    try:
                        returning_task_by_rack[int(rack_raw)] = int(i)
                    except Exception:
                        pass

                remaining_j = set(int(x) for x in W)

                # 2) assign tasks to robots greedily by minimal (return+pickup+forward) distance
                for i in F_pair:
                    best = None
                    s = int(place_map[i])

                    for j in list(remaining_j):
                        rack = int(task_shelf_mapping[j])
                        omega = rack_loc.get(rack, None)

                        if omega is None:
                            ret_i = returning_task_by_rack.get(int(rack), None)
                            if ret_i is not None:
                                omega = place_map.get(int(ret_i), None)

                        if omega is None:
                            continue

                        cost = (
                            d_pi_s(i, s, d_pi_s_tbl)
                            + d_s_s(s, int(omega), d_s_s_tbl, S_coords)
                            + d_s_pi(int(omega), j, d_s_pi_tbl)
                        )
                        if best is None or cost < best[0]:
                            best = (cost, int(j))

                    if best is None:
                        continue

                    next_map[int(i)] = int(best[1])
                    remaining_j.remove(int(best[1]))

                # 3) ensure every j in W is assigned (hard safety to kill KeyError forever)
                assigned_j = set(int(v) for v in next_map.values() if v is not None)
                missing = [int(j) for j in W if int(j) not in assigned_j]
                if missing:
                    free_is = [int(i) for i in F if next_map.get(int(i), None) is None]
                    for j in missing:
                        if not free_is:
                            break
                        i = free_is.pop()
                        next_map[int(i)] = int(j)

        # remove selected F from ongoing
        F_set = set(F)
        ongoing = [t for t in ongoing if int(t[2]) not in F_set]

        # execute
        _ = _execute_stage(
            F=F,
            W=W,
            r_of_task=r_of_task,
            q_of_task=q_of_task,
            place_map=place_map,
            pair_map=next_map,
            open_cells=open_cells,
            rack_loc=rack_loc,
            ws_end=ws_end,
            ws_pos=ws_pos,
            pi=pi,
            D=D,
            task_shelf_mapping=task_shelf_mapping,
            S_coords=S_coords,
            d_s_pi_tbl=d_s_pi_tbl,
            d_pi_s_tbl=d_pi_s_tbl,
            d_s_s_tbl=d_s_s_tbl,
            cfg=cfg,
            routes=routes,
        )

        # add newly created ongoing tasks
        for i in F:
            j = next_map.get(i, None)
            if j is None:
                continue
            j = int(j)
            ws = int(pi[j])
            qv = float(q_of_task[j])
            rid = int(r_of_task[j])
            ongoing.append((qv, ws, j, rid))

        # record stage plan
        stage_plans.append(
            StagePlan(
                stage_index=int(stage_idx),
                F=[int(x) for x in F],
                W=[int(x) for x in W],
                open_cells_before=open_before_tuple,
                place_map={int(k): int(v) for k, v in place_map.items()},
                next_map={int(k): (int(v) if v is not None else None) for k, v in next_map.items()},
            )
        )

        stage_idx += 1

    # place for ALL tasks (each real task will appear in some F)
    place: Dict[int, int] = {}
    for st in stage_plans:
        place.update({int(i): int(s) for i, s in st.place_map.items()})

    sim_ms = max(float(v) for v in ws_end.values()) if ws_end else 0.0

    sol = InitialSolution(
        routes={int(r): [int(x) for x in seq] for r, seq in routes.items()},
        shelf_seq={int(c): [int(x) for x in seq] for c, seq in shelf_seq.items()},
        place={int(j): int(s) for j, s in place.items()},
    )
    return sol, float(sim_ms), stage_plans


# ------------------------------------------------------------
# ERH-SA (paper style): modify one stage then regenerate later stages by ERH
# ------------------------------------------------------------
def solve_ERH_SA(
    *,
    evaluator: Any,
    task_shelf_mapping: Dict[int, object],
    ws_fixed_seq: Dict[int, List[int]],
    shelf_ids: List[int],
    erh_cfg: Optional[ERHConfig] = None,
    sa_cfg: Optional[SAConfig] = None,
) -> Tuple[InitialSolution, float, Dict[str, Any]]:
    erh_cfg = erh_cfg or ERHConfig()
    sa_cfg = sa_cfg or SAConfig()

    cs_sol, cs_fit, cs_stages = solve_ERH(
        evaluator=evaluator,
        task_shelf_mapping=task_shelf_mapping,
        ws_fixed_seq=ws_fixed_seq,
        shelf_ids=shelf_ids,
        cfg=erh_cfg,
        stage_overrides=None,
    )
    bs_sol, bs_fit, bs_stages = cs_sol, cs_fit, cs_stages

    if not sa_cfg.enable or len(cs_stages) <= 1:
        return cs_sol, cs_fit, {"method": "ERH", "sim_makespan": cs_fit}

    rng = random.Random(int(sa_cfg.seed))

    ops = ["o1_swap_storage", "o2_relocate_one", "o3_swap_robots"]
    lam = {op: 0.5 for op in ops}

    T = float(sa_cfg.T0)
    Theta = int(sa_cfg.epoch_init)

    t_start = time.perf_counter()
    it = 0

    def pick_op() -> str:
        total = sum(lam.values())
        x = rng.random() * total
        acc = 0.0
        for op in ops:
            acc += lam[op]
            if x <= acc:
                return op
        return ops[-1]

    while T >= float(sa_cfg.Tmin) and (time.perf_counter() - t_start) <= float(sa_cfg.time_limit):
        epoch_f = []
        improv = {op: 0.0 for op in ops}

        for _ in range(max(1, Theta)):
            if (time.perf_counter() - t_start) > float(sa_cfg.time_limit):
                break

            it += 1
            op = pick_op()

            l = rng.randint(1, len(cs_stages))
            base_stage = cs_stages[l - 1]

            mod_place = dict(base_stage.place_map)
            mod_next = dict(base_stage.next_map)

            if op == "o1_swap_storage":
                if len(base_stage.F) >= 2:
                    i1, i2 = rng.sample(base_stage.F, 2)
                    s1 = mod_place.get(int(i1))
                    s2 = mod_place.get(int(i2))
                    if s1 is not None and s2 is not None:
                        mod_place[int(i1)], mod_place[int(i2)] = int(s2), int(s1)

            elif op == "o2_relocate_one":
                if len(base_stage.F) >= 1:
                    i = rng.choice(base_stage.F)
                    used = set(int(x) for x in mod_place.values())
                    pool = [int(s) for s in base_stage.open_cells_before if int(s) not in used]
                    if pool:
                        mod_place[int(i)] = int(rng.choice(pool))

            else:  # o3_swap_robots
                assigned_pairs = [(i, j) for i, j in mod_next.items() if j is not None]
                if len(assigned_pairs) >= 2:
                    (i1, j1), (i2, j2) = rng.sample(assigned_pairs, 2)
                    mod_next[int(i1)], mod_next[int(i2)] = int(j2), int(j1)

            overrides: Dict[int, StagePlan] = {}
            for st in cs_stages[: l - 1]:
                overrides[int(st.stage_index)] = st
            overrides[int(base_stage.stage_index)] = StagePlan(
                stage_index=int(base_stage.stage_index),
                F=list(base_stage.F),
                W=list(base_stage.W),
                open_cells_before=base_stage.open_cells_before,
                place_map={int(k): int(v) for k, v in mod_place.items()},
                next_map={int(k): (int(v) if v is not None else None) for k, v in mod_next.items()},
            )

            try:
                ns_sol, ns_fit, ns_stages = solve_ERH(
                    evaluator=evaluator,
                    task_shelf_mapping=task_shelf_mapping,
                    ws_fixed_seq=ws_fixed_seq,
                    shelf_ids=shelf_ids,
                    cfg=erh_cfg,
                    stage_overrides=overrides,
                )
            except Exception:
                continue

            delta = float(ns_fit) - float(cs_fit)

            accept = False
            if delta <= 0:
                accept = True
            else:
                prob = math.exp(-delta / max(1e-9, T))
                if rng.random() < prob:
                    accept = True

            if accept:
                if ns_fit < cs_fit:
                    improv[op] += (cs_fit - ns_fit)
                cs_sol, cs_fit, cs_stages = ns_sol, ns_fit, ns_stages

                if cs_fit < bs_fit:
                    bs_sol, bs_fit, bs_stages = cs_sol, cs_fit, cs_stages

            epoch_f.append(float(cs_fit))

        if epoch_f:
            fmax = max(epoch_f)
            fmin = min(epoch_f)

            deltas = [improv[o] for o in ops]
            dmax = max(deltas)
            dmin = min(deltas)

            if dmax > 0 and dmax != dmin:
                for o in ops:
                    lam[o] = (1.0 - float(sa_cfg.learn_alpha)) * lam[o] + float(sa_cfg.learn_alpha) * (
                        (improv[o] - dmin) / (dmax - dmin)
                    )
            elif dmax == dmin:
                for o in ops:
                    lam[o] = (1.0 - float(sa_cfg.learn_alpha)) * lam[o]

            ThetaI = int(sa_cfg.epoch_init)
            if fmax > 1e-9:
                Theta = ThetaI + int(math.floor(ThetaI * (1.0 - math.exp(-(fmax - fmin) / fmax))))
            else:
                Theta = ThetaI

        T *= float(sa_cfg.cool)

        if sa_cfg.verbose:
            print(f"[ERH-SA] T={T:.4f} cs={cs_fit:.2f} bs={bs_fit:.2f} Theta={Theta} lam={lam}")

    return bs_sol, float(bs_fit), {
        "method": "ERH-SA",
        "sim_makespan": float(bs_fit),
        "iters": it,
        "T_end": float(T),
        "op_weights": dict(lam),
    }


# ------------------------------------------------------------
# Two-stage evaluator wrapper (legacy -> build sigma -> event)
# (mirrors main_align_bridge.py idea)
# ------------------------------------------------------------
def build_cell_sigma_from_event_diag(*, diag: dict, J_set: Set[int]) -> Dict[int, List[int]]:
    end_final = diag.get("end_shelf_final", {}) or {}
    arrive_act = diag.get("arrive_cell_act", {}) or {}

    try:
        end2 = {int(k): int(v) for k, v in end_final.items()}
    except Exception:
        end2 = {}
    try:
        arr2 = {int(k): float(v) for k, v in arrive_act.items()}
    except Exception:
        arr2 = {}

    by_cell: Dict[int, List[Tuple[float, int]]] = defaultdict(list)
    for j, s in end2.items():
        jj = int(j)
        if jj not in J_set:
            continue
        if jj not in arr2:
            continue
        by_cell[int(s)].append((float(arr2[jj]), jj))

    cell_sigma: Dict[int, List[int]] = {}
    for s, lst in by_cell.items():
        lst.sort(key=lambda x: (x[0], x[1]))
        cell_sigma[int(s)] = [int(j) for _, j in lst]
    return cell_sigma


@contextmanager
def _patch_evaluator(evaluator: Any, updates: Dict[str, Any]):
    old: Dict[str, Any] = {}
    for k, v in (updates or {}).items():
        if hasattr(evaluator, k):
            old[k] = getattr(evaluator, k)
            setattr(evaluator, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            try:
                setattr(evaluator, k, v)
            except Exception:
                pass


def evaluate_two_stage_event_gate(
    *,
    evaluator: Any,
    routes: Dict[int, List[int]],
    shelf_seq: Dict[int, List[int]],
    place: Dict[int, int],
    verbose: bool = False,
) -> Tuple[float, Dict[str, Any]]:
    """
    Step1: legacy/penalty to get diag -> build sigma
    Step2: event/hard with sigma -> final ms
    """
    J_set = set(int(x) for x in getattr(evaluator, "J", []))

    # Step 1 (rough)
    rough_updates = {
        "cell_gate_mode": "legacy",
        "cell_sigma": None,
        "cell_conflict_mode": "penalty",
        "allow_incomplete": False,
        "timeline_mode": "off",
        "collect_v_arcs": False,
    }
    with _patch_evaluator(evaluator, rough_updates):
        ms0, diag0 = evaluator.evaluate(routes, shelf_seq, place, verbose=False)
        if not isinstance(diag0, dict):
            diag0 = {}

    sigma = build_cell_sigma_from_event_diag(diag=diag0, J_set=J_set)

    # Step 2 (event exact-ish)
    event_updates = {
        "cell_gate_mode": "event",
        "cell_sigma": sigma,
        "cell_conflict_mode": "hard",
        "allow_incomplete": False,
        "timeline_mode": "min" if not verbose else "full",
        "collect_v_arcs": bool(verbose),
    }
    with _patch_evaluator(evaluator, event_updates):
        ms, diag = evaluator.evaluate(routes, shelf_seq, place, verbose=bool(verbose))
        if not isinstance(diag, dict):
            diag = {}

    diag["cell_sigma_built"] = sigma
    diag["ms_rough_legacy"] = float(ms0) if math.isfinite(float(ms0)) else float("inf")
    return float(ms), diag


# ------------------------------------------------------------
# User-facing wrapper (matches your main/evaluator interface)
# ------------------------------------------------------------
def solve_paper_method(
    *,
    evaluator: Any,
    task_shelf_mapping: Dict[int, object],
    ws_fixed_seq: Dict[int, List[int]],
    shelf_ids: List[int],
    Q: int = 3,
    use_sa: bool = True,
    sa_time_limit: float = 60.0,
    seed: int = 0,
    verbose: bool = False,
) -> Tuple[InitialSolution, Dict[str, Any]]:
    erh_cfg = ERHConfig(Q=int(Q), seed=int(seed), verbose=bool(verbose))
    sa_cfg = SAConfig(enable=bool(use_sa), time_limit=float(sa_time_limit), seed=int(seed), verbose=bool(verbose))

    sol, sim_ms, info = solve_ERH_SA(
        evaluator=evaluator,
        task_shelf_mapping=task_shelf_mapping,
        ws_fixed_seq=ws_fixed_seq,
        shelf_ids=shelf_ids,
        erh_cfg=erh_cfg,
        sa_cfg=sa_cfg,
    )

    info["sim_makespan"] = float(sim_ms)

    def _pack_diag(prefix: str, diag: Dict[str, Any]) -> None:
        if not isinstance(diag, dict):
            return
        info[f"{prefix}_diag_keys"] = sorted(list(diag.keys()))
        info[f"{prefix}_error"] = diag.get("error")
        info[f"{prefix}_penalties"] = diag.get("penalties")
        info[f"{prefix}_unscheduled_tasks"] = diag.get("unscheduled_tasks")
        info[f"{prefix}_dist_miss_total"] = diag.get("dist_miss_total")
        info[f"{prefix}_dist_miss_by_kind"] = diag.get("dist_miss_by_kind")
        if "ms_rough_legacy" in diag:
            info[f"{prefix}_ms_rough_legacy"] = diag.get("ms_rough_legacy")

    # Final evaluation via your evaluator (two-stage sigma->event)
    try:
        ms, diag = evaluate_two_stage_event_gate(
            evaluator=evaluator,
            routes=sol.routes,
            shelf_seq=sol.shelf_seq,
            place=sol.place,
            verbose=bool(verbose),
        )
        info["evaluator_makespan"] = float(ms)
        info["evaluator_feasible"] = bool(math.isfinite(float(ms)))
        _pack_diag("evaluator", diag if isinstance(diag, dict) else {})

        # Quick repair fallback: rebuild shelf_seq from routes to align chain order.
        info["shelf_seq_rebuild_attempted"] = False
        info["shelf_seq_rebuilt_from_routes"] = False
        if not bool(info["evaluator_feasible"]):
            info["shelf_seq_rebuild_attempted"] = True
            shelf_seq2 = rebuild_shelf_seq_from_routes(
                routes=sol.routes,
                task_shelf_mapping=task_shelf_mapping,
            )
            if shelf_seq2:
                ms2, diag2 = evaluate_two_stage_event_gate(
                    evaluator=evaluator,
                    routes=sol.routes,
                    shelf_seq=shelf_seq2,
                    place=sol.place,
                    verbose=bool(verbose),
                )
                info["evaluator_makespan_rebuild_seq"] = float(ms2)
                info["evaluator_feasible_rebuild_seq"] = bool(math.isfinite(float(ms2)))
                _pack_diag("evaluator_rebuild_seq", diag2 if isinstance(diag2, dict) else {})

                if bool(info["evaluator_feasible_rebuild_seq"]):
                    sol.shelf_seq = {int(c): [int(x) for x in seq] for c, seq in shelf_seq2.items()}
                    info["shelf_seq_rebuilt_from_routes"] = True
                    info["evaluator_makespan"] = float(ms2)
                    info["evaluator_feasible"] = True
                    if isinstance(diag2, dict):
                        info["evaluator_diag_keys"] = sorted(list(diag2.keys()))
    except Exception as e:
        info["evaluator_makespan"] = float("inf")
        info["evaluator_feasible"] = False
        info["evaluator_error"] = f"{type(e).__name__}: {e}"

    return sol, info
