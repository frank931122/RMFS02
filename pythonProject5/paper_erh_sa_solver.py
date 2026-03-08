
from __future__ import annotations

import math
import random
import sys
import time
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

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
    from solution_exports.solution_structures import InitialSolution  # type: ignore
except Exception:
    try:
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
    release_mode: str = "p"          # "p" (faster / less conservative) or "q" (safer / more conservative)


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


def pick_store_cell_with_ready_time(
    *,
    task_i: int,
    q_i: float,
    candidates: Iterable[int],
    cell_ready_time: Dict[int, float],
    d_pi_s_tbl: Dict[Tuple[int, int], float],
) -> int:
    cands = [int(s) for s in candidates]
    if not cands:
        raise RuntimeError("No candidate storage cells")

    BIG = 1e30

    def _key(ss: int) -> Tuple[float, float, int]:
        ss = int(ss)
        arrive_nom = float(q_i) + d_pi_s(int(task_i), ss, d_pi_s_tbl)
        ready = float(cell_ready_time.get(ss, 0.0))
        if not math.isfinite(ready):
            ready = BIG
        arrive = max(arrive_nom, ready)
        return (float(arrive), float(arrive_nom), ss)

    return int(min(cands, key=_key))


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


def _build_initial_tasks_unique_rack(
    *,
    ws_fixed_seq: Dict[int, List[int]],
    ws_ptr: Dict[int, int],
    ws_ids: List[int],
    R_ids: List[int],
    task_shelf_mapping: Dict[int, object],
) -> List[int]:
    """
    Stage-0 initial tasks:
      - preserve each workstation's fixed order
      - same rack cannot appear twice in the initial batch
      - initial batch size may be < #AGVs if rack duplication blocks more tasks
    """
    K = max(1, len(ws_ids))
    R = len(R_ids)
    base = R // K
    extra = R % K

    quota = {int(ws): int(base + (1 if i < extra else 0)) for i, ws in enumerate(ws_ids)}
    taken = {int(ws): 0 for ws in ws_ids}

    initial_tasks: List[int] = []
    chosen_racks: Set[int] = set()

    progress = True
    while len(initial_tasks) < int(R) and progress:
        progress = False
        for ws in ws_ids:
            ws = int(ws)
            if taken[ws] >= quota[ws]:
                continue

            idx = int(ws_ptr.get(ws, 0))
            seq = ws_fixed_seq.get(ws, []) or []
            if idx >= len(seq):
                continue

            j = int(seq[idx])
            rack_raw = task_shelf_mapping.get(int(j), None)
            if rack_raw is None:
                continue
            rack = int(rack_raw)

            if rack in chosen_racks:
                continue

            initial_tasks.append(int(j))
            ws_ptr[ws] = idx + 1
            taken[ws] += 1
            chosen_racks.add(int(rack))
            progress = True

    return initial_tasks


def _select_W_tasks_feasible_unique_rack(
    *,
    ws_fixed_seq: Dict[int, List[int]],
    ws_ptr: Dict[int, int],
    ws_end: Dict[int, float],
    m: int,
    is_feasible_task,
    task_shelf_mapping: Dict[int, object],
) -> List[int]:
    """
    Select at most m feasible tasks from current workstation heads.
    New rule:
      - within the same stage W, the same rack can appear at most once
    Important:
      - do NOT skip ahead inside a workstation queue
      - if a head task's rack is already chosen this stage, this workstation
        simply contributes nothing in this round
    """
    ws_ids = sorted(int(k) for k in ws_fixed_seq.keys())
    W: List[int] = []
    chosen_ws: Set[int] = set()
    chosen_racks: Set[int] = set()

    restarted = 0
    while len(W) < int(m):
        candidates = [
            int(k) for k in ws_ids
            if int(ws_ptr.get(int(k), 0)) < len(ws_fixed_seq[int(k)])
            and int(k) not in chosen_ws
        ]
        if not candidates:
            if restarted >= 1:
                break
            chosen_ws.clear()
            restarted += 1
            continue

        k = min(candidates, key=lambda kk: (float(ws_end.get(int(kk), 0.0)), int(kk)))
        idx = int(ws_ptr.get(int(k), 0))
        j = int(ws_fixed_seq[int(k)][idx])

        ok = bool(is_feasible_task(int(j)))
        if ok:
            rack_raw = task_shelf_mapping.get(int(j), None)
            if rack_raw is not None:
                rack = int(rack_raw)
                if rack not in chosen_racks:
                    W.append(int(j))
                    ws_ptr[int(k)] = idx + 1
                    chosen_racks.add(int(rack))

        chosen_ws.add(int(k))

    return W


# ------------------------------------------------------------
# ERRRP stage solver (idle-time objective) with Gurobi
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

    open_set = [int(s) for s in open_cells]
    cand_S: Dict[int, List[int]] = {}
    for i in F_pair:
        ranked = sorted(open_set, key=lambda s: d_pi_s(i, s, d_pi_s_tbl))
        cand = ranked[: min(len(ranked), max(5, int(cfg.store_cand_k)))]
        cand_S[i] = cand if cand else ranked[: min(len(ranked), 10)]

    W_by_ws: Dict[int, List[int]] = {}
    for j in W:
        W_by_ws.setdefault(int(pi[j]), []).append(int(j))
    for ws in W_by_ws:
        W_by_ws[ws].sort(key=lambda jj: ws_pos.get(int(jj), 10**9))

    prev_in_stage: Dict[int, Optional[int]] = {}
    for ws, lst in W_by_ws.items():
        for t, j in enumerate(lst):
            prev_in_stage[j] = lst[t - 1] if t > 0 else None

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

    x = {}
    for i in F_pair:
        for j in W:
            for s in cand_S[i]:
                x[(i, j, s)] = m.addVar(vtype=GRB.BINARY, name=f"x_{i}_{j}_{s}")

    g = {i: m.addVar(lb=0.0, vtype=GRB.CONTINUOUS, name=f"g_{i}") for i in F_pair}
    h = {j: m.addVar(lb=0.0, vtype=GRB.CONTINUOUS, name=f"h_{j}") for j in W}
    p = {j: m.addVar(lb=0.0, vtype=GRB.CONTINUOUS, name=f"p_{j}") for j in W}
    q = {j: m.addVar(lb=0.0, vtype=GRB.CONTINUOUS, name=f"q_{j}") for j in W}
    idle = {j: m.addVar(lb=0.0, vtype=GRB.CONTINUOUS, name=f"idle_{j}") for j in W}

    for i in F_pair:
        m.addConstr(gp.quicksum(x[(i, j, s)] for j in W for s in cand_S[i] if (i, j, s) in x) == 1)

    for j in W:
        m.addConstr(
            gp.quicksum(
                x[(i, j, s)]
                for i in F_pair
                for s in cand_S[i]
                if (i, j, s) in x
            ) == 1
        )

    for s in open_set:
        m.addConstr(
            gp.quicksum(
                x[(i, j, s)]
                for i in F_pair
                for j in W
                if (i, j, s) in x
            ) <= 1
        )

    for i in F_pair:
        qi = float(q_of_task[i])
        for j in W:
            for s in cand_S[i]:
                if (i, j, s) in x:
                    m.addConstr(g[i] >= qi + d_pi_s(i, s, d_pi_s_tbl) - M * (1 - x[(i, j, s)]))

    for i in F_pair:
        for j in W:
            oj = omega[j]
            for s in cand_S[i]:
                if (i, j, s) in x:
                    m.addConstr(h[j] >= g[i] + d_s_s(s, oj, d_s_s_tbl, S_coords) - M * (1 - x[(i, j, s)]))

    for j in W:
        oj = omega[j]
        m.addConstr(p[j] >= h[j] + d_s_pi(oj, j, d_s_pi_tbl) + float(cfg.D_setup))

    for j in W:
        ws = int(pi[j])
        prev_j = prev_in_stage.get(j, None)
        if prev_j is None:
            m.addConstr(p[j] >= float(ws_end_before.get(ws, 0.0)) + float(cfg.D_setup))
            m.addConstr(idle[j] >= p[j] - float(ws_end_before.get(ws, 0.0)))
        else:
            m.addConstr(p[j] >= q[int(prev_j)] + float(cfg.D_setup))
            m.addConstr(idle[j] >= p[j] - q[int(prev_j)])

    for j in W:
        m.addConstr(q[j] == p[j] + float(D[j]))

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
                if v is not None and float(v.X) > 0.5:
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
    cell_ready_time: Dict[int, float],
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
    Execute one stage.

    Key additions compared with the old version:
      - rack_ready_time: if a rack is only returned by another robot in THIS stage,
        it cannot be picked before that return is actually completed.
      - release timing is configurable:
            release_mode="p" -> less conservative, usually smaller makespan
            release_mode="q" -> more conservative, usually fewer infeasibilities
    """
    F = [int(x) for x in F]
    W = [int(x) for x in W]

    open_before = set(open_cells)
    ws_end_before = {int(k): float(v) for k, v in ws_end.items()}

    release_mode = str(getattr(cfg, "release_mode", "p")).lower().strip()
    if release_mode not in ("p", "q"):
        release_mode = "p"

    rack_ready_time: Dict[int, float] = {}
    for rack, s in rack_loc.items():
        if s is not None:
            rack_ready_time[int(rack)] = 0.0

    # 1) returning racks -> store to place_map, compute g_i
    g_i: Dict[int, float] = {}
    for i in F:
        ii = int(i)
        qi = float(q_of_task[ii])

        s_raw = place_map.get(ii, None)
        if s_raw is None:
            if not open_before:
                raise RuntimeError("No open cells to store returning racks")
            s_raw = pick_store_cell_with_ready_time(
                task_i=ii,
                q_i=qi,
                candidates=open_before,
                cell_ready_time=cell_ready_time,
                d_pi_s_tbl=d_pi_s_tbl,
            )
            place_map[ii] = int(s_raw)

        s = int(s_raw)
        if s not in open_before:
            if not open_before:
                raise RuntimeError("No open cells to store returning racks")
            s = pick_store_cell_with_ready_time(
                task_i=ii,
                q_i=qi,
                candidates=open_before,
                cell_ready_time=cell_ready_time,
                d_pi_s_tbl=d_pi_s_tbl,
            )
            place_map[ii] = int(s)

        open_before.remove(int(s))
        open_cells.discard(int(s))

        arrive_nom = qi + d_pi_s(ii, int(s), d_pi_s_tbl)
        ready = float(cell_ready_time.get(int(s), 0.0))
        if not math.isfinite(ready):
            ready = 0.0
        g_i[ii] = max(float(arrive_nom), ready)

        cell_ready_time[int(s)] = float("inf")

        rack_raw = task_shelf_mapping.get(ii, None)
        if rack_raw is None:
            raise ValueError(f"returning task {ii} has no shelf mapping")
        rack = int(rack_raw)

        rack_loc[rack] = int(s)
        rack_ready_time[int(rack)] = float(g_i[ii])

    # 2) compute h_j = when the assigned robot can actually reach the rack of j
    h_j: Dict[int, float] = {}
    for i in F:
        ii = int(i)
        j = pair_map.get(ii, None)
        if j is None:
            continue
        jj = int(j)

        rack_raw = task_shelf_mapping.get(jj, None)
        if rack_raw is None:
            raise ValueError(f"new task {jj} has no shelf mapping")
        rack = int(rack_raw)
        omega = rack_loc.get(rack, None)
        if omega is None:
            raise ValueError(f"new task {jj} requires rack {rack} but rack is not in storage")

        s_return = int(place_map[ii])
        reach_nom = float(g_i[ii]) + d_s_s(s_return, int(omega), d_s_s_tbl, S_coords)
        rack_avail = float(rack_ready_time.get(int(rack), 0.0))
        h_j[jj] = max(float(reach_nom), float(rack_avail))

    # 3) workstation sequencing -> p/q
    p_new: Dict[int, float] = {}
    q_new: Dict[int, float] = {}

    W_by_ws: Dict[int, List[int]] = {}
    for j in W:
        W_by_ws.setdefault(int(pi[int(j)]), []).append(int(j))
    for ws in W_by_ws:
        W_by_ws[ws].sort(key=lambda jj: ws_pos.get(int(jj), 10**9))

    for ws, lst in W_by_ws.items():
        prev_end = float(ws_end_before.get(int(ws), 0.0))
        for jj in lst:
            if int(jj) not in h_j:
                raise KeyError(int(jj))

            rack = int(task_shelf_mapping[int(jj)])
            omega = rack_loc.get(rack, None)
            if omega is None:
                raise ValueError(f"task {jj} rack {rack} is not in storage when computing arrival")

            arrival = float(h_j[int(jj)]) + d_s_pi(int(omega), int(jj), d_s_pi_tbl)
            p = max(arrival, prev_end) + float(cfg.D_setup)
            qv = p + float(D[int(jj)])

            p_new[int(jj)] = float(p)
            q_new[int(jj)] = float(qv)
            prev_end = float(qv)

        ws_end[int(ws)] = prev_end

    # 4) pick up new racks -> free omega cells
    for i in F:
        ii = int(i)
        j = pair_map.get(ii, None)
        if j is None:
            continue
        jj = int(j)

        r = int(r_of_task[ii])
        routes.setdefault(r, []).append(jj)
        r_of_task[jj] = r
        q_of_task[jj] = float(q_new[jj])

        rack = int(task_shelf_mapping[jj])
        omega = rack_loc.get(rack, None)
        if omega is None:
            continue

        open_cells.add(int(omega))

        release_t = float(q_new[jj]) if release_mode == "q" else float(p_new[jj])
        cell_ready_time[int(omega)] = max(
            float(cell_ready_time.get(int(omega), 0.0)),
            release_t,
        )

        rack_loc[rack] = None
        rack_ready_time[int(rack)] = float("inf")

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
    Key large-scale fixes already integrated:
      - unique-rack Stage-0 initialization
      - unique-rack W selection in each stage
      - stage execution uses rack_ready_time-aware _execute_stage
    """
    cfg = cfg or ERHConfig()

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

    shelf_seq = build_fixed_shelf_seq_from_ws(
        task_shelf_mapping=task_shelf_mapping,
        ws_fixed_seq=ws_fixed_seq,
        shelf_ids=[int(x) for x in shelf_ids],
        tasks=J,
    )

    ws_pos: Dict[int, int] = {}
    for ws, seq in ws_fixed_seq.items():
        for idx, j in enumerate(seq):
            ws_pos[int(j)] = idx

    rack_loc: Dict[int, Optional[int]] = {int(c): int(shelf_data[int(c)]) for c in shelf_data}
    occupied = set(int(v) for v in shelf_data.values())
    open_cells: Set[int] = set(int(s) for s in S_coords.keys()) - occupied
    cell_ready_time: Dict[int, float] = {}
    for s in S_coords.keys():
        ss = int(s)
        cell_ready_time[ss] = float("inf") if ss in occupied else 0.0

    ws_ptr: Dict[int, int] = {int(ws): 0 for ws in ws_ids}
    ws_end: Dict[int, float] = {int(ws): 0.0 for ws in ws_ids}

    routes: Dict[int, List[int]] = {int(r): [] for r in R_ids}
    r_of_task: Dict[int, int] = {}
    q_of_task: Dict[int, float] = {}
    ongoing: List[Tuple[float, int, int, int]] = []

    release_mode = str(getattr(cfg, "release_mode", "p")).lower().strip()
    if release_mode not in ("p", "q"):
        release_mode = "p"

    # Stage-0: unique-rack initial tasks
    initial_tasks = _build_initial_tasks_unique_rack(
        ws_fixed_seq=ws_fixed_seq,
        ws_ptr=ws_ptr,
        ws_ids=ws_ids,
        R_ids=R_ids,
        task_shelf_mapping=task_shelf_mapping,
    )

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

        initial_release_t = float(q) if release_mode == "q" else float(p)
        cell_ready_time[int(omega)] = min(
            float(cell_ready_time.get(int(omega), float("inf"))),
            initial_release_t,
        )
        open_cells.add(int(omega))
        rack_loc[rack] = None

        ongoing.append((q, ws, j, int(rid)))

    stage_plans: List[StagePlan] = []
    stage_idx = 1

    while ongoing:
        occupied_now = set(int(v) for v in rack_loc.values() if v is not None)
        open_cells = set(int(s) for s in S_coords.keys()) - occupied_now
        for s in occupied_now:
            cell_ready_time[int(s)] = float("inf")
        for s in open_cells:
            ss = int(s)
            cell_ready_time.setdefault(ss, 0.0)
            if not math.isfinite(float(cell_ready_time.get(ss, 0.0))):
                cell_ready_time[ss] = 0.0

        ongoing.sort(key=lambda t: (float(t[0]), int(t[1]), int(t[2])))

        Q_now = min(int(cfg.Q), len(ongoing), len(open_cells) if open_cells else 0)
        if Q_now <= 0:
            break

        F = [int(t[2]) for t in ongoing[:Q_now]]
        open_before_tuple = tuple(sorted(open_cells))

        returning_racks: Set[int] = set()
        for i in F:
            rack_raw = task_shelf_mapping.get(int(i), None)
            if rack_raw is None:
                continue
            try:
                returning_racks.add(int(rack_raw))
            except Exception:
                pass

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

        W = _select_W_tasks_feasible_unique_rack(
            ws_fixed_seq=ws_fixed_seq,
            ws_ptr=ws_ptr,
            ws_end=ws_end,
            m=m,
            is_feasible_task=_is_feasible_task,
            task_shelf_mapping=task_shelf_mapping,
        )

        place_map: Dict[int, int] = {}
        next_map: Dict[int, Optional[int]] = {int(i): None for i in F}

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
                if not (open_set - used_s):
                    raise RuntimeError("No open storage cells left in override stage.")
                s = pick_store_cell_with_ready_time(
                    task_i=int(i),
                    q_i=float(q_of_task[int(i)]),
                    candidates=(open_set - used_s),
                    cell_ready_time=cell_ready_time,
                    d_pi_s_tbl=d_pi_s_tbl,
                )
                place_map[int(i)] = int(s)
                used_s.add(int(s))

            free_is = [int(i) for i in F if next_map.get(int(i), None) is None]
            free_js = [int(j) for j in W if int(j) not in used_j]
            for i, j in zip(free_is, free_js):
                next_map[int(i)] = int(j)

        else:
            open_list = sorted(open_cells)
            ws_end_before = {int(k): float(v) for k, v in ws_end.items()}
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
                        place_map[int(i)] = int(pm[i])
                    for i in pr:
                        next_map[int(i)] = int(pr[i])
                    solved = True
                except Exception:
                    solved = False

            if solved:
                used_s: Set[int] = set(int(v) for v in place_map.values())
                for i in F:
                    ii = int(i)
                    if ii in place_map:
                        continue
                    avail = open_cells - used_s
                    if not avail:
                        solved = False
                        break
                    s = pick_store_cell_with_ready_time(
                        task_i=int(ii),
                        q_i=float(q_of_task[ii]),
                        candidates=avail,
                        cell_ready_time=cell_ready_time,
                        d_pi_s_tbl=d_pi_s_tbl,
                    )
                    place_map[ii] = int(s)
                    used_s.add(int(s))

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

                used_s: Set[int] = set()
                for i in F:
                    if not (open_cells - used_s):
                        raise RuntimeError("No open storage cells left to store returning racks.")
                    s = pick_store_cell_with_ready_time(
                        task_i=int(i),
                        q_i=float(q_of_task[int(i)]),
                        candidates=(open_cells - used_s),
                        cell_ready_time=cell_ready_time,
                        d_pi_s_tbl=d_pi_s_tbl,
                    )
                    place_map[int(i)] = int(s)
                    used_s.add(int(s))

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
                for i in F_pair:
                    best = None
                    s = int(place_map[int(i)])

                    for j in list(remaining_j):
                        rack = int(task_shelf_mapping[int(j)])
                        omega = rack_loc.get(rack, None)

                        if omega is None:
                            ret_i = returning_task_by_rack.get(int(rack), None)
                            if ret_i is not None:
                                omega = place_map.get(int(ret_i), None)

                        if omega is None:
                            continue

                        cost = (
                            d_pi_s(int(i), s, d_pi_s_tbl)
                            + d_s_s(s, int(omega), d_s_s_tbl, S_coords)
                            + d_s_pi(int(omega), int(j), d_s_pi_tbl)
                        )
                        if best is None or cost < best[0]:
                            best = (cost, int(j))

                    if best is None:
                        continue

                    next_map[int(i)] = int(best[1])
                    remaining_j.remove(int(best[1]))

                assigned_j = set(int(v) for v in next_map.values() if v is not None)
                missing = [int(j) for j in W if int(j) not in assigned_j]
                if missing:
                    free_is = [int(i) for i in F if next_map.get(int(i), None) is None]
                    for j in missing:
                        if not free_is:
                            break
                        i = free_is.pop()
                        next_map[int(i)] = int(j)

        F_set = set(F)
        ongoing = [t for t in ongoing if int(t[2]) not in F_set]

        _ = _execute_stage(
            F=F,
            W=W,
            r_of_task=r_of_task,
            q_of_task=q_of_task,
            place_map=place_map,
            pair_map=next_map,
            open_cells=open_cells,
            cell_ready_time=cell_ready_time,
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

        for i in F:
            j = next_map.get(int(i), None)
            if j is None:
                continue
            jj = int(j)
            ws = int(pi[jj])
            qv = float(q_of_task[jj])
            rid = int(r_of_task[jj])
            ongoing.append((qv, ws, jj, rid))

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

    cs_sol, cs_sim, cs_stages = solve_ERH(
        evaluator=evaluator,
        task_shelf_mapping=task_shelf_mapping,
        ws_fixed_seq=ws_fixed_seq,
        shelf_ids=shelf_ids,
        cfg=erh_cfg,
        stage_overrides=None,
    )
    cs_fit = robust_fitness_fast(
        evaluator=evaluator,
        routes=cs_sol.routes,
        shelf_seq=cs_sol.shelf_seq,
        place=cs_sol.place,
        task_shelf_mapping=task_shelf_mapping,
    )

    bs_sol, bs_stages = cs_sol, cs_stages
    bs_fit, bs_sim = float(cs_fit), float(cs_sim)

    if not sa_cfg.enable or len(cs_stages) <= 1:
        return cs_sol, float(cs_sim), {
            "method": "ERH",
            "sim_makespan": float(cs_sim),
            "robust_fitness": float(cs_fit),
            "stage_plans": cs_stages,
        }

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
                ns_sol, ns_sim, ns_stages = solve_ERH(
                    evaluator=evaluator,
                    task_shelf_mapping=task_shelf_mapping,
                    ws_fixed_seq=ws_fixed_seq,
                    shelf_ids=shelf_ids,
                    cfg=erh_cfg,
                    stage_overrides=overrides,
                )
            except Exception:
                continue

            ns_fit = robust_fitness_fast(
                evaluator=evaluator,
                routes=ns_sol.routes,
                shelf_seq=ns_sol.shelf_seq,
                place=ns_sol.place,
                task_shelf_mapping=task_shelf_mapping,
            )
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
                cs_sol, cs_stages = ns_sol, ns_stages
                cs_fit, cs_sim = float(ns_fit), float(ns_sim)

                if (cs_fit < bs_fit) or (abs(cs_fit - bs_fit) <= 1e-9 and cs_sim < bs_sim):
                    bs_sol, bs_stages = cs_sol, cs_stages
                    bs_fit, bs_sim = float(cs_fit), float(cs_sim)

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
            print(
                f"[ERH-SA] T={T:.4f} cs_rob={cs_fit:.2f} bs_rob={bs_fit:.2f} "
                f"cs_sim={cs_sim:.2f} bs_sim={bs_sim:.2f} Theta={Theta} lam={lam}"
            )

    return bs_sol, float(bs_sim), {
        "method": "ERH-SA",
        "sim_makespan": float(bs_sim),
        "robust_fitness": float(bs_fit),
        "current_robust_fitness": float(cs_fit),
        "iters": it,
        "T_end": float(T),
        "op_weights": dict(lam),
        "stage_plans": bs_stages,
    }


# ------------------------------------------------------------
# Two-stage evaluator wrapper (legacy -> build sigma -> event)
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


def robust_fitness_fast(
    *,
    evaluator: Any,
    routes: Dict[int, List[int]],
    shelf_seq: Dict[int, List[int]],
    place: Dict[int, int],
    task_shelf_mapping: Optional[Dict[int, object]] = None,
) -> float:
    """
    Fast robust scoring for SA acceptance:
      - keeps gamma from evaluator
      - uses legacy gate + penalty conflict mode for stable finite objective
      - disables heavy diagnostics/repair for speed
    """
    updates = {
        "distance_miss_policy": "penalty",
        "distance_miss_log_limit": 0,
        "enable_cell_repair": False,
        "cell_repair_max_iters": 0,
        "enable_chain_repair": False,
        "chain_repair_max_iters": 0,
        "timeline_mode": "off",
        "collect_v_arcs": False,
        "record_cell_repair_log": False,
        "cell_conflict_mode": "penalty",
        "cell_gate_mode": "legacy",
        "cell_sigma": None,
        "auto_cell_sigma": False,
        "allow_incomplete": False,
    }
    with _patch_evaluator(evaluator, updates):
        val, _ = evaluator.evaluate(routes, shelf_seq, place, verbose=False)

    try:
        v = float(val)
        if math.isfinite(v):
            return v
    except Exception:
        pass

    if task_shelf_mapping:
        try:
            shelf_seq2 = rebuild_shelf_seq_from_routes(
                routes=routes,
                task_shelf_mapping=task_shelf_mapping,
            )
            if shelf_seq2:
                with _patch_evaluator(evaluator, updates):
                    val2, _ = evaluator.evaluate(routes, shelf_seq2, place, verbose=False)
                v2 = float(val2)
                if math.isfinite(v2):
                    return v2
        except Exception:
            pass

    try:
        return float(getattr(evaluator, "BIG_M_time", 1e9))
    except Exception:
        return 1e9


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
# User-facing wrapper (matches main/evaluator interface)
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
    release_mode: str = "p",
) -> Tuple[InitialSolution, Dict[str, Any]]:
    erh_cfg = ERHConfig(
        Q=int(Q),
        seed=int(seed),
        verbose=bool(verbose),
        release_mode=str(release_mode).lower().strip(),
    )
    sa_cfg = SAConfig(
        enable=bool(use_sa),
        time_limit=float(sa_time_limit),
        seed=int(seed),
        verbose=bool(verbose),
    )

    sol, sim_ms, info = solve_ERH_SA(
        evaluator=evaluator,
        task_shelf_mapping=task_shelf_mapping,
        ws_fixed_seq=ws_fixed_seq,
        shelf_ids=shelf_ids,
        erh_cfg=erh_cfg,
        sa_cfg=sa_cfg,
    )

    info["sim_makespan"] = float(sim_ms)
    info["release_mode"] = str(release_mode).lower().strip()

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


# ========================= LARGE-SCALE BALANCE + REACTIVATION OVERRIDES =========================
# This block further overrides the earlier definitions to handle very large instances where:
#   - only a few racks serve many tasks
#   - idle AGVs need to be re-activated from storage
#   - open cells must receive exact (not max-with-inf) future ready times when a rack is picked


def _activate_idle_agvs_from_storage(
    *,
    idle_agv_state: Dict[int, Tuple[float, int]],
    ws_fixed_seq: Dict[int, List[int]],
    ws_ptr: Dict[int, int],
    ws_end: Dict[int, float],
    ws_pos: Dict[int, int],
    routes: Dict[int, List[int]],
    r_of_task: Dict[int, int],
    q_of_task: Dict[int, float],
    open_cells: Set[int],
    cell_ready_time: Dict[int, float],
    rack_loc: Dict[int, Optional[int]],
    agv_data: Dict[int, int],
    task_shelf_mapping: Dict[int, object],
    pi: Dict[int, int],
    D: Dict[int, float],
    d_s_pi_tbl: Dict[Tuple[int, int], float],
    d_s_s_tbl: Dict[Tuple[int, int], float],
    S_coords: Dict[int, Tuple[int, int]],
    cfg: ERHConfig,
    ongoing: List[Tuple[float, int, int, int]],
) -> bool:
    """
    Reactivate currently idle AGVs by directly sending them to fetch feasible tasks from storage.
    This is the missing large-scale mechanism that prevents the system from collapsing to
    a single perpetually-active AGV after some AGVs become idle.
    """
    if not idle_agv_state:
        return False

    rem = _remaining_tasks(ws_fixed_seq, ws_ptr)
    if rem <= 0:
        return False

    def _is_feasible_idle_task(j: int) -> bool:
        rack_raw = task_shelf_mapping.get(int(j), None)
        if rack_raw is None:
            return False
        try:
            rack = int(rack_raw)
        except Exception:
            return False
        return rack_loc.get(int(rack), None) is not None

    W_idle = _select_W_tasks_feasible_unique_rack(
        ws_fixed_seq=ws_fixed_seq,
        ws_ptr=ws_ptr,
        ws_end=ws_end,
        m=min(int(rem), len(idle_agv_state)),
        is_feasible_task=_is_feasible_idle_task,
        task_shelf_mapping=task_shelf_mapping,
    )
    if not W_idle:
        return False

    idle_ids = sorted(
        [int(r) for r in idle_agv_state.keys()],
        key=lambda r: (float(idle_agv_state[int(r)][0]), len(routes.get(int(r), [])), int(r)),
    )
    idle_ids = idle_ids[: len(W_idle)]
    if not idle_ids:
        return False

    from itertools import permutations

    release_mode = str(getattr(cfg, "release_mode", "p")).lower().strip()
    if release_mode not in ("p", "q"):
        release_mode = "p"

    best_score = None
    best_assignment: Optional[Dict[int, int]] = None
    best_p: Dict[int, float] = {}
    best_q: Dict[int, float] = {}
    best_ws_end: Dict[int, float] = {}

    for perm in permutations(W_idle, len(idle_ids)):
        assign = {int(r): int(j) for r, j in zip(idle_ids, perm)}

        arrival_ws: Dict[int, float] = {}
        feasible = True
        for r, j in assign.items():
            rack = int(task_shelf_mapping[int(j)])
            omega = rack_loc.get(int(rack), None)
            if omega is None:
                feasible = False
                break
            ready_r, pos_r = idle_agv_state[int(r)]
            t_rack = max(float(ready_r), 0.0) + d_s_s(int(pos_r), int(omega), d_s_s_tbl, S_coords)
            arrival_ws[int(j)] = float(t_rack) + d_s_pi(int(omega), int(j), d_s_pi_tbl)
        if not feasible:
            continue

        local_p: Dict[int, float] = {}
        local_q: Dict[int, float] = {}
        local_ws_end = {int(k): float(v) for k, v in ws_end.items()}

        by_ws: Dict[int, List[int]] = {}
        for j in assign.values():
            by_ws.setdefault(int(pi[int(j)]), []).append(int(j))
        for ws, lst in by_ws.items():
            lst.sort(key=lambda jj: ws_pos.get(int(jj), 10**9))
            prev = float(local_ws_end.get(int(ws), 0.0))
            for jj in lst:
                p = max(float(arrival_ws[int(jj)]), prev) + float(cfg.D_setup)
                qv = float(p) + float(D[int(jj)])
                local_p[int(jj)] = float(p)
                local_q[int(jj)] = float(qv)
                prev = float(qv)
            local_ws_end[int(ws)] = float(prev)

        score = max(local_ws_end.values()) + 1e-6 * sum(local_ws_end.values())
        if best_score is None or float(score) < float(best_score):
            best_score = float(score)
            best_assignment = dict(assign)
            best_p = dict(local_p)
            best_q = dict(local_q)
            best_ws_end = dict(local_ws_end)

    if best_assignment is None:
        return False

    # commit
    ws_end.update({int(k): float(v) for k, v in best_ws_end.items()})
    for r, j in best_assignment.items():
        jj = int(j)
        rr = int(r)
        rack = int(task_shelf_mapping[int(jj)])
        omega = rack_loc.get(int(rack), None)
        if omega is None:
            continue

        routes.setdefault(rr, []).append(int(jj))
        r_of_task[int(jj)] = rr
        q_of_task[int(jj)] = float(best_q[int(jj)])
        ongoing.append((float(best_q[int(jj)]), int(pi[int(jj)]), int(jj), rr))

        release_t = float(best_q[int(jj)]) if release_mode == "q" else float(best_p[int(jj)])
        open_cells.add(int(omega))
        cell_ready_time[int(omega)] = float(release_t)
        rack_loc[int(rack)] = None

        idle_agv_state.pop(int(rr), None)

    return True


# Override _execute_stage again: exact release time for omega, not max(inf, release)
def _execute_stage(
    *,
    F: List[int],
    W: List[int],
    r_of_task: Dict[int, int],
    q_of_task: Dict[int, float],
    place_map: Dict[int, int],
    pair_map: Dict[int, Optional[int]],
    open_cells: Set[int],
    cell_ready_time: Dict[int, float],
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
    F = [int(x) for x in F]
    W = [int(x) for x in W]

    open_before = set(open_cells)
    ws_end_before = {int(k): float(v) for k, v in ws_end.items()}

    release_mode = str(getattr(cfg, "release_mode", "p")).lower().strip()
    if release_mode not in ("p", "q"):
        release_mode = "p"

    rack_ready_time: Dict[int, float] = {}
    for rack, s in rack_loc.items():
        if s is not None:
            rack_ready_time[int(rack)] = 0.0

    g_i: Dict[int, float] = {}
    for i in F:
        ii = int(i)
        qi = float(q_of_task[ii])

        s_raw = place_map.get(ii, None)
        if s_raw is None:
            if not open_before:
                raise RuntimeError("No open cells to store returning racks")
            s_raw = pick_store_cell_with_ready_time(
                task_i=ii,
                q_i=qi,
                candidates=open_before,
                cell_ready_time=cell_ready_time,
                d_pi_s_tbl=d_pi_s_tbl,
            )
            place_map[ii] = int(s_raw)

        s = int(s_raw)
        if s not in open_before:
            if not open_before:
                raise RuntimeError("No open cells to store returning racks")
            s = pick_store_cell_with_ready_time(
                task_i=ii,
                q_i=qi,
                candidates=open_before,
                cell_ready_time=cell_ready_time,
                d_pi_s_tbl=d_pi_s_tbl,
            )
            place_map[ii] = int(s)

        open_before.remove(int(s))
        open_cells.discard(int(s))

        arrive_nom = qi + d_pi_s(ii, int(s), d_pi_s_tbl)
        ready = float(cell_ready_time.get(int(s), 0.0))
        if not math.isfinite(ready):
            ready = 0.0
        g_i[ii] = max(float(arrive_nom), ready)

        cell_ready_time[int(s)] = float("inf")

        rack_raw = task_shelf_mapping.get(ii, None)
        if rack_raw is None:
            raise ValueError(f"returning task {ii} has no shelf mapping")
        rack = int(rack_raw)
        rack_loc[rack] = int(s)
        rack_ready_time[int(rack)] = float(g_i[ii])

    h_j: Dict[int, float] = {}
    for i in F:
        ii = int(i)
        j = pair_map.get(ii, None)
        if j is None:
            continue
        jj = int(j)

        rack_raw = task_shelf_mapping.get(jj, None)
        if rack_raw is None:
            raise ValueError(f"new task {jj} has no shelf mapping")
        rack = int(rack_raw)
        omega = rack_loc.get(rack, None)
        if omega is None:
            raise ValueError(f"new task {jj} requires rack {rack} but rack is not in storage")

        s_return = int(place_map[ii])
        reach_nom = float(g_i[ii]) + d_s_s(s_return, int(omega), d_s_s_tbl, S_coords)
        rack_avail = float(rack_ready_time.get(int(rack), 0.0))
        h_j[jj] = max(float(reach_nom), float(rack_avail))

    p_new: Dict[int, float] = {}
    q_new: Dict[int, float] = {}

    W_by_ws: Dict[int, List[int]] = {}
    for j in W:
        W_by_ws.setdefault(int(pi[int(j)]), []).append(int(j))
    for ws in W_by_ws:
        W_by_ws[ws].sort(key=lambda jj: ws_pos.get(int(jj), 10**9))

    for ws, lst in W_by_ws.items():
        prev_end = float(ws_end_before.get(int(ws), 0.0))
        for jj in lst:
            if int(jj) not in h_j:
                raise KeyError(int(jj))

            rack = int(task_shelf_mapping[int(jj)])
            omega = rack_loc.get(rack, None)
            if omega is None:
                raise ValueError(f"task {jj} rack {rack} is not in storage when computing arrival")

            arrival = float(h_j[int(jj)]) + d_s_pi(int(omega), int(jj), d_s_pi_tbl)
            p = max(arrival, prev_end) + float(cfg.D_setup)
            qv = p + float(D[int(jj)])
            p_new[int(jj)] = float(p)
            q_new[int(jj)] = float(qv)
            prev_end = float(qv)
        ws_end[int(ws)] = prev_end

    for i in F:
        ii = int(i)
        j = pair_map.get(ii, None)
        if j is None:
            continue
        jj = int(j)

        r = int(r_of_task[ii])
        routes.setdefault(r, []).append(jj)
        r_of_task[jj] = r
        q_of_task[jj] = float(q_new[jj])

        rack = int(task_shelf_mapping[jj])
        omega = rack_loc.get(rack, None)
        if omega is None:
            continue

        open_cells.add(int(omega))
        release_t = float(q_new[int(jj)]) if release_mode == "q" else float(p_new[int(jj)])
        cell_ready_time[int(omega)] = float(release_t)
        rack_loc[rack] = None
        rack_ready_time[int(rack)] = float("inf")

    return q_new


# Override solve_ERH again: add idle-AGV reactivation from storage
def solve_ERH(
    *,
    evaluator: Any,
    task_shelf_mapping: Dict[int, object],
    ws_fixed_seq: Dict[int, List[int]],
    shelf_ids: List[int],
    cfg: Optional[ERHConfig] = None,
    stage_overrides: Optional[Dict[int, StagePlan]] = None,
) -> Tuple[InitialSolution, float, List[StagePlan]]:
    cfg = cfg or ERHConfig()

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

    shelf_seq = build_fixed_shelf_seq_from_ws(
        task_shelf_mapping=task_shelf_mapping,
        ws_fixed_seq=ws_fixed_seq,
        shelf_ids=[int(x) for x in shelf_ids],
        tasks=J,
    )

    ws_pos: Dict[int, int] = {}
    for ws, seq in ws_fixed_seq.items():
        for idx, j in enumerate(seq):
            ws_pos[int(j)] = idx

    rack_loc: Dict[int, Optional[int]] = {int(c): int(shelf_data[int(c)]) for c in shelf_data}
    occupied = set(int(v) for v in shelf_data.values())
    open_cells: Set[int] = set(int(s) for s in S_coords.keys()) - occupied
    cell_ready_time: Dict[int, float] = {}
    for s in S_coords.keys():
        ss = int(s)
        cell_ready_time[ss] = float("inf") if ss in occupied else 0.0

    ws_ptr: Dict[int, int] = {int(ws): 0 for ws in ws_ids}
    ws_end: Dict[int, float] = {int(ws): 0.0 for ws in ws_ids}

    routes: Dict[int, List[int]] = {int(r): [] for r in R_ids}
    r_of_task: Dict[int, int] = {}
    q_of_task: Dict[int, float] = {}
    ongoing: List[Tuple[float, int, int, int]] = []

    release_mode = str(getattr(cfg, "release_mode", "p")).lower().strip()
    if release_mode not in ("p", "q"):
        release_mode = "p"

    # idle AGV state: ready_time, current_cell
    idle_agv_state: Dict[int, Tuple[float, int]] = {int(r): (0.0, int(agv_data[int(r)])) for r in R_ids}

    # Stage-0 unique-rack initialization
    initial_tasks = _build_initial_tasks_unique_rack(
        ws_fixed_seq=ws_fixed_seq,
        ws_ptr=ws_ptr,
        ws_ids=ws_ids,
        R_ids=R_ids,
        task_shelf_mapping=task_shelf_mapping,
    )

    for rid, j in zip(R_ids, initial_tasks):
        j = int(j)
        if j not in J:
            continue

        routes[int(rid)].append(j)
        r_of_task[j] = int(rid)
        idle_agv_state.pop(int(rid), None)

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

        initial_release_t = float(q) if release_mode == "q" else float(p)
        cell_ready_time[int(omega)] = float(initial_release_t)
        open_cells.add(int(omega))
        rack_loc[rack] = None

        ongoing.append((float(q), int(ws), int(j), int(rid)))

    # If Stage-0 could not activate all AGVs, immediately reactivate from storage
    _activate_idle_agvs_from_storage(
        idle_agv_state=idle_agv_state,
        ws_fixed_seq=ws_fixed_seq,
        ws_ptr=ws_ptr,
        ws_end=ws_end,
        ws_pos=ws_pos,
        routes=routes,
        r_of_task=r_of_task,
        q_of_task=q_of_task,
        open_cells=open_cells,
        cell_ready_time=cell_ready_time,
        rack_loc=rack_loc,
        agv_data=agv_data,
        task_shelf_mapping=task_shelf_mapping,
        pi=pi,
        D=D,
        d_s_pi_tbl=d_s_pi_tbl,
        d_s_s_tbl=d_s_s_tbl,
        S_coords=S_coords,
        cfg=cfg,
        ongoing=ongoing,
    )

    stage_plans: List[StagePlan] = []
    stage_idx = 1

    while ongoing or (_remaining_tasks(ws_fixed_seq, ws_ptr) > 0 and idle_agv_state):
        # if no ongoing but tasks remain, try to reactivate idle AGVs
        if not ongoing:
            progressed = _activate_idle_agvs_from_storage(
                idle_agv_state=idle_agv_state,
                ws_fixed_seq=ws_fixed_seq,
                ws_ptr=ws_ptr,
                ws_end=ws_end,
                ws_pos=ws_pos,
                routes=routes,
                r_of_task=r_of_task,
                q_of_task=q_of_task,
                open_cells=open_cells,
                cell_ready_time=cell_ready_time,
                rack_loc=rack_loc,
                agv_data=agv_data,
                task_shelf_mapping=task_shelf_mapping,
                pi=pi,
                D=D,
                d_s_pi_tbl=d_s_pi_tbl,
                d_s_s_tbl=d_s_s_tbl,
                S_coords=S_coords,
                cfg=cfg,
                ongoing=ongoing,
            )
            if not progressed:
                break

        occupied_now = set(int(v) for v in rack_loc.values() if v is not None)
        open_cells = set(int(s) for s in S_coords.keys()) - occupied_now
        for s in occupied_now:
            cell_ready_time[int(s)] = float("inf")
        for s in open_cells:
            ss = int(s)
            cell_ready_time.setdefault(ss, 0.0)
            if not math.isfinite(float(cell_ready_time.get(ss, 0.0))):
                cell_ready_time[ss] = 0.0

        ongoing.sort(key=lambda t: (float(t[0]), int(t[1]), int(t[2])))

        Q_now = min(int(cfg.Q), len(ongoing), len(open_cells) if open_cells else 0)
        if Q_now <= 0:
            # even if current concurrent stage can't proceed, try to reactivate idle AGVs next round
            if idle_agv_state and _remaining_tasks(ws_fixed_seq, ws_ptr) > 0:
                progressed = _activate_idle_agvs_from_storage(
                    idle_agv_state=idle_agv_state,
                    ws_fixed_seq=ws_fixed_seq,
                    ws_ptr=ws_ptr,
                    ws_end=ws_end,
                    ws_pos=ws_pos,
                    routes=routes,
                    r_of_task=r_of_task,
                    q_of_task=q_of_task,
                    open_cells=open_cells,
                    cell_ready_time=cell_ready_time,
                    rack_loc=rack_loc,
                    agv_data=agv_data,
                    task_shelf_mapping=task_shelf_mapping,
                    pi=pi,
                    D=D,
                    d_s_pi_tbl=d_s_pi_tbl,
                    d_s_s_tbl=d_s_s_tbl,
                    S_coords=S_coords,
                    cfg=cfg,
                    ongoing=ongoing,
                )
                if progressed:
                    continue
            break

        F = [int(t[2]) for t in ongoing[:Q_now]]
        open_before_tuple = tuple(sorted(open_cells))

        returning_racks: Set[int] = set()
        for i in F:
            rack_raw = task_shelf_mapping.get(int(i), None)
            if rack_raw is None:
                continue
            try:
                returning_racks.add(int(rack_raw))
            except Exception:
                pass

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

        W = _select_W_tasks_feasible_unique_rack(
            ws_fixed_seq=ws_fixed_seq,
            ws_ptr=ws_ptr,
            ws_end=ws_end,
            m=m,
            is_feasible_task=_is_feasible_task,
            task_shelf_mapping=task_shelf_mapping,
        )

        place_map: Dict[int, int] = {}
        next_map: Dict[int, Optional[int]] = {int(i): None for i in F}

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
                if not (open_set - used_s):
                    raise RuntimeError("No open storage cells left in override stage.")
                s = pick_store_cell_with_ready_time(
                    task_i=int(i),
                    q_i=float(q_of_task[int(i)]),
                    candidates=(open_set - used_s),
                    cell_ready_time=cell_ready_time,
                    d_pi_s_tbl=d_pi_s_tbl,
                )
                place_map[int(i)] = int(s)
                used_s.add(int(s))

            free_is = [int(i) for i in F if next_map.get(int(i), None) is None]
            free_js = [int(j) for j in W if int(j) not in used_j]
            for i, j in zip(free_is, free_js):
                next_map[int(i)] = int(j)

        else:
            open_list = sorted(open_cells)
            ws_end_before = {int(k): float(v) for k, v in ws_end.items()}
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
                        place_map[int(i)] = int(pm[i])
                    for i in pr:
                        next_map[int(i)] = int(pr[i])
                    solved = True
                except Exception:
                    solved = False

            if solved:
                used_s: Set[int] = set(int(v) for v in place_map.values())
                for i in F:
                    ii = int(i)
                    if ii in place_map:
                        continue
                    avail = open_cells - used_s
                    if not avail:
                        solved = False
                        break
                    s = pick_store_cell_with_ready_time(
                        task_i=int(ii),
                        q_i=float(q_of_task[ii]),
                        candidates=avail,
                        cell_ready_time=cell_ready_time,
                        d_pi_s_tbl=d_pi_s_tbl,
                    )
                    place_map[ii] = int(s)
                    used_s.add(int(s))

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

                used_s: Set[int] = set()
                for i in F:
                    if not (open_cells - used_s):
                        raise RuntimeError("No open storage cells left to store returning racks.")
                    s = pick_store_cell_with_ready_time(
                        task_i=int(i),
                        q_i=float(q_of_task[int(i)]),
                        candidates=(open_cells - used_s),
                        cell_ready_time=cell_ready_time,
                        d_pi_s_tbl=d_pi_s_tbl,
                    )
                    place_map[int(i)] = int(s)
                    used_s.add(int(s))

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
                for i in F_pair:
                    best = None
                    s = int(place_map[int(i)])
                    for j in list(remaining_j):
                        rack = int(task_shelf_mapping[int(j)])
                        omega = rack_loc.get(rack, None)
                        if omega is None:
                            ret_i = returning_task_by_rack.get(int(rack), None)
                            if ret_i is not None:
                                omega = place_map.get(int(ret_i), None)
                        if omega is None:
                            continue

                        cost = (
                            d_pi_s(int(i), s, d_pi_s_tbl)
                            + d_s_s(s, int(omega), d_s_s_tbl, S_coords)
                            + d_s_pi(int(omega), int(j), d_s_pi_tbl)
                        )
                        if best is None or cost < best[0]:
                            best = (cost, int(j))

                    if best is None:
                        continue
                    next_map[int(i)] = int(best[1])
                    remaining_j.remove(int(best[1]))

                assigned_j = set(int(v) for v in next_map.values() if v is not None)
                missing = [int(j) for j in W if int(j) not in assigned_j]
                if missing:
                    free_is = [int(i) for i in F if next_map.get(int(i), None) is None]
                    for j in missing:
                        if not free_is:
                            break
                        i = free_is.pop()
                        next_map[int(i)] = int(j)

        # capture idle-agv state BEFORE execution for robots that will not get a next task
        cell_ready_before_exec = dict(cell_ready_time)
        new_idle: Dict[int, Tuple[float, int]] = {}
        for i in F:
            if next_map.get(int(i), None) is None:
                ii = int(i)
                rr = int(r_of_task[ii])
                s = int(place_map[int(ii)])
                ready_s = float(cell_ready_before_exec.get(int(s), 0.0))
                if not math.isfinite(ready_s):
                    ready_s = 0.0
                g_idle = max(float(q_of_task[ii]) + d_pi_s(int(ii), int(s), d_pi_s_tbl), float(ready_s))
                new_idle[int(rr)] = (float(g_idle), int(s))

        F_set = set(F)
        ongoing = [t for t in ongoing if int(t[2]) not in F_set]

        _ = _execute_stage(
            F=F,
            W=W,
            r_of_task=r_of_task,
            q_of_task=q_of_task,
            place_map=place_map,
            pair_map=next_map,
            open_cells=open_cells,
            cell_ready_time=cell_ready_time,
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

        # robots that got new tasks are active; robots with None become idle again
        for i in F:
            j = next_map.get(int(i), None)
            if j is None:
                continue
            jj = int(j)
            ws = int(pi[jj])
            qv = float(q_of_task[jj])
            rid = int(r_of_task[jj])
            idle_agv_state.pop(int(rid), None)
            ongoing.append((qv, ws, jj, rid))

        for r, state in new_idle.items():
            idle_agv_state[int(r)] = (float(state[0]), int(state[1]))

        # immediate reactivation of idle AGVs if possible
        _activate_idle_agvs_from_storage(
            idle_agv_state=idle_agv_state,
            ws_fixed_seq=ws_fixed_seq,
            ws_ptr=ws_ptr,
            ws_end=ws_end,
            ws_pos=ws_pos,
            routes=routes,
            r_of_task=r_of_task,
            q_of_task=q_of_task,
            open_cells=open_cells,
            cell_ready_time=cell_ready_time,
            rack_loc=rack_loc,
            agv_data=agv_data,
            task_shelf_mapping=task_shelf_mapping,
            pi=pi,
            D=D,
            d_s_pi_tbl=d_s_pi_tbl,
            d_s_s_tbl=d_s_s_tbl,
            S_coords=S_coords,
            cfg=cfg,
            ongoing=ongoing,
        )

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

# ======================= END LARGE-SCALE BALANCE + REACTIVATION OVERRIDES =======================


# ======================= DIAGNOSTIC + PICK-START REBUILD OVERRIDES =======================
# This tail block only adds/overrides:
#   1) rebuild_shelf_seq_from_pick_start
#   2) robust_fitness_fast (tries pick-start rebuild before giving BIG_M)
#   3) solve_paper_method (adds diagnosis fields + pick-start rebuild attempt)


def rebuild_shelf_seq_from_pick_start(
    *,
    task_shelf_mapping: Dict[int, object],
    pick_start: Dict[int, float],
    tasks: Optional[Set[int]] = None,
) -> Dict[int, List[int]]:
    """
    Rebuild shelf_seq by actual pick_start order (more accurate than route order for large instances).
    This is especially important when many tasks share very few racks/chains.
    """
    task_filter = None if tasks is None else set(int(x) for x in tasks)
    out: Dict[int, List[int]] = defaultdict(list)
    tail: Dict[int, List[int]] = defaultdict(list)

    pmap: Dict[int, float] = {}
    for k, v in (pick_start or {}).items():
        try:
            vv = float(v)
            if math.isfinite(vv):
                pmap[int(k)] = vv
        except Exception:
            pass

    for j_raw, c_raw in (task_shelf_mapping or {}).items():
        try:
            j = int(j_raw)
            c = int(c_raw)
        except Exception:
            continue

        if task_filter is not None and j not in task_filter:
            continue

        if j in pmap:
            out[c].append(j)
        else:
            tail[c].append(j)

    for c in list(out.keys() | tail.keys()):
        out[c].sort(key=lambda jj: (float(pmap.get(int(jj), 1e30)), int(jj)))
        if tail.get(c):
            out[c].extend(sorted(int(x) for x in tail[c]))

    return {int(c): [int(x) for x in seq] for c, seq in out.items() if seq}


def _safe_eval_with_updates(
    *,
    evaluator: Any,
    routes: Dict[int, List[int]],
    shelf_seq: Dict[int, List[int]],
    place: Dict[int, int],
    updates: Dict[str, Any],
    verbose: bool = False,
) -> Tuple[float, Dict[str, Any]]:
    try:
        with _patch_evaluator(evaluator, updates):
            val, diag = evaluator.evaluate(routes, shelf_seq, place, verbose=bool(verbose))
        if not isinstance(diag, dict):
            diag = {}
        try:
            return float(val), diag
        except Exception:
            return float("inf"), diag
    except Exception as e:
        return float("inf"), {"error": f"{type(e).__name__}: {e}"}


def evaluate_rough_legacy(
    *,
    evaluator: Any,
    routes: Dict[int, List[int]],
    shelf_seq: Dict[int, List[int]],
    place: Dict[int, int],
    verbose: bool = False,
) -> Tuple[float, Dict[str, Any]]:
    """
    Rough but informative evaluation:
      - legacy gate
      - cell conflicts become penalty, not hard infeasible
      - keep current evaluator's chain/cell repair switches as-is
    """
    updates = {
        "cell_gate_mode": "legacy",
        "cell_sigma": None,
        "cell_conflict_mode": "penalty",
        "allow_incomplete": False,
        "timeline_mode": "min" if not verbose else "full",
        "collect_v_arcs": bool(verbose),
    }
    return _safe_eval_with_updates(
        evaluator=evaluator,
        routes=routes,
        shelf_seq=shelf_seq,
        place=place,
        updates=updates,
        verbose=bool(verbose),
    )


def _first_ws_order_violation_detail(
    *,
    ws_fixed_seq: Dict[int, List[int]],
    p_map: Dict[int, float],
) -> Optional[Dict[str, Any]]:
    """
    Return the first workstation whose actual process order (sorted by p) disagrees with ws_fixed_seq.
    """
    if not isinstance(p_map, dict):
        return None

    p2: Dict[int, float] = {}
    for k, v in p_map.items():
        try:
            vv = float(v)
            if math.isfinite(vv):
                p2[int(k)] = vv
        except Exception:
            pass

    for ws, seq in (ws_fixed_seq or {}).items():
        seq_clean = [int(j) for j in (seq or []) if int(j) in p2]
        if len(seq_clean) <= 1:
            continue
        seq_by_time = sorted(seq_clean, key=lambda j: (float(p2[int(j)]), int(j)))
        if seq_by_time != seq_clean:
            return {
                "ws": int(ws),
                "fixed_prefix": [int(x) for x in seq_clean[:20]],
                "by_time_prefix": [int(x) for x in seq_by_time[:20]],
                "fixed_head": int(seq_clean[0]) if seq_clean else None,
                "time_head": int(seq_by_time[0]) if seq_by_time else None,
            }
    return None


def diagnose_infeasible_from_diag(
    *,
    evaluator: Any,
    shelf_seq: Dict[int, List[int]],
    details: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Non-invasive diagnosis helper. evaluator is NOT modified.
    We inspect which hard condition likely caused infeasibility.
    """
    out: Dict[str, Any] = {}

    if not isinstance(details, dict):
        out["primary_cause"] = "no_details"
        return out

    unscheduled = details.get("unscheduled_tasks", []) or []
    out["unscheduled_count"] = int(len(unscheduled))
    out["unscheduled_head"] = [int(x) for x in list(unscheduled)[:20]]

    # chain order
    chain_viol = None
    try:
        if hasattr(evaluator, "_first_chain_pick_violation"):
            chain_viol = evaluator._first_chain_pick_violation(shelf_seq, details, eps=1e-9)
    except Exception:
        chain_viol = None

    if chain_viol is not None:
        cc, prev_j, cur_j, prev_drop, cur_pick = chain_viol
        out["chain_violation_detail"] = {
            "chain": int(cc),
            "prev": int(prev_j),
            "cur": int(cur_j),
            "prev_drop": float(prev_drop),
            "cur_pick": float(cur_pick),
        }

    # ws order
    ws_viol_detail = None
    try:
        ws_viol_detail = _first_ws_order_violation_detail(
            ws_fixed_seq=getattr(evaluator, "ws_fixed_seq", {}) or {},
            p_map=(details.get("p", {}) or {}),
        )
    except Exception:
        ws_viol_detail = None
    if ws_viol_detail is not None:
        out["ws_order_violation_detail"] = ws_viol_detail

    # cell conflict
    cell_conf = None
    try:
        if hasattr(evaluator, "_first_cell_occupancy_conflict"):
            cell_conf = evaluator._first_cell_occupancy_conflict(shelf_seq, details, verbose=False)
    except Exception:
        cell_conf = None

    if cell_conf is not None:
        s, jA, a, jB, b = cell_conf
        out["cell_conflict_detail"] = {
            "cell": int(s),
            "A": {
                "task": int(jA),
                "start": float(a[0]),
                "end": float(a[1]),
                "chain": int(a[2]),
            },
            "B": {
                "task": int(jB),
                "start": float(b[0]),
                "end": float(b[1]),
                "chain": int(b[2]),
            },
        }

    # event gate pending
    still_pending = details.get("_still_pending_cnt", None)
    if still_pending is not None:
        try:
            out["pending_drop_count"] = int(still_pending)
        except Exception:
            out["pending_drop_count"] = still_pending
        out["pending_by_cell_top"] = details.get("_pending_by_cell_top")

    # declared error if any
    if details.get("error") is not None:
        out["error"] = details.get("error")

    # primary cause priority
    if "chain_violation_detail" in out:
        out["primary_cause"] = "chain_order_violation"
    elif "ws_order_violation_detail" in out:
        out["primary_cause"] = "ws_order_violation"
    elif out.get("unscheduled_count", 0) > 0:
        out["primary_cause"] = "unscheduled_tasks"
    elif out.get("pending_drop_count", 0) > 0:
        out["primary_cause"] = "event_gate_pending_drop"
    elif "cell_conflict_detail" in out:
        out["primary_cause"] = "cell_conflict"
    elif "error" in out:
        out["primary_cause"] = "evaluator_error"
    else:
        out["primary_cause"] = "unknown"

    return out


def robust_fitness_fast(
    *,
    evaluator: Any,
    routes: Dict[int, List[int]],
    shelf_seq: Dict[int, List[int]],
    place: Dict[int, int],
    task_shelf_mapping: Optional[Dict[int, object]] = None,
) -> float:
    """
    Fast robust scoring for SA acceptance.

    Important upgrade:
      - if original shelf_seq fails, first try rebuilding by actual pick_start from a rough legacy eval
      - only if that still fails, try the older route-order rebuild
      - only then fall back to BIG_M
    """
    updates = {
        "distance_miss_policy": "penalty",
        "distance_miss_log_limit": 0,
        "enable_cell_repair": False,
        "cell_repair_max_iters": 0,
        "enable_chain_repair": False,
        "chain_repair_max_iters": 0,
        "timeline_mode": "off",
        "collect_v_arcs": False,
        "record_cell_repair_log": False,
        "cell_conflict_mode": "penalty",
        "cell_gate_mode": "legacy",
        "cell_sigma": None,
        "auto_cell_sigma": False,
        "allow_incomplete": False,
    }

    v, diag = _safe_eval_with_updates(
        evaluator=evaluator,
        routes=routes,
        shelf_seq=shelf_seq,
        place=place,
        updates=updates,
        verbose=False,
    )
    if math.isfinite(float(v)):
        return float(v)

    # 1) pick-start rebuild (more accurate than route-order for large shared-rack instances)
    if task_shelf_mapping and isinstance(diag, dict):
        try:
            pick_start = diag.get("pick_start", {}) or {}
            pmap = {}
            for k, x in pick_start.items():
                try:
                    xx = float(x)
                    if math.isfinite(xx):
                        pmap[int(k)] = xx
                except Exception:
                    pass

            if pmap:
                seq_pick = rebuild_shelf_seq_from_pick_start(
                    task_shelf_mapping=task_shelf_mapping,
                    pick_start=pmap,
                )
                if seq_pick:
                    v2, _ = _safe_eval_with_updates(
                        evaluator=evaluator,
                        routes=routes,
                        shelf_seq=seq_pick,
                        place=place,
                        updates=updates,
                        verbose=False,
                    )
                    if math.isfinite(float(v2)):
                        return float(v2)
        except Exception:
            pass

    # 2) route-order rebuild (older fallback)
    if task_shelf_mapping:
        try:
            seq_route = rebuild_shelf_seq_from_routes(
                routes=routes,
                task_shelf_mapping=task_shelf_mapping,
            )
            if seq_route:
                v3, _ = _safe_eval_with_updates(
                    evaluator=evaluator,
                    routes=routes,
                    shelf_seq=seq_route,
                    place=place,
                    updates=updates,
                    verbose=False,
                )
                if math.isfinite(float(v3)):
                    return float(v3)
        except Exception:
            pass

    try:
        return float(getattr(evaluator, "BIG_M_time", 1e9))
    except Exception:
        return 1e9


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
    release_mode: str = "p",
) -> Tuple[InitialSolution, Dict[str, Any]]:
    """
    User-facing wrapper with extra diagnosis.

    New behavior when infeasible:
      1) original event-gate evaluation
      2) route-order shelf_seq rebuild attempt
      3) pick-start-based shelf_seq rebuild attempt (from rough legacy diag)
      4) if still infeasible, attach debug_* fields explaining the likely root cause
    """
    erh_cfg = ERHConfig(
        Q=int(Q),
        seed=int(seed),
        verbose=bool(verbose),
        release_mode=str(release_mode).lower().strip(),
    )
    sa_cfg = SAConfig(
        enable=bool(use_sa),
        time_limit=float(sa_time_limit),
        seed=int(seed),
        verbose=bool(verbose),
    )

    sol, sim_ms, info = solve_ERH_SA(
        evaluator=evaluator,
        task_shelf_mapping=task_shelf_mapping,
        ws_fixed_seq=ws_fixed_seq,
        shelf_ids=shelf_ids,
        erh_cfg=erh_cfg,
        sa_cfg=sa_cfg,
    )

    info["sim_makespan"] = float(sim_ms)
    info["release_mode"] = str(release_mode).lower().strip()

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

    # track the last/most-informative diag for debugging
    debug_diag: Dict[str, Any] = {}
    debug_seq: Dict[int, List[int]] = sol.shelf_seq

    try:
        ms, diag = evaluate_two_stage_event_gate(
            evaluator=evaluator,
            routes=sol.routes,
            shelf_seq=sol.shelf_seq,
            place=sol.place,
            verbose=bool(verbose),
        )
        debug_diag = diag if isinstance(diag, dict) else {}
        debug_seq = sol.shelf_seq

        info["evaluator_makespan"] = float(ms)
        info["evaluator_feasible"] = bool(math.isfinite(float(ms)))
        _pack_diag("evaluator", debug_diag)

        info["shelf_seq_rebuild_attempted"] = False
        info["shelf_seq_rebuilt_from_routes"] = False
        info["shelf_seq_rebuilt_from_pick_start"] = False

        # (A) route-order rebuild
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
                _pack_diag("evaluator_rebuild_seq", diag2 if isinstance(diag2, dict) else {})
                info["evaluator_makespan_rebuild_seq"] = float(ms2)
                info["evaluator_feasible_rebuild_seq"] = bool(math.isfinite(float(ms2)))

                debug_diag = diag2 if isinstance(diag2, dict) else {}
                debug_seq = shelf_seq2

                if bool(info["evaluator_feasible_rebuild_seq"]):
                    sol.shelf_seq = {int(c): [int(x) for x in seq] for c, seq in shelf_seq2.items()}
                    info["shelf_seq_rebuilt_from_routes"] = True
                    info["evaluator_makespan"] = float(ms2)
                    info["evaluator_feasible"] = True
                    if isinstance(diag2, dict):
                        info["evaluator_diag_keys"] = sorted(list(diag2.keys()))

        # (B) pick-start rebuild
        if not bool(info["evaluator_feasible"]):
            rough_ms, rough_diag = evaluate_rough_legacy(
                evaluator=evaluator,
                routes=sol.routes,
                shelf_seq=sol.shelf_seq,
                place=sol.place,
                verbose=bool(verbose),
            )
            _pack_diag("rough_legacy", rough_diag if isinstance(rough_diag, dict) else {})
            info["rough_legacy_makespan"] = float(rough_ms) if math.isfinite(float(rough_ms)) else float("inf")

            pick_start = {}
            if isinstance(rough_diag, dict):
                for k, v in (rough_diag.get("pick_start", {}) or {}).items():
                    try:
                        vv = float(v)
                        if math.isfinite(vv):
                            pick_start[int(k)] = vv
                    except Exception:
                        pass

            if pick_start:
                shelf_seq3 = rebuild_shelf_seq_from_pick_start(
                    task_shelf_mapping=task_shelf_mapping,
                    pick_start=pick_start,
                    tasks=set(int(x) for x in getattr(evaluator, "J", [])),
                )
                if shelf_seq3:
                    ms3, diag3 = evaluate_two_stage_event_gate(
                        evaluator=evaluator,
                        routes=sol.routes,
                        shelf_seq=shelf_seq3,
                        place=sol.place,
                        verbose=bool(verbose),
                    )
                    _pack_diag("evaluator_rebuild_pick", diag3 if isinstance(diag3, dict) else {})
                    info["evaluator_makespan_rebuild_pick"] = float(ms3)
                    info["evaluator_feasible_rebuild_pick"] = bool(math.isfinite(float(ms3)))

                    debug_diag = diag3 if isinstance(diag3, dict) else {}
                    debug_seq = shelf_seq3

                    if bool(info["evaluator_feasible_rebuild_pick"]):
                        sol.shelf_seq = {int(c): [int(x) for x in seq] for c, seq in shelf_seq3.items()}
                        info["shelf_seq_rebuilt_from_pick_start"] = True
                        info["evaluator_makespan"] = float(ms3)
                        info["evaluator_feasible"] = True
                        if isinstance(diag3, dict):
                            info["evaluator_diag_keys"] = sorted(list(diag3.keys()))

        # (C) still infeasible -> attach diagnosis
        if not bool(info["evaluator_feasible"]):
            if not debug_diag:
                _, rough_diag2 = evaluate_rough_legacy(
                    evaluator=evaluator,
                    routes=sol.routes,
                    shelf_seq=debug_seq,
                    place=sol.place,
                    verbose=bool(verbose),
                )
                debug_diag = rough_diag2 if isinstance(rough_diag2, dict) else {}

            dbg = diagnose_infeasible_from_diag(
                evaluator=evaluator,
                shelf_seq=debug_seq,
                details=debug_diag,
            )
            for k, v in dbg.items():
                info[f"debug_{k}"] = v

    except Exception as e:
        info["evaluator_makespan"] = float("inf")
        info["evaluator_feasible"] = False
        info["evaluator_error"] = f"{type(e).__name__}: {e}"

    return sol, info

# ======================= END DIAGNOSTIC + PICK-START REBUILD OVERRIDES =======================
