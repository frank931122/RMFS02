from __future__ import annotations

import argparse
import copy
import json
import math
import random
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

from evaluator import RobustEvaluator
from scenario import build_scenario_from_prefix
from utils import distance
from paper_erh_sa_solver import (
    ERHConfig,
    StagePlan,
    solve_ERH,
    evaluate_two_stage_event_gate,
    evaluate_rough_legacy,
    rebuild_shelf_seq_from_routes,
    rebuild_shelf_seq_from_pick_start,
)


# ============================================================
# Basic I/O
# ============================================================
def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="Robust bottleneck-guided stage refinement (v1)."
    )
    ap.add_argument("--prefix", default="demo01", help="Scenario prefix.")
    ap.add_argument(
        "--bundle-dir",
        default="",
        help="Optional explicit seed bundle dir. Default: solution_exports/<prefix>_seed_bundle",
    )
    ap.add_argument(
        "--score-json",
        default="",
        help="Optional explicit stage score json. Default: <bundle_dir>/stage_scores_g0_1_3_5.json",
    )
    ap.add_argument("--scen-dir", default="scenario", help="Scenario root directory.")
    ap.add_argument(
        "--gammas",
        nargs="*",
        type=int,
        default=[0, 1, 3, 5],
        help="Robust evaluation gammas.",
    )
    ap.add_argument("--iters", type=int, default=40, help="Number of local refinement iterations.")
    ap.add_argument("--seed", type=int, default=0, help="Random seed for local refinement.")
    ap.add_argument("--rho", type=float, default=0.85, help="Bundle objective weight on max makespan.")
    ap.add_argument("--q", type=int, default=3, help="ERH stage size Q.")
    ap.add_argument("--release-mode", choices=["p", "q"], default="p", help="Cell release mode.")
    ap.add_argument(
        "--stage-index",
        type=int,
        default=-1,
        help="Optional target stage. If <=0, automatically use top-1 stage from stage score json.",
    )
    ap.add_argument("--verbose", action="store_true", help="Verbose logging.")
    return ap.parse_args()


def _resolve_existing_dir(path_str: str) -> Path:
    cand = [
        Path(path_str),
        _THIS_DIR / path_str,
        _THIS_DIR.parent / path_str,
    ]
    for p in cand:
        if p.exists():
            return p.resolve()
    return Path(path_str).resolve()


def _resolve_bundle_dir(prefix: str, bundle_dir: str) -> Path:
    if bundle_dir:
        cand = [
            Path(bundle_dir),
            _THIS_DIR / bundle_dir,
            _THIS_DIR.parent / bundle_dir,
        ]
    else:
        rel = Path("solution_exports") / f"{prefix}_seed_bundle"
        cand = [
            rel,
            _THIS_DIR / rel,
            _THIS_DIR.parent / rel,
        ]

    for p in cand:
        if p.exists():
            return p.resolve()

    raise FileNotFoundError(
        f"Cannot find seed bundle. Tried: {[str(x) for x in cand]}"
    )


def _resolve_score_json(bundle_dir: Path, score_json: str) -> Path:
    if score_json:
        cand = [
            Path(score_json),
            _THIS_DIR / score_json,
            _THIS_DIR.parent / score_json,
        ]
        for p in cand:
            if p.exists():
                return p.resolve()
        raise FileNotFoundError(f"Cannot find stage score json: {score_json}")

    default_path = bundle_dir / "stage_scores_g0_1_3_5.json"
    if default_path.exists():
        return default_path.resolve()

    cands = sorted(bundle_dir.glob("stage_scores_g*.json"))
    if cands:
        return cands[0].resolve()

    raise FileNotFoundError(f"Cannot find stage score json under: {bundle_dir}")


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _json_safe(obj: Any):
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_json_safe(v) for v in obj]
    return str(obj)


# ============================================================
# Scenario / evaluator
# ============================================================
def build_evaluator(*, sc: Any, gamma: int) -> RobustEvaluator:
    j0 = {int(a): 1000 + int(a) for a in sc.agv_init.keys()}
    jd = {int(a): 2000 + int(a) for a in sc.agv_init.keys()}

    return RobustEvaluator(
        J=sc.J,
        R=sc.R,
        S=sc.S,
        pi=sc.pi,
        D=sc.D,
        J0=j0,
        Jd=jd,
        J_I=sc.J_I,
        shelf_data=sc.shelf_init,
        agv_data=sc.agv_init,
        d_s_pi=sc.d_s_pi,
        d_pi_s=sc.d_pi_s,
        d_s_s=sc.d_s_s,
        Delta_s_pi=sc.d_s_pi,
        Delta_pi_s=sc.d_pi_s,
        Delta_s_s=sc.d_s_s,
        gamma=int(gamma),
        ws_fixed_seq=sc.ws_fixed_seq,
        ws_setup_rule="flat",
        lock_place=True,
        detach_on_mismatch=False,
        envelope_shared_resources=True,
        enable_chain_repair=True,
        chain_repair_max_iters=8,
        enable_cell_repair=True,
        cell_repair_max_iters=15,
        cell_conflict_mode="hard",
        allow_incomplete=False,
        cell_gate_mode="legacy",
        cell_sigma=None,
        timeline_mode="min",
        collect_v_arcs=False,
        record_cell_repair_log=False,
    )


# ============================================================
# Seed bundle helpers
# ============================================================
def _stage_any_to_dict(stage: Any) -> Dict[str, Any]:
    if isinstance(stage, dict):
        return {
            "stage_index": int(stage.get("stage_index", 0)),
            "F": [int(x) for x in stage.get("F", [])],
            "W": [int(x) for x in stage.get("W", [])],
            "open_cells_before": [int(x) for x in stage.get("open_cells_before", [])],
            "place_map": {
                int(k): int(v)
                for k, v in (stage.get("place_map", {}) or {}).items()
            },
            "next_map": {
                int(k): (int(v) if v is not None else None)
                for k, v in (stage.get("next_map", {}) or {}).items()
            },
        }

    return {
        "stage_index": int(stage.stage_index),
        "F": [int(x) for x in stage.F],
        "W": [int(x) for x in stage.W],
        "open_cells_before": [int(x) for x in stage.open_cells_before],
        "place_map": {int(k): int(v) for k, v in stage.place_map.items()},
        "next_map": {
            int(k): (int(v) if v is not None else None)
            for k, v in stage.next_map.items()
        },
    }


def _stage_dict_to_obj(stage: Dict[str, Any]) -> StagePlan:
    return StagePlan(
        stage_index=int(stage["stage_index"]),
        F=[int(x) for x in stage["F"]],
        W=[int(x) for x in stage["W"]],
        open_cells_before=tuple(int(x) for x in stage["open_cells_before"]),
        place_map={int(k): int(v) for k, v in stage["place_map"].items()},
        next_map={
            int(k): (int(v) if v is not None else None)
            for k, v in stage["next_map"].items()
        },
    )


def _sol_obj_to_dict(sol: Any) -> Dict[str, Dict[int, Any]]:
    return {
        "routes": {int(r): [int(x) for x in seq] for r, seq in sol.routes.items()},
        "shelf_seq": {int(c): [int(x) for x in seq] for c, seq in sol.shelf_seq.items()},
        "place": {int(j): int(s) for j, s in sol.place.items()},
    }


def _load_seed_solution(bundle_dir: Path) -> Dict[str, Dict[int, Any]]:
    raw = _load_json(bundle_dir / "seed_solution.json")
    return {
        "routes": {int(r): [int(x) for x in seq] for r, seq in raw.get("routes", {}).items()},
        "shelf_seq": {int(c): [int(x) for x in seq] for c, seq in raw.get("shelf_seq", {}).items()},
        "place": {int(j): int(s) for j, s in raw.get("place", {}).items()},
    }


def _load_seed_stage_plans(bundle_dir: Path) -> List[Dict[str, Any]]:
    raw = _load_json(bundle_dir / "seed_stage_plans.json")
    return [_stage_any_to_dict(st) for st in raw]


def _extract_stage_map(stage_plans: List[Any], wanted_ids: List[int]) -> Dict[int, Dict[str, Any]]:
    wanted = set(int(x) for x in wanted_ids)
    out: Dict[int, Dict[str, Any]] = {}
    for st in stage_plans:
        d = _stage_any_to_dict(st)
        idx = int(d["stage_index"])
        if idx in wanted:
            out[idx] = d
    return out


def _window_from_stage(stage_idx: int, stage_count: int, radius: int = 1) -> List[int]:
    lo = max(1, int(stage_idx) - int(radius))
    hi = min(int(stage_count), int(stage_idx) + int(radius))
    return list(range(lo, hi + 1))


# ============================================================
# Shelf-seq repair for candidate solution
# ============================================================
def _repair_candidate_shelf_seq(
    *,
    evaluator_g0: Any,
    routes: Dict[int, List[int]],
    shelf_seq: Dict[int, List[int]],
    place: Dict[int, int],
    task_shelf_mapping: Dict[int, object],
) -> Tuple[Dict[int, List[int]], float, str]:
    ms0, diag0 = evaluate_two_stage_event_gate(
        evaluator=evaluator_g0,
        routes=routes,
        shelf_seq=shelf_seq,
        place=place,
        verbose=False,
    )
    if math.isfinite(float(ms0)):
        return shelf_seq, float(ms0), "event"

    seq2 = rebuild_shelf_seq_from_routes(
        routes=routes,
        task_shelf_mapping=task_shelf_mapping,
    )
    if seq2:
        ms2, _ = evaluate_two_stage_event_gate(
            evaluator=evaluator_g0,
            routes=routes,
            shelf_seq=seq2,
            place=place,
            verbose=False,
        )
        if math.isfinite(float(ms2)):
            return seq2, float(ms2), "route_rebuild"

    rough_ms, rough_diag = evaluate_rough_legacy(
        evaluator=evaluator_g0,
        routes=routes,
        shelf_seq=shelf_seq,
        place=place,
        verbose=False,
    )
    _ = rough_ms

    pick_start = {}
    if isinstance(rough_diag, dict):
        raw = rough_diag.get("pick_start", {}) or {}
        for k, v in raw.items():
            try:
                vv = float(v)
                if math.isfinite(vv):
                    pick_start[int(k)] = vv
            except Exception:
                continue

    if pick_start:
        seq3 = rebuild_shelf_seq_from_pick_start(
            task_shelf_mapping=task_shelf_mapping,
            pick_start=pick_start,
            tasks=set(int(x) for x in getattr(evaluator_g0, "J", [])),
        )
        if seq3:
            ms3, _ = evaluate_two_stage_event_gate(
                evaluator=evaluator_g0,
                routes=routes,
                shelf_seq=seq3,
                place=place,
                verbose=False,
            )
            if math.isfinite(float(ms3)):
                return seq3, float(ms3), "pick_start_rebuild"

    return shelf_seq, float("inf"), "infeasible"


# ============================================================
# Robust bundle objective
# ============================================================
def _evaluate_robust_bundle(
    *,
    evaluator_cache: Dict[int, Any],
    gammas: List[int],
    rho: float,
    routes: Dict[int, List[int]],
    shelf_seq: Dict[int, List[int]],
    place: Dict[int, int],
) -> Dict[str, Any]:
    ms_by_gamma: Dict[int, float] = {}

    for g in gammas:
        ms, _ = evaluate_two_stage_event_gate(
            evaluator=evaluator_cache[int(g)],
            routes=routes,
            shelf_seq=shelf_seq,
            place=place,
            verbose=False,
        )
        if not math.isfinite(float(ms)):
            return {
                "bundle_obj": float("inf"),
                "max_ms": float("inf"),
                "avg_ms": float("inf"),
                "ms_by_gamma": {int(k): float("inf") for k in gammas},
                "feasible": False,
            }
        ms_by_gamma[int(g)] = float(ms)

    vals = [float(ms_by_gamma[g]) for g in gammas]
    max_ms = max(vals)
    avg_ms = sum(vals) / max(1, len(vals))
    bundle_obj = float(rho) * float(max_ms) + (1.0 - float(rho)) * float(avg_ms)

    return {
        "bundle_obj": float(bundle_obj),
        "max_ms": float(max_ms),
        "avg_ms": float(avg_ms),
        "ms_by_gamma": ms_by_gamma,
        "feasible": True,
    }


def _is_better(new_eval: Dict[str, Any], old_eval: Dict[str, Any], target_gamma: int) -> bool:
    eps = 1e-9
    a = float(new_eval["bundle_obj"])
    b = float(old_eval["bundle_obj"])

    if a < b - eps:
        return True
    if abs(a - b) <= eps:
        a_t = float(new_eval["ms_by_gamma"].get(int(target_gamma), float("inf")))
        b_t = float(old_eval["ms_by_gamma"].get(int(target_gamma), float("inf")))
        if a_t < b_t - eps:
            return True
        if abs(a_t - b_t) <= eps:
            a0 = float(new_eval["ms_by_gamma"].get(0, float("inf")))
            b0 = float(old_eval["ms_by_gamma"].get(0, float("inf")))
            if a0 < b0 - eps:
                return True
    return False


# ============================================================
# Local moves (only place_map + next_map)
# ============================================================
def _move_swap_storage(rng: random.Random, stage: Dict[str, Any]) -> bool:
    keys = [int(i) for i in stage["F"] if int(i) in stage["place_map"]]
    if len(keys) < 2:
        return False
    i1, i2 = rng.sample(keys, 2)
    stage["place_map"][int(i1)], stage["place_map"][int(i2)] = (
        int(stage["place_map"][int(i2)]),
        int(stage["place_map"][int(i1)]),
    )
    return True


def _move_relocate_storage(rng: random.Random, stage: Dict[str, Any]) -> bool:
    keys = [int(i) for i in stage["F"] if int(i) in stage["place_map"]]
    if not keys:
        return False

    used = set(int(x) for x in stage["place_map"].values())
    pool = [int(s) for s in stage["open_cells_before"] if int(s) not in used]
    if not pool:
        return False

    i = int(rng.choice(keys))
    s = int(rng.choice(pool))
    stage["place_map"][int(i)] = int(s)
    return True


def _move_swap_successors(rng: random.Random, stage: Dict[str, Any]) -> bool:
    keys = [int(i) for i, j in stage["next_map"].items() if j is not None]
    if len(keys) < 2:
        return False
    i1, i2 = rng.sample(keys, 2)
    stage["next_map"][int(i1)], stage["next_map"][int(i2)] = (
        stage["next_map"][int(i2)],
        stage["next_map"][int(i1)],
    )
    return True


_MOVE_FUNCS = [
    ("swap_storage", _move_swap_storage),
    ("relocate_storage", _move_relocate_storage),
    ("swap_successors", _move_swap_successors),
]


def _perturb_window_stage_map(
    *,
    rng: random.Random,
    window_stage_map: Dict[int, Dict[str, Any]],
) -> Tuple[Optional[Dict[int, Dict[str, Any]]], str]:
    if not window_stage_map:
        return None, "no_window"

    stage_ids = sorted(int(x) for x in window_stage_map.keys())

    for _ in range(20):
        sid = int(rng.choice(stage_ids))
        move_name, move_func = rng.choice(_MOVE_FUNCS)

        cand = copy.deepcopy(window_stage_map)
        ok = move_func(rng, cand[int(sid)])
        if ok:
            return cand, f"{move_name}@stage{sid}"

    return None, "no_valid_move"


# ============================================================
# Regenerate solution from modified window
# ============================================================
def _regenerate_from_window(
    *,
    evaluator_g0: Any,
    task_shelf_mapping: Dict[int, object],
    ws_fixed_seq: Dict[int, List[int]],
    shelf_ids: List[int],
    erh_cfg: ERHConfig,
    original_seed_stage_plans: List[Dict[str, Any]],
    modified_window_stage_map: Dict[int, Dict[str, Any]],
    window_start: int,
) -> Tuple[Dict[str, Any], List[Any], Dict[str, Any]]:
    overrides: Dict[int, StagePlan] = {}

    for st in original_seed_stage_plans:
        idx = int(st["stage_index"])
        if idx < int(window_start):
            overrides[int(idx)] = _stage_dict_to_obj(st)

    for idx in sorted(modified_window_stage_map.keys()):
        overrides[int(idx)] = _stage_dict_to_obj(modified_window_stage_map[int(idx)])

    sol_obj, sim_ms, cand_stage_plans = solve_ERH(
        evaluator=evaluator_g0,
        task_shelf_mapping=task_shelf_mapping,
        ws_fixed_seq=ws_fixed_seq,
        shelf_ids=shelf_ids,
        cfg=erh_cfg,
        stage_overrides=overrides,
    )

    cand_sol = _sol_obj_to_dict(sol_obj)

    repaired_seq, repaired_ms0, repair_mode = _repair_candidate_shelf_seq(
        evaluator_g0=evaluator_g0,
        routes=cand_sol["routes"],
        shelf_seq=cand_sol["shelf_seq"],
        place=cand_sol["place"],
        task_shelf_mapping=task_shelf_mapping,
    )
    cand_sol["shelf_seq"] = repaired_seq

    meta = {
        "sim_makespan": float(sim_ms),
        "repair_mode": str(repair_mode),
        "gamma0_eval_after_repair": float(repaired_ms0),
    }
    return cand_sol, cand_stage_plans, meta


# ============================================================
# Save outputs
# ============================================================
def _save_refine_outputs(
    *,
    out_dir: Path,
    best_solution: Dict[str, Any],
    best_stage_plans: List[Any],
    info: Dict[str, Any],
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)

    sol_json = {
        "routes": {int(r): [int(x) for x in seq] for r, seq in best_solution["routes"].items()},
        "shelf_seq": {int(c): [int(x) for x in seq] for c, seq in best_solution["shelf_seq"].items()},
        "place": {int(j): int(s) for j, s in best_solution["place"].items()},
    }
    stages_json = [_stage_any_to_dict(st) for st in best_stage_plans]

    (out_dir / "refined_solution.json").write_text(
        json.dumps(sol_json, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (out_dir / "refined_stage_plans.json").write_text(
        json.dumps(stages_json, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (out_dir / "refined_info.json").write_text(
        json.dumps(_json_safe(info), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


# ============================================================
# Main
# ============================================================
def main() -> int:
    args = parse_args()

    bundle_dir = _resolve_bundle_dir(prefix=str(args.prefix), bundle_dir=str(args.bundle_dir))
    score_json = _resolve_score_json(bundle_dir=bundle_dir, score_json=str(args.score_json))
    scen_dir = _resolve_existing_dir(str(args.scen_dir))

    seed_solution = _load_seed_solution(bundle_dir)
    seed_stage_plans = _load_seed_stage_plans(bundle_dir)
    score_data = _load_json(score_json)

    stage_count = len(seed_stage_plans)
    if stage_count == 0:
        raise RuntimeError("seed_stage_plans.json is empty.")

    gammas = sorted(set(int(g) for g in (args.gammas or [0, 1, 3, 5])))
    if 0 not in gammas:
        gammas = [0] + gammas

    top_rows = score_data.get("all_stages", []) or []
    if not top_rows:
        raise RuntimeError("Stage score json has no all_stages content.")

    if int(args.stage_index) > 0:
        target_stage = int(args.stage_index)
        window = _window_from_stage(target_stage, stage_count, radius=1)
    else:
        target_stage = int(top_rows[0]["stage_index"])
        window = [int(x) for x in top_rows[0].get("suggested_window_r1", [])]

    window = [int(x) for x in window if 1 <= int(x) <= int(stage_count)]
    if not window:
        raise RuntimeError("Window is empty after normalization.")

    window_start = min(window)
    window_end = max(window)

    sc = build_scenario_from_prefix(
        prefix=str(args.prefix),
        distance=distance,
        D_setup=2.0,
        gamma_budget=0,
        K_near=12,
        scen_dir=str(scen_dir),
    )

    task_shelf_mapping = {int(k): int(v) for k, v in sc.task_shelf.items()}
    ws_fixed_seq = {int(k): [int(x) for x in seq] for k, seq in sc.ws_fixed_seq.items()}
    shelf_ids = sorted(int(s) for s in sc.shelf_init.keys())

    evaluator_cache = {int(g): build_evaluator(sc=sc, gamma=int(g)) for g in gammas}
    evaluator_g0 = evaluator_cache[0]

    erh_cfg = ERHConfig(
        Q=int(args.q),
        seed=int(args.seed),
        verbose=False,
        release_mode=str(args.release_mode),
    )

    # baseline
    baseline_repaired_seq, baseline_ms0, baseline_repair_mode = _repair_candidate_shelf_seq(
        evaluator_g0=evaluator_g0,
        routes=seed_solution["routes"],
        shelf_seq=seed_solution["shelf_seq"],
        place=seed_solution["place"],
        task_shelf_mapping=task_shelf_mapping,
    )
    seed_solution["shelf_seq"] = baseline_repaired_seq

    baseline_eval = _evaluate_robust_bundle(
        evaluator_cache=evaluator_cache,
        gammas=gammas,
        rho=float(args.rho),
        routes=seed_solution["routes"],
        shelf_seq=seed_solution["shelf_seq"],
        place=seed_solution["place"],
    )

    current_solution = copy.deepcopy(seed_solution)
    current_stage_plans = copy.deepcopy(seed_stage_plans)
    current_eval = copy.deepcopy(baseline_eval)

    best_solution = copy.deepcopy(seed_solution)
    best_stage_plans = copy.deepcopy(seed_stage_plans)
    best_eval = copy.deepcopy(baseline_eval)
    best_iter = 0

    rng_seed = int(args.seed) if int(args.seed) != 0 else 11
    rng = random.Random(rng_seed)

    print("=== ROBUST_STAGE_REFINE_V1 ===")
    print(f"prefix={args.prefix}")
    print(f"bundle_dir={bundle_dir}")
    print(f"score_json={score_json}")
    print(f"target_stage={target_stage}")
    print(f"window={window}")
    print(f"iters={int(args.iters)}")
    print(f"gammas={gammas}")
    print(f"rho={float(args.rho):.3f}")
    print(
        f"[BASE] repair={baseline_repair_mode} "
        f"g0={baseline_ms0:.3f} "
        f"bundle={best_eval['bundle_obj']:.3f} "
        f"ms_by_gamma={best_eval['ms_by_gamma']}"
    )

    accept_count = 0
    history: List[Dict[str, Any]] = []
    t0 = time.perf_counter()

    for it in range(1, int(args.iters) + 1):
        current_window_map = _extract_stage_map(current_stage_plans, window)
        cand_window_map, move_name = _perturb_window_stage_map(
            rng=rng,
            window_stage_map=current_window_map,
        )
        if cand_window_map is None:
            continue

        cand_solution, cand_stage_plans, cand_meta = _regenerate_from_window(
            evaluator_g0=evaluator_g0,
            task_shelf_mapping=task_shelf_mapping,
            ws_fixed_seq=ws_fixed_seq,
            shelf_ids=shelf_ids,
            erh_cfg=erh_cfg,
            original_seed_stage_plans=seed_stage_plans,
            modified_window_stage_map=cand_window_map,
            window_start=window_start,
        )

        cand_eval = _evaluate_robust_bundle(
            evaluator_cache=evaluator_cache,
            gammas=gammas,
            rho=float(args.rho),
            routes=cand_solution["routes"],
            shelf_seq=cand_solution["shelf_seq"],
            place=cand_solution["place"],
        )

        accepted = _is_better(cand_eval, current_eval, target_gamma=max(gammas))
        improved_best = False

        if accepted:
            accept_count += 1
            current_solution = copy.deepcopy(cand_solution)
            current_stage_plans = copy.deepcopy(cand_stage_plans)
            current_eval = copy.deepcopy(cand_eval)

            if _is_better(cand_eval, best_eval, target_gamma=max(gammas)):
                best_solution = copy.deepcopy(cand_solution)
                best_stage_plans = copy.deepcopy(cand_stage_plans)
                best_eval = copy.deepcopy(cand_eval)
                best_iter = int(it)
                improved_best = True

        row = {
            "iter": int(it),
            "move": str(move_name),
            "accepted": bool(accepted),
            "improved_best": bool(improved_best),
            "bundle_obj": float(cand_eval["bundle_obj"]),
            "ms_by_gamma": {str(k): float(v) for k, v in cand_eval["ms_by_gamma"].items()},
            "repair_mode": str(cand_meta["repair_mode"]),
        }
        history.append(row)

        if accepted or bool(args.verbose):
            tag = "BEST" if improved_best else ("ACCEPT" if accepted else "REJECT")
            print(
                f"[{tag}] it={it:03d} move={move_name} "
                f"bundle={cand_eval['bundle_obj']:.3f} "
                f"g5={cand_eval['ms_by_gamma'].get(max(gammas), float('inf')):.3f} "
                f"repair={cand_meta['repair_mode']}"
            )

    wall = float(time.perf_counter() - t0)

    print("")
    print(
        f"[BEST] iter={best_iter} "
        f"bundle={best_eval['bundle_obj']:.3f} "
        f"max_ms={best_eval['max_ms']:.3f} "
        f"avg_ms={best_eval['avg_ms']:.3f} "
        f"ms_by_gamma={best_eval['ms_by_gamma']}"
    )
    print(f"[SEARCH] accepts={accept_count}/{int(args.iters)} wall_time_sec={wall:.3f}")

    out_dir = bundle_dir / f"robust_refine_stage{target_stage}_r1"
    out_info = {
        "prefix": str(args.prefix),
        "bundle_dir": str(bundle_dir),
        "score_json": str(score_json),
        "target_stage": int(target_stage),
        "window": [int(x) for x in window],
        "iters": int(args.iters),
        "accept_count": int(accept_count),
        "best_iter": int(best_iter),
        "rho": float(args.rho),
        "gammas": [int(g) for g in gammas],
        "baseline_eval": baseline_eval,
        "best_eval": best_eval,
        "wall_time_sec": float(wall),
        "history": history,
    }
    _save_refine_outputs(
        out_dir=out_dir,
        best_solution=best_solution,
        best_stage_plans=best_stage_plans,
        info=out_info,
    )

    print(f"[REFINE] saved to: {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())