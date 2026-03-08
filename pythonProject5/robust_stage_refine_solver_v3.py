from __future__ import annotations

import argparse
import copy
import itertools
import json
import math
import random
import sys
import time
from collections import Counter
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
        description="Adaptive multi-window robust refinement (v3, with joint exact moves)."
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
    ap.add_argument(
        "--sweep-iters",
        type=int,
        default=40,
        help="Local refinement iterations per window in one sweep.",
    )
    ap.add_argument(
        "--iters",
        type=int,
        default=-1,
        help="Deprecated alias for --sweep-iters. If >0, overrides --sweep-iters.",
    )
    ap.add_argument("--seed", type=int, default=0, help="Random seed for local refinement.")
    ap.add_argument("--rho", type=float, default=0.85, help="Bundle objective weight on max makespan.")
    ap.add_argument("--q", type=int, default=3, help="ERH stage size Q.")
    ap.add_argument("--release-mode", choices=["p", "q"], default="p", help="Cell release mode.")
    ap.add_argument("--top-k-stages", type=int, default=4, help="Top-k critical stages to build window pool.")
    ap.add_argument("--window-r", type=int, default=1, choices=[1, 2], help="Initial window radius.")
    ap.add_argument("--max-sweeps", type=int, default=3, help="Maximum sweep rounds.")
    ap.add_argument("--joint-k-storage", type=int, default=3, help="Joint exact storage move size (2~3 recommended).")
    ap.add_argument("--joint-k-next", type=int, default=3, help="Joint exact successor move size (2~3 recommended).")
    ap.add_argument(
        "--stage-index",
        type=int,
        default=-1,
        help="Optional target stage. If >0, use its window only and skip top-k stage pool.",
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
# Stage criticality scoring (in-memory, aligned with score_critical_stages.py)
# ============================================================
def _extract_float_map(diag: Dict[str, Any], key: str) -> Dict[int, float]:
    out: Dict[int, float] = {}
    raw = diag.get(key, {}) or {}
    if not isinstance(raw, dict):
        return out

    for k, v in raw.items():
        try:
            vv = float(v)
            if math.isfinite(vv):
                out[int(k)] = vv
        except Exception:
            continue
    return out


def _extract_finish_times(diag: Dict[str, Any], D: Dict[int, float]) -> Dict[int, float]:
    q_map = _extract_float_map(diag, "q")
    if q_map:
        return q_map

    p_map = _extract_float_map(diag, "p")
    if p_map:
        out: Dict[int, float] = {}
        for j, p in p_map.items():
            if int(j) in D:
                out[int(j)] = float(p) + float(D[int(j)])
        if out:
            return out

    pick_map = _extract_float_map(diag, "pick_start")
    if pick_map:
        out = {}
        for j, t in pick_map.items():
            if int(j) in D:
                out[int(j)] = float(t) + float(D[int(j)])
        if out:
            return out

    return {}


def _compute_stage_end(
    stage_plans: List[Dict[str, Any]],
    finish_times: Dict[int, float],
) -> Tuple[Dict[int, float], Dict[int, int]]:
    stage_end: Dict[int, float] = {}
    covered_cnt: Dict[int, int] = {}
    for st in stage_plans:
        idx = int(st["stage_index"])
        vals = [float(finish_times[j]) for j in st["W"] if int(j) in finish_times]
        stage_end[idx] = max(vals) if vals else 0.0
        covered_cnt[idx] = len(vals)
    return stage_end, covered_cnt


def _normalize_feature(raw: Dict[int, float]) -> Dict[int, float]:
    if not raw:
        return {}

    vals = [float(v) for v in raw.values() if math.isfinite(float(v))]
    if not vals:
        return {int(k): 0.0 for k in raw.keys()}

    lo = min(vals)
    hi = max(vals)
    if abs(hi - lo) <= 1e-12:
        fill = 1.0 if hi > 0 else 0.0
        return {int(k): fill for k in raw.keys()}

    return {
        int(k): (float(v) - lo) / (hi - lo) if math.isfinite(float(v)) else 0.0
        for k, v in raw.items()
    }


def _evaluate_one_gamma(
    *,
    evaluator: Any,
    seed_solution: Dict[str, Dict[int, Any]],
) -> Tuple[float, Dict[str, Any], str]:
    ms, diag = evaluate_two_stage_event_gate(
        evaluator=evaluator,
        routes=seed_solution["routes"],
        shelf_seq=seed_solution["shelf_seq"],
        place=seed_solution["place"],
        verbose=False,
    )
    if math.isfinite(float(ms)):
        return float(ms), diag if isinstance(diag, dict) else {}, "event"

    ms2, diag2 = evaluate_rough_legacy(
        evaluator=evaluator,
        routes=seed_solution["routes"],
        shelf_seq=seed_solution["shelf_seq"],
        place=seed_solution["place"],
        verbose=False,
    )
    return float(ms2), diag2 if isinstance(diag2, dict) else {}, "rough_legacy"


def _score_stages(
    *,
    gammas: List[int],
    seed_solution: Dict[str, Dict[int, Any]],
    stage_plans: List[Dict[str, Any]],
    task_shelf_mapping: Dict[int, int],
    D: Dict[int, float],
    evaluator_cache: Dict[int, Any],
) -> Dict[str, Any]:
    stage_count = len(stage_plans)
    if stage_count == 0:
        return {"stage_count": 0, "all_stages": [], "top_k": [], "ms_by_gamma": {}, "eval_source_by_gamma": {}}

    ms_by_gamma: Dict[int, float] = {}
    source_by_gamma: Dict[int, str] = {}
    stage_end_by_gamma: Dict[int, Dict[int, float]] = {}
    stage_cover_by_gamma: Dict[int, Dict[int, int]] = {}

    for g in gammas:
        ms, diag, source = _evaluate_one_gamma(
            evaluator=evaluator_cache[int(g)],
            seed_solution=seed_solution,
        )
        finish_times = _extract_finish_times(diag, D)
        stage_end, covered = _compute_stage_end(stage_plans, finish_times)

        ms_by_gamma[int(g)] = float(ms)
        source_by_gamma[int(g)] = str(source)
        stage_end_by_gamma[int(g)] = stage_end
        stage_cover_by_gamma[int(g)] = covered

    g_target = max(gammas)
    pos_gammas = [g for g in gammas if g > 0]
    weight_sum = float(sum(pos_gammas)) if pos_gammas else 1.0
    gamma_weights = {int(g): float(g) / weight_sum for g in pos_gammas}

    cell_freq = Counter()
    for st in stage_plans:
        for s in st["place_map"].values():
            cell_freq[int(s)] += 1

    future_W_after: Dict[int, List[int]] = {}
    for st in stage_plans:
        idx = int(st["stage_index"])
        future: List[int] = []
        for st2 in stage_plans:
            idx2 = int(st2["stage_index"])
            if idx2 > idx:
                future.extend(int(j) for j in st2["W"])
        future_W_after[idx] = future

    tail_ratio_raw: Dict[int, float] = {}
    gamma_delay_raw: Dict[int, float] = {}
    future_rack_raw: Dict[int, float] = {}
    cell_pressure_raw: Dict[int, float] = {}
    stage_size_raw: Dict[int, float] = {}

    for st in stage_plans:
        idx = int(st["stage_index"])
        F = [int(x) for x in st["F"]]
        W = [int(x) for x in st["W"]]

        ms_target = float(ms_by_gamma.get(int(g_target), float("inf")))
        end_target = float(stage_end_by_gamma.get(int(g_target), {}).get(idx, 0.0))
        if math.isfinite(ms_target) and ms_target > 1e-9:
            tail_ratio_raw[idx] = end_target / ms_target
        else:
            tail_ratio_raw[idx] = 0.0

        end0 = float(stage_end_by_gamma.get(0, {}).get(idx, 0.0))
        delay_bundle = 0.0
        for g in pos_gammas:
            endg = float(stage_end_by_gamma.get(int(g), {}).get(idx, end0))
            delay_bundle += float(gamma_weights[int(g)]) * max(0.0, endg - end0)
        gamma_delay_raw[idx] = float(delay_bundle)

        touched_racks = {
            int(task_shelf_mapping[j])
            for j in (F + W)
            if int(j) in task_shelf_mapping
        }
        future_tasks = future_W_after.get(idx, [])
        future_rack_raw[idx] = float(
            sum(1 for j in future_tasks if int(task_shelf_mapping.get(int(j), -1)) in touched_racks)
        )

        stage_cells = [int(s) for s in st["place_map"].values()]
        cell_pressure_raw[idx] = float(
            sum(max(0, int(cell_freq[int(s)]) - 1) for s in stage_cells)
        )
        stage_size_raw[idx] = float(len(F) + len(W))

    tail_ratio_n = _normalize_feature(tail_ratio_raw)
    gamma_delay_n = _normalize_feature(gamma_delay_raw)
    future_rack_n = _normalize_feature(future_rack_raw)
    cell_pressure_n = _normalize_feature(cell_pressure_raw)
    stage_size_n = _normalize_feature(stage_size_raw)

    results: List[Dict[str, Any]] = []
    for st in stage_plans:
        idx = int(st["stage_index"])
        score = (
            0.45 * float(tail_ratio_n.get(idx, 0.0))
            + 0.30 * float(gamma_delay_n.get(idx, 0.0))
            + 0.15 * float(future_rack_n.get(idx, 0.0))
            + 0.05 * float(cell_pressure_n.get(idx, 0.0))
            + 0.05 * float(stage_size_n.get(idx, 0.0))
        )

        row = {
            "stage_index": idx,
            "score": float(score),
            "suggested_window_r1": _window_from_stage(idx, stage_count, radius=1),
            "suggested_window_r2": _window_from_stage(idx, stage_count, radius=2),
            "features_raw": {
                "tail_ratio_target_gamma": float(tail_ratio_raw.get(idx, 0.0)),
                "gamma_delay_bundle": float(gamma_delay_raw.get(idx, 0.0)),
                "future_rack_pressure": float(future_rack_raw.get(idx, 0.0)),
                "cell_pressure": float(cell_pressure_raw.get(idx, 0.0)),
                "stage_size": float(stage_size_raw.get(idx, 0.0)),
            },
            "stage_end_by_gamma": {
                str(g): float(stage_end_by_gamma.get(int(g), {}).get(idx, 0.0))
                for g in gammas
            },
            "covered_tasks_by_gamma": {
                str(g): int(stage_cover_by_gamma.get(int(g), {}).get(idx, 0))
                for g in gammas
            },
        }
        results.append(row)

    results.sort(key=lambda x: (-float(x["score"]), int(x["stage_index"])))
    return {
        "gammas": [int(g) for g in gammas],
        "ms_by_gamma": {str(g): float(ms_by_gamma[int(g)]) for g in gammas},
        "eval_source_by_gamma": {str(g): str(source_by_gamma[int(g)]) for g in gammas},
        "stage_count": int(stage_count),
        "top_k": results[: min(5, len(results))],
        "all_stages": results,
    }


def _print_top_stages(score_data: Dict[str, Any], top_k: int) -> None:
    rows = score_data.get("all_stages", []) or []
    print("")
    print(f"=== TOP {max(1, int(top_k))} CRITICAL STAGES ===")
    for row in rows[: max(1, int(top_k))]:
        print(
            f"stage={int(row['stage_index']):2d}  "
            f"score={float(row['score']):.4f}  "
            f"window_r1={row.get('suggested_window_r1', [])}  "
            f"tail={float(row.get('features_raw', {}).get('tail_ratio_target_gamma', 0.0)):.4f}  "
            f"delay={float(row.get('features_raw', {}).get('gamma_delay_bundle', 0.0)):.4f}  "
            f"future_rack={float(row.get('features_raw', {}).get('future_rack_pressure', 0.0)):.1f}"
        )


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
# V2 windows + local moves
# ============================================================
def build_candidate_windows(
    *,
    score_data: Dict[str, Any],
    stage_count: int,
    top_k_stages: int,
    window_r: int,
    forced_stage_index: int = -1,
) -> List[List[int]]:
    if int(stage_count) <= 0:
        return []

    if int(forced_stage_index) > 0:
        return [_window_from_stage(int(forced_stage_index), int(stage_count), radius=int(window_r))]

    rows = score_data.get("all_stages", []) or []
    if not rows:
        return [_window_from_stage(1, int(stage_count), radius=int(window_r))]

    key = "suggested_window_r1" if int(window_r) <= 1 else "suggested_window_r2"
    out: List[List[int]] = []
    seen = set()

    for row in rows[: max(1, int(top_k_stages))]:
        idx = int(row.get("stage_index", 1))
        raw = row.get(key, None)
        if not raw:
            raw = _window_from_stage(idx, int(stage_count), radius=int(window_r))
        w = [int(x) for x in raw if 1 <= int(x) <= int(stage_count)]
        if not w:
            continue
        k = tuple(w)
        if k in seen:
            continue
        seen.add(k)
        out.append(w)

    if not out:
        out.append(_window_from_stage(int(rows[0].get("stage_index", 1)), int(stage_count), radius=int(window_r)))
    return out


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


def _move_swap_next(rng: random.Random, stage: Dict[str, Any]) -> bool:
    keys = [int(i) for i, j in stage["next_map"].items() if j is not None]
    if len(keys) < 2:
        return False
    i1, i2 = rng.sample(keys, 2)
    stage["next_map"][int(i1)], stage["next_map"][int(i2)] = (
        stage["next_map"][int(i2)],
        stage["next_map"][int(i1)],
    )
    return True


def _apply_one_storage_move(rng: random.Random, stage: Dict[str, Any]) -> bool:
    if rng.random() < 0.5:
        if _move_swap_storage(rng, stage):
            return True
        return _move_relocate_storage(rng, stage)
    if _move_relocate_storage(rng, stage):
        return True
    return _move_swap_storage(rng, stage)


def mutate_stage_plan_local(stage_plan: Dict[str, Any], move_type: str, rng: random.Random) -> bool:
    if str(move_type) == "swap_storage":
        return _move_swap_storage(rng, stage_plan)
    if str(move_type) == "relocate_storage":
        return _move_relocate_storage(rng, stage_plan)
    if str(move_type) == "swap_next":
        return _move_swap_next(rng, stage_plan)
    if str(move_type) == "joint_storage_next":
        cand = copy.deepcopy(stage_plan)
        ok_a = _move_relocate_storage(rng, cand)
        ok_b = _move_swap_next(rng, cand)
        if ok_a and ok_b:
            stage_plan.clear()
            stage_plan.update(cand)
            return True
        return False
    return False


def mutate_window_stage_plans(
    *,
    seed_stage_plans: List[Dict[str, Any]],
    window_stages: List[int],
    move_type: str,
    rng: random.Random,
) -> Tuple[Optional[Dict[int, Dict[str, Any]]], str]:
    window_stage_map = _extract_stage_map(seed_stage_plans, window_stages)
    if not window_stage_map:
        return None, "no_window"

    stage_ids = sorted(int(x) for x in window_stage_map.keys())

    for _ in range(30):
        cand = copy.deepcopy(window_stage_map)

        if str(move_type) == "two_stage_storage_move":
            pairs = [(a, b) for a, b in zip(stage_ids, stage_ids[1:]) if int(b) == int(a) + 1]
            if not pairs:
                continue
            s1, s2 = rng.choice(pairs)
            ok1 = _apply_one_storage_move(rng, cand[int(s1)])
            ok2 = _apply_one_storage_move(rng, cand[int(s2)])
            if ok1 and ok2:
                return cand, f"two_stage_storage_move@{s1},{s2}"
            continue

        sid = int(rng.choice(stage_ids))
        ok = mutate_stage_plan_local(cand[int(sid)], str(move_type), rng)
        if ok:
            return cand, f"{move_type}@stage{sid}"

    return None, "no_valid_move"


# ============================================================
# V3 exact joint moves
# ============================================================
def _cell_distance(a: int, b: int, cell_coords: Dict[int, Tuple[int, int]]) -> float:
    ca = cell_coords.get(int(a), None)
    cb = cell_coords.get(int(b), None)
    if ca is None or cb is None:
        return float(abs(int(a) - int(b)))
    return float(abs(int(ca[0]) - int(cb[0])) + abs(int(ca[1]) - int(cb[1])))


def rank_storage_tasks_for_exact(
    *,
    stage_plan: Dict[str, Any],
    future_stage_plans: List[Dict[str, Any]],
    task_shelf_mapping: Dict[int, int],
    cell_coords: Dict[int, Tuple[int, int]],
) -> List[int]:
    future_w = [int(j) for st in future_stage_plans for j in st.get("W", [])]
    future_cells = [int(s) for st in future_stage_plans for s in st.get("place_map", {}).values()]

    candidates = [int(i) for i in stage_plan.get("F", []) if int(i) in stage_plan.get("place_map", {})]
    if not candidates:
        return []

    def _score(i: int) -> Tuple[float, float, float, int]:
        rack = int(task_shelf_mapping.get(int(i), -1))
        future_rack_pressure = float(sum(1 for j in future_w if int(task_shelf_mapping.get(int(j), -2)) == rack))

        cur_cell = int(stage_plan["place_map"][int(i)])
        same_use = float(sum(1 for s in future_cells if int(s) == cur_cell))
        near_use = float(sum(1 for s in future_cells if _cell_distance(cur_cell, int(s), cell_coords) <= 2.0))
        current_cell_pressure = same_use + 0.2 * near_use

        score = 2.0 * future_rack_pressure + 1.0 * current_cell_pressure
        return (float(score), float(future_rack_pressure), float(current_cell_pressure), -int(i))

    ranked = sorted(candidates, key=_score, reverse=True)
    return [int(x) for x in ranked]


def rank_next_tasks_for_exact(
    *,
    stage_plan: Dict[str, Any],
    future_stage_plans: List[Dict[str, Any]],
    task_shelf_mapping: Dict[int, int],
    D: Dict[int, float],
) -> List[int]:
    future_w = [int(j) for st in future_stage_plans for j in st.get("W", [])]
    candidates = [int(i) for i, j in stage_plan.get("next_map", {}).items() if j is not None]
    if not candidates:
        return []

    def _score(i: int) -> Tuple[float, float, float, int]:
        j = int(stage_plan["next_map"][int(i)])
        rack_j = int(task_shelf_mapping.get(int(j), -1))
        future_rack_pressure = float(sum(1 for t in future_w if int(task_shelf_mapping.get(int(t), -2)) == rack_j))
        dj = float(D.get(int(j), 0.0))
        score = 1.5 * dj + 1.0 * future_rack_pressure
        return (float(score), float(dj), float(future_rack_pressure), -int(i))

    ranked = sorted(candidates, key=_score, reverse=True)
    return [int(x) for x in ranked]


def best_joint_storage_assignment(
    *,
    working_stage_plans: List[Dict[str, Any]],
    window: List[int],
    joint_k_storage: int,
    current_eval: Dict[str, Any],
    target_gamma: int,
    gammas: List[int],
    rho: float,
    evaluator_cache: Dict[int, Any],
    evaluator_g0: Any,
    task_shelf_mapping: Dict[int, object],
    ws_fixed_seq: Dict[int, List[int]],
    shelf_ids: List[int],
    erh_cfg: ERHConfig,
    cell_coords: Dict[int, Tuple[int, int]],
) -> Optional[Dict[str, Any]]:
    window_stage_map = _extract_stage_map(working_stage_plans, window)
    if not window_stage_map:
        return None

    stage_candidates: List[Tuple[float, int, List[int]]] = []
    for sid in sorted(int(x) for x in window_stage_map.keys()):
        st = window_stage_map[int(sid)]
        future_stage_plans = [st2 for st2 in working_stage_plans if int(st2["stage_index"]) > int(sid)]
        ranked = rank_storage_tasks_for_exact(
            stage_plan=st,
            future_stage_plans=future_stage_plans,
            task_shelf_mapping={int(k): int(v) for k, v in task_shelf_mapping.items()},
            cell_coords=cell_coords,
        )
        if len(ranked) >= 2:
            stage_score = float(len(ranked))
            stage_candidates.append((stage_score, int(sid), ranked))
    if not stage_candidates:
        return None

    stage_candidates.sort(key=lambda x: (-x[0], x[1]))
    _, sid, ranked_tasks = stage_candidates[0]
    tasks = [int(x) for x in ranked_tasks]
    k = min(max(2, int(joint_k_storage)), len(tasks), 3)
    selected = tasks[:k]
    if len(selected) < 2:
        return None

    stage_base = window_stage_map[int(sid)]
    place_map_base = {int(k0): int(v0) for k0, v0 in stage_base["place_map"].items()}
    fixed_used = {
        int(cell)
        for task, cell in place_map_base.items()
        if int(task) not in set(selected)
    }
    open_pool = [int(s) for s in stage_base["open_cells_before"] if int(s) not in fixed_used]

    candidate_lists: List[List[int]] = []
    for task in selected:
        cur_cell = int(place_map_base[int(task)])
        ranked = sorted(open_pool, key=lambda s: (_cell_distance(cur_cell, int(s), cell_coords), int(s)))
        cand_cells: List[int] = [int(cur_cell)]
        for s in ranked:
            if int(s) not in cand_cells:
                cand_cells.append(int(s))
            if len(cand_cells) >= 3:
                break
        candidate_lists.append(cand_cells)

    best_result: Optional[Dict[str, Any]] = None
    best_eval = copy.deepcopy(current_eval)
    window_start = min(int(x) for x in window)

    for combo in itertools.product(*candidate_lists):
        combo_cells = [int(x) for x in combo]
        if all(int(place_map_base[int(t)]) == int(c) for t, c in zip(selected, combo_cells)):
            continue
        if len(set(combo_cells)) != len(combo_cells):
            continue
        if any(int(c) in fixed_used for c in combo_cells):
            continue

        cand_window_map = copy.deepcopy(window_stage_map)
        for t, c in zip(selected, combo_cells):
            cand_window_map[int(sid)]["place_map"][int(t)] = int(c)

        vals = [int(v) for v in cand_window_map[int(sid)]["place_map"].values()]
        if len(vals) != len(set(vals)):
            continue

        try:
            cand_solution, cand_stage_plans, cand_meta = _regenerate_from_window(
                evaluator_g0=evaluator_g0,
                task_shelf_mapping=task_shelf_mapping,
                ws_fixed_seq=ws_fixed_seq,
                shelf_ids=shelf_ids,
                erh_cfg=erh_cfg,
                original_seed_stage_plans=working_stage_plans,
                modified_window_stage_map=cand_window_map,
                window_start=window_start,
            )
        except Exception:
            continue

        cand_stage_plan_dicts = [_stage_any_to_dict(st) for st in cand_stage_plans]
        cand_eval = _evaluate_robust_bundle(
            evaluator_cache=evaluator_cache,
            gammas=gammas,
            rho=float(rho),
            routes=cand_solution["routes"],
            shelf_seq=cand_solution["shelf_seq"],
            place=cand_solution["place"],
        )

        if _is_better(cand_eval, best_eval, target_gamma=int(target_gamma)):
            best_eval = copy.deepcopy(cand_eval)
            tag = ",".join(str(int(x)) for x in selected)
            best_result = {
                "move_name": f"joint_storage_exact@stage{int(sid)}[{tag}]",
                "solution": cand_solution,
                "stage_plans": cand_stage_plan_dicts,
                "meta": cand_meta,
                "eval": cand_eval,
            }

    return best_result


def best_joint_next_assignment(
    *,
    working_stage_plans: List[Dict[str, Any]],
    window: List[int],
    joint_k_next: int,
    current_eval: Dict[str, Any],
    target_gamma: int,
    gammas: List[int],
    rho: float,
    evaluator_cache: Dict[int, Any],
    evaluator_g0: Any,
    task_shelf_mapping: Dict[int, object],
    ws_fixed_seq: Dict[int, List[int]],
    shelf_ids: List[int],
    erh_cfg: ERHConfig,
    D: Dict[int, float],
) -> Optional[Dict[str, Any]]:
    window_stage_map = _extract_stage_map(working_stage_plans, window)
    if not window_stage_map:
        return None

    stage_candidates: List[Tuple[float, int, List[int]]] = []
    for sid in sorted(int(x) for x in window_stage_map.keys()):
        st = window_stage_map[int(sid)]
        future_stage_plans = [st2 for st2 in working_stage_plans if int(st2["stage_index"]) > int(sid)]
        ranked = rank_next_tasks_for_exact(
            stage_plan=st,
            future_stage_plans=future_stage_plans,
            task_shelf_mapping={int(k): int(v) for k, v in task_shelf_mapping.items()},
            D=D,
        )
        if len(ranked) >= 2:
            stage_score = float(len(ranked))
            stage_candidates.append((stage_score, int(sid), ranked))
    if not stage_candidates:
        return None

    stage_candidates.sort(key=lambda x: (-x[0], x[1]))
    _, sid, pairs = stage_candidates[0]
    k = min(max(2, int(joint_k_next)), len(pairs), 3)
    selected = pairs[:k]
    if len(selected) < 2:
        return None

    stage_base = window_stage_map[int(sid)]
    succs = [int(stage_base["next_map"][int(i)]) for i in selected]
    perms = sorted(set(itertools.permutations(succs, len(succs))))

    best_result: Optional[Dict[str, Any]] = None
    best_eval = copy.deepcopy(current_eval)
    window_start = min(int(x) for x in window)

    for perm in perms:
        if tuple(int(x) for x in perm) == tuple(int(x) for x in succs):
            continue

        cand_window_map = copy.deepcopy(window_stage_map)
        for i, j in zip(selected, perm):
            cand_window_map[int(sid)]["next_map"][int(i)] = int(j)

        try:
            cand_solution, cand_stage_plans, cand_meta = _regenerate_from_window(
                evaluator_g0=evaluator_g0,
                task_shelf_mapping=task_shelf_mapping,
                ws_fixed_seq=ws_fixed_seq,
                shelf_ids=shelf_ids,
                erh_cfg=erh_cfg,
                original_seed_stage_plans=working_stage_plans,
                modified_window_stage_map=cand_window_map,
                window_start=window_start,
            )
        except Exception:
            continue

        cand_stage_plan_dicts = [_stage_any_to_dict(st) for st in cand_stage_plans]
        cand_eval = _evaluate_robust_bundle(
            evaluator_cache=evaluator_cache,
            gammas=gammas,
            rho=float(rho),
            routes=cand_solution["routes"],
            shelf_seq=cand_solution["shelf_seq"],
            place=cand_solution["place"],
        )

        if _is_better(cand_eval, best_eval, target_gamma=int(target_gamma)):
            best_eval = copy.deepcopy(cand_eval)
            tag = ",".join(str(int(x)) for x in selected)
            best_result = {
                "move_name": f"joint_next_exact@stage{int(sid)}[{tag}]",
                "solution": cand_solution,
                "stage_plans": cand_stage_plan_dicts,
                "meta": cand_meta,
                "eval": cand_eval,
            }

    return best_result


def best_joint_storage_next_assignment(
    *,
    working_stage_plans: List[Dict[str, Any]],
    window: List[int],
    current_eval: Dict[str, Any],
    target_gamma: int,
    gammas: List[int],
    rho: float,
    evaluator_cache: Dict[int, Any],
    evaluator_g0: Any,
    task_shelf_mapping: Dict[int, object],
    ws_fixed_seq: Dict[int, List[int]],
    shelf_ids: List[int],
    erh_cfg: ERHConfig,
    D: Dict[int, float],
    cell_coords: Dict[int, Tuple[int, int]],
) -> Optional[Dict[str, Any]]:
    window_stage_map = _extract_stage_map(working_stage_plans, window)
    if not window_stage_map:
        return None

    stage_pick: Optional[Tuple[int, List[int]]] = None
    for sid in sorted(int(x) for x in window_stage_map.keys()):
        st = window_stage_map[int(sid)]
        candidates = [
            int(i)
            for i in st.get("F", [])
            if int(i) in st.get("place_map", {}) and st.get("next_map", {}).get(int(i), None) is not None
        ]
        if len(candidates) < 2:
            continue

        future_stage_plans = [st2 for st2 in working_stage_plans if int(st2["stage_index"]) > int(sid)]
        rank_s = rank_storage_tasks_for_exact(
            stage_plan=st,
            future_stage_plans=future_stage_plans,
            task_shelf_mapping={int(k): int(v) for k, v in task_shelf_mapping.items()},
            cell_coords=cell_coords,
        )
        rank_n = rank_next_tasks_for_exact(
            stage_plan=st,
            future_stage_plans=future_stage_plans,
            task_shelf_mapping={int(k): int(v) for k, v in task_shelf_mapping.items()},
            D=D,
        )
        score_map: Dict[int, float] = {}
        for t in candidates:
            rs = (len(rank_s) - rank_s.index(int(t))) if int(t) in rank_s else 0
            rn = (len(rank_n) - rank_n.index(int(t))) if int(t) in rank_n else 0
            score_map[int(t)] = float(rs + rn)
        chosen = sorted(candidates, key=lambda x: (-score_map[int(x)], int(x)))[:2]
        stage_pick = (int(sid), [int(x) for x in chosen])
        break

    if stage_pick is None:
        return None

    sid, selected = stage_pick
    st = window_stage_map[int(sid)]
    place_map_base = {int(k0): int(v0) for k0, v0 in st["place_map"].items()}
    fixed_used = {int(cell) for task, cell in place_map_base.items() if int(task) not in set(selected)}
    open_pool = [int(s) for s in st["open_cells_before"] if int(s) not in fixed_used]
    succs = [int(st["next_map"][int(i)]) for i in selected]
    succ_perms = sorted(set(itertools.permutations(succs, len(succs))))

    cand_cells_by_task: Dict[int, List[int]] = {}
    for task in selected:
        cur_cell = int(place_map_base[int(task)])
        ranked_cells = sorted(open_pool, key=lambda s: (_cell_distance(cur_cell, int(s), cell_coords), int(s)))
        cands = [int(cur_cell)]
        for s in ranked_cells:
            if int(s) not in cands:
                cands.append(int(s))
            if len(cands) >= 3:
                break
        cand_cells_by_task[int(task)] = cands

    best_result: Optional[Dict[str, Any]] = None
    best_eval = copy.deepcopy(current_eval)
    window_start = min(int(x) for x in window)

    for c1 in cand_cells_by_task[int(selected[0])]:
        for c2 in cand_cells_by_task[int(selected[1])]:
            if int(c1) == int(c2):
                continue
            if int(c1) in fixed_used or int(c2) in fixed_used:
                continue
            if int(c1) == int(place_map_base[int(selected[0])]) and int(c2) == int(place_map_base[int(selected[1])]):
                base_cells_same = True
            else:
                base_cells_same = False

            for perm in succ_perms:
                if base_cells_same and tuple(int(x) for x in perm) == tuple(int(x) for x in succs):
                    continue

                cand_window_map = copy.deepcopy(window_stage_map)
                cand_window_map[int(sid)]["place_map"][int(selected[0])] = int(c1)
                cand_window_map[int(sid)]["place_map"][int(selected[1])] = int(c2)
                cand_window_map[int(sid)]["next_map"][int(selected[0])] = int(perm[0])
                cand_window_map[int(sid)]["next_map"][int(selected[1])] = int(perm[1])

                try:
                    cand_solution, cand_stage_plans, cand_meta = _regenerate_from_window(
                        evaluator_g0=evaluator_g0,
                        task_shelf_mapping=task_shelf_mapping,
                        ws_fixed_seq=ws_fixed_seq,
                        shelf_ids=shelf_ids,
                        erh_cfg=erh_cfg,
                        original_seed_stage_plans=working_stage_plans,
                        modified_window_stage_map=cand_window_map,
                        window_start=window_start,
                    )
                except Exception:
                    continue

                cand_stage_plan_dicts = [_stage_any_to_dict(st2) for st2 in cand_stage_plans]
                cand_eval = _evaluate_robust_bundle(
                    evaluator_cache=evaluator_cache,
                    gammas=gammas,
                    rho=float(rho),
                    routes=cand_solution["routes"],
                    shelf_seq=cand_solution["shelf_seq"],
                    place=cand_solution["place"],
                )

                if _is_better(cand_eval, best_eval, target_gamma=int(target_gamma)):
                    best_eval = copy.deepcopy(cand_eval)
                    tag = ",".join(str(int(x)) for x in selected)
                    best_result = {
                        "move_name": f"joint_storage_next_exact@stage{int(sid)}[{tag}]",
                        "solution": cand_solution,
                        "stage_plans": cand_stage_plan_dicts,
                        "meta": cand_meta,
                        "eval": cand_eval,
                    }

    return best_result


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
# V2 search routines
# ============================================================
def run_one_window_refine(
    *,
    current_solution: Dict[str, Any],
    current_stage_plans: List[Dict[str, Any]],
    current_eval: Dict[str, Any],
    window: List[int],
    sweep_iters: int,
    rng_seed: int,
    target_gamma: int,
    gammas: List[int],
    rho: float,
    evaluator_cache: Dict[int, Any],
    evaluator_g0: Any,
    task_shelf_mapping: Dict[int, object],
    ws_fixed_seq: Dict[int, List[int]],
    shelf_ids: List[int],
    erh_cfg: ERHConfig,
    joint_k_storage: int,
    joint_k_next: int,
    cell_coords: Dict[int, Tuple[int, int]],
    D: Dict[int, float],
    verbose: bool = False,
) -> Dict[str, Any]:
    rng = random.Random(int(rng_seed))
    window_start = min(int(x) for x in window)

    working_solution = copy.deepcopy(current_solution)
    working_stage_plans = copy.deepcopy(current_stage_plans)
    working_eval = copy.deepcopy(current_eval)

    best_solution = copy.deepcopy(current_solution)
    best_stage_plans = copy.deepcopy(current_stage_plans)
    best_eval = copy.deepcopy(current_eval)
    best_iter = 0
    accept_count = 0
    history: List[Dict[str, Any]] = []

    move_types = [
        "joint_storage_exact",
        "joint_storage_exact",
        "joint_next_exact",
        "joint_next_exact",
        "joint_storage_next_exact",
        "joint_storage_next_exact",
        "swap_storage",
        "relocate_storage",
        "swap_next",
    ]

    for it in range(1, max(1, int(sweep_iters)) + 1):
        move_type = str(rng.choice(move_types))
        cand_solution: Dict[str, Any]
        cand_stage_plan_dicts: List[Dict[str, Any]]
        cand_meta: Dict[str, Any]
        cand_eval: Dict[str, Any]
        move_name: str

        if move_type == "joint_storage_exact":
            exact = best_joint_storage_assignment(
                working_stage_plans=working_stage_plans,
                window=window,
                joint_k_storage=int(joint_k_storage),
                current_eval=working_eval,
                target_gamma=int(target_gamma),
                gammas=gammas,
                rho=float(rho),
                evaluator_cache=evaluator_cache,
                evaluator_g0=evaluator_g0,
                task_shelf_mapping=task_shelf_mapping,
                ws_fixed_seq=ws_fixed_seq,
                shelf_ids=shelf_ids,
                erh_cfg=erh_cfg,
                cell_coords=cell_coords,
            )
            if exact is None:
                continue
            move_name = str(exact["move_name"])
            cand_solution = exact["solution"]
            cand_stage_plan_dicts = exact["stage_plans"]
            cand_meta = exact["meta"]
            cand_eval = exact["eval"]

        elif move_type == "joint_next_exact":
            exact = best_joint_next_assignment(
                working_stage_plans=working_stage_plans,
                window=window,
                joint_k_next=int(joint_k_next),
                current_eval=working_eval,
                target_gamma=int(target_gamma),
                gammas=gammas,
                rho=float(rho),
                evaluator_cache=evaluator_cache,
                evaluator_g0=evaluator_g0,
                task_shelf_mapping=task_shelf_mapping,
                ws_fixed_seq=ws_fixed_seq,
                shelf_ids=shelf_ids,
                erh_cfg=erh_cfg,
                D=D,
            )
            if exact is None:
                continue
            move_name = str(exact["move_name"])
            cand_solution = exact["solution"]
            cand_stage_plan_dicts = exact["stage_plans"]
            cand_meta = exact["meta"]
            cand_eval = exact["eval"]

        elif move_type == "joint_storage_next_exact":
            exact = best_joint_storage_next_assignment(
                working_stage_plans=working_stage_plans,
                window=window,
                current_eval=working_eval,
                target_gamma=int(target_gamma),
                gammas=gammas,
                rho=float(rho),
                evaluator_cache=evaluator_cache,
                evaluator_g0=evaluator_g0,
                task_shelf_mapping=task_shelf_mapping,
                ws_fixed_seq=ws_fixed_seq,
                shelf_ids=shelf_ids,
                erh_cfg=erh_cfg,
                D=D,
                cell_coords=cell_coords,
            )
            if exact is None:
                continue
            move_name = str(exact["move_name"])
            cand_solution = exact["solution"]
            cand_stage_plan_dicts = exact["stage_plans"]
            cand_meta = exact["meta"]
            cand_eval = exact["eval"]

        else:
            cand_window_map, move_name = mutate_window_stage_plans(
                seed_stage_plans=working_stage_plans,
                window_stages=window,
                move_type=move_type,
                rng=rng,
            )
            if cand_window_map is None:
                continue

            cand_solution, cand_stage_plans, cand_meta = _regenerate_from_window(
                evaluator_g0=evaluator_g0,
                task_shelf_mapping=task_shelf_mapping,
                ws_fixed_seq=ws_fixed_seq,
                shelf_ids=shelf_ids,
                erh_cfg=erh_cfg,
                original_seed_stage_plans=working_stage_plans,
                modified_window_stage_map=cand_window_map,
                window_start=window_start,
            )
            cand_stage_plan_dicts = [_stage_any_to_dict(st) for st in cand_stage_plans]

            cand_eval = _evaluate_robust_bundle(
                evaluator_cache=evaluator_cache,
                gammas=gammas,
                rho=float(rho),
                routes=cand_solution["routes"],
                shelf_seq=cand_solution["shelf_seq"],
                place=cand_solution["place"],
            )

        accepted = _is_better(cand_eval, working_eval, target_gamma=int(target_gamma))
        improved_best = _is_better(cand_eval, best_eval, target_gamma=int(target_gamma))

        if accepted:
            accept_count += 1
            working_solution = copy.deepcopy(cand_solution)
            working_stage_plans = copy.deepcopy(cand_stage_plan_dicts)
            working_eval = copy.deepcopy(cand_eval)

        if improved_best:
            best_solution = copy.deepcopy(cand_solution)
            best_stage_plans = copy.deepcopy(cand_stage_plan_dicts)
            best_eval = copy.deepcopy(cand_eval)
            best_iter = int(it)
            print(
                f"[BEST] it={it:03d} move={move_name} "
                f"bundle={cand_eval['bundle_obj']:.3f} "
                f"g{target_gamma}={cand_eval['ms_by_gamma'].get(int(target_gamma), float('inf')):.3f} "
                f"repair={cand_meta['repair_mode']}"
            )
        elif accepted and bool(verbose):
            print(
                f"[ACCEPT] it={it:03d} move={move_name} "
                f"bundle={cand_eval['bundle_obj']:.3f} "
                f"g{target_gamma}={cand_eval['ms_by_gamma'].get(int(target_gamma), float('inf')):.3f} "
                f"repair={cand_meta['repair_mode']}"
            )

        history.append(
            {
                "iter": int(it),
                "move": str(move_name),
                "accepted": bool(accepted),
                "improved_best": bool(improved_best),
                "bundle_obj": float(cand_eval["bundle_obj"]),
                "repair_mode": str(cand_meta["repair_mode"]),
                "ms_by_gamma": {str(k): float(v) for k, v in cand_eval["ms_by_gamma"].items()},
            }
        )

    improved = _is_better(best_eval, current_eval, target_gamma=int(target_gamma))
    return {
        "improved": bool(improved),
        "window": [int(x) for x in window],
        "best_solution": best_solution,
        "best_stage_plans": [_stage_any_to_dict(st) for st in best_stage_plans],
        "best_eval": best_eval,
        "best_iter": int(best_iter),
        "accept_count": int(accept_count),
        "history": history,
    }


def solve_multistage_refine(
    *,
    score_data: Dict[str, Any],
    seed_solution: Dict[str, Any],
    seed_stage_plans: List[Dict[str, Any]],
    sweep_iters: int,
    max_sweeps: int,
    top_k_stages: int,
    init_window_r: int,
    stage_index: int,
    base_seed: int,
    gammas: List[int],
    rho: float,
    evaluator_cache: Dict[int, Any],
    evaluator_g0: Any,
    task_shelf_mapping: Dict[int, int],
    ws_fixed_seq: Dict[int, List[int]],
    shelf_ids: List[int],
    D: Dict[int, float],
    erh_cfg: ERHConfig,
    joint_k_storage: int,
    joint_k_next: int,
    cell_coords: Dict[int, Tuple[int, int]],
    verbose: bool = False,
) -> Dict[str, Any]:
    stage_count = len(seed_stage_plans)
    target_gamma = max(int(g) for g in gammas)

    current_solution = copy.deepcopy(seed_solution)
    current_stage_plans = copy.deepcopy(seed_stage_plans)
    current_eval = _evaluate_robust_bundle(
        evaluator_cache=evaluator_cache,
        gammas=gammas,
        rho=float(rho),
        routes=current_solution["routes"],
        shelf_seq=current_solution["shelf_seq"],
        place=current_solution["place"],
    )

    best_solution = copy.deepcopy(current_solution)
    best_stage_plans = copy.deepcopy(current_stage_plans)
    best_eval = copy.deepcopy(current_eval)

    current_score = copy.deepcopy(score_data)
    window_r = int(init_window_r)
    total_accepts = 0
    sweep_history: List[Dict[str, Any]] = []
    t0 = time.perf_counter()

    for sweep in range(1, max(1, int(max_sweeps)) + 1):
        windows = build_candidate_windows(
            score_data=current_score,
            stage_count=int(stage_count),
            top_k_stages=int(top_k_stages),
            window_r=int(window_r),
            forced_stage_index=int(stage_index),
        )
        if not windows:
            break

        print("")
        print(f"[SWEEP] idx={sweep} window_r={window_r} windows={windows}")

        improved_in_sweep = False
        window_logs: List[Dict[str, Any]] = []

        for w_idx, window in enumerate(windows, start=1):
            print(f"[WINDOW] sweep={sweep} idx={w_idx}/{len(windows)} window={window}")
            result = run_one_window_refine(
                current_solution=current_solution,
                current_stage_plans=current_stage_plans,
                current_eval=current_eval,
                window=window,
                sweep_iters=int(sweep_iters),
                rng_seed=int(base_seed) + sweep * 1000 + w_idx * 37,
                target_gamma=int(target_gamma),
                gammas=gammas,
                rho=float(rho),
                evaluator_cache=evaluator_cache,
                evaluator_g0=evaluator_g0,
                task_shelf_mapping=task_shelf_mapping,
                ws_fixed_seq=ws_fixed_seq,
                shelf_ids=shelf_ids,
                erh_cfg=erh_cfg,
                joint_k_storage=int(joint_k_storage),
                joint_k_next=int(joint_k_next),
                cell_coords=cell_coords,
                D=D,
                verbose=bool(verbose),
            )

            total_accepts += int(result["accept_count"])
            window_logs.append(
                {
                    "window": [int(x) for x in window],
                    "improved": bool(result["improved"]),
                    "accept_count": int(result["accept_count"]),
                    "best_iter": int(result["best_iter"]),
                    "best_eval": result["best_eval"],
                    "history": result["history"],
                }
            )

            if bool(result["improved"]):
                improved_in_sweep = True
                current_solution = copy.deepcopy(result["best_solution"])
                current_stage_plans = copy.deepcopy(result["best_stage_plans"])
                current_eval = copy.deepcopy(result["best_eval"])

                if _is_better(current_eval, best_eval, target_gamma=int(target_gamma)):
                    best_solution = copy.deepcopy(current_solution)
                    best_stage_plans = copy.deepcopy(current_stage_plans)
                    best_eval = copy.deepcopy(current_eval)

                # rescore after incumbent promotion
                current_score = _score_stages(
                    gammas=gammas,
                    seed_solution=current_solution,
                    stage_plans=current_stage_plans,
                    task_shelf_mapping=task_shelf_mapping,
                    D=D,
                    evaluator_cache=evaluator_cache,
                )
                _print_top_stages(current_score, top_k=max(5, int(top_k_stages)))
                break

        sweep_history.append(
            {
                "sweep": int(sweep),
                "window_r": int(window_r),
                "windows": [[int(x) for x in w] for w in windows],
                "improved": bool(improved_in_sweep),
                "window_logs": window_logs,
                "current_eval": current_eval,
            }
        )

        if not improved_in_sweep:
            if int(window_r) < 2 and int(stage_index) <= 0:
                window_r = 2
                print("[SWEEP] no improvement at r=1, expand to r=2")
                continue
            print("[SWEEP] no improvement after full sweep, stop")
            break

    wall = float(time.perf_counter() - t0)
    return {
        "best_solution": best_solution,
        "best_stage_plans": best_stage_plans,
        "best_eval": best_eval,
        "current_eval": current_eval,
        "total_accepts": int(total_accepts),
        "final_window_r": int(window_r),
        "sweep_history": sweep_history,
        "final_score_data": current_score,
        "wall_time_sec": float(wall),
    }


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

    sweep_iters = int(args.sweep_iters)
    if int(args.iters) > 0:
        sweep_iters = int(args.iters)

    top_rows = score_data.get("all_stages", []) or []
    if int(args.stage_index) <= 0 and not top_rows:
        raise RuntimeError("Stage score json has no all_stages content.")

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
    D = {int(k): float(v) for k, v in sc.D.items()}
    cell_coords = {
        int(k): (int(v[0]), int(v[1]))
        for k, v in sc.S.items()
    }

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

    print("=== ROBUST_STAGE_REFINE_V3 ===")
    print(f"prefix={args.prefix}")
    print(f"bundle_dir={bundle_dir}")
    print(f"score_json={score_json}")
    print(f"top_k_stages={int(args.top_k_stages)}")
    print(f"window_r_init={int(args.window_r)}")
    print(f"sweep_iters={int(sweep_iters)}")
    print(f"max_sweeps={int(args.max_sweeps)}")
    print(f"joint_k_storage={int(args.joint_k_storage)}")
    print(f"joint_k_next={int(args.joint_k_next)}")
    if int(args.stage_index) > 0:
        print(f"forced_stage_index={int(args.stage_index)}")
    print(f"gammas={gammas}")
    print(f"rho={float(args.rho):.3f}")
    print(
        f"[BASE] repair={baseline_repair_mode} "
        f"g0={baseline_ms0:.3f} "
        f"bundle={baseline_eval['bundle_obj']:.3f} "
        f"ms_by_gamma={baseline_eval['ms_by_gamma']}"
    )

    _print_top_stages(score_data, top_k=max(5, int(args.top_k_stages)))

    search_result = solve_multistage_refine(
        score_data=score_data,
        seed_solution=seed_solution,
        seed_stage_plans=seed_stage_plans,
        sweep_iters=int(sweep_iters),
        max_sweeps=int(args.max_sweeps),
        top_k_stages=int(args.top_k_stages),
        init_window_r=int(args.window_r),
        stage_index=int(args.stage_index),
        base_seed=int(args.seed) if int(args.seed) != 0 else 11,
        gammas=gammas,
        rho=float(args.rho),
        evaluator_cache=evaluator_cache,
        evaluator_g0=evaluator_g0,
        task_shelf_mapping=task_shelf_mapping,
        ws_fixed_seq=ws_fixed_seq,
        shelf_ids=shelf_ids,
        D=D,
        erh_cfg=erh_cfg,
        joint_k_storage=int(args.joint_k_storage),
        joint_k_next=int(args.joint_k_next),
        cell_coords=cell_coords,
        verbose=bool(args.verbose),
    )

    print("")
    print(
        f"[BEST] bundle={search_result['best_eval']['bundle_obj']:.3f} "
        f"max_ms={search_result['best_eval']['max_ms']:.3f} "
        f"avg_ms={search_result['best_eval']['avg_ms']:.3f} "
        f"ms_by_gamma={search_result['best_eval']['ms_by_gamma']}"
    )
    print(
        f"[SEARCH] accepts={int(search_result['total_accepts'])} "
        f"wall_time_sec={float(search_result['wall_time_sec']):.3f}"
    )

    out_dir = bundle_dir / (
        f"robust_refine_v3_top{int(args.top_k_stages)}_r{int(args.window_r)}_seed{int(args.seed)}"
    )
    out_info = {
        "prefix": str(args.prefix),
        "bundle_dir": str(bundle_dir),
        "score_json": str(score_json),
        "mode": "adaptive_multi_window_v3_joint_exact",
        "forced_stage_index": int(args.stage_index),
        "top_k_stages": int(args.top_k_stages),
        "window_r_init": int(args.window_r),
        "window_r_final": int(search_result["final_window_r"]),
        "sweep_iters": int(sweep_iters),
        "max_sweeps": int(args.max_sweeps),
        "joint_k_storage": int(args.joint_k_storage),
        "joint_k_next": int(args.joint_k_next),
        "accept_count": int(search_result["total_accepts"]),
        "rho": float(args.rho),
        "gammas": [int(g) for g in gammas],
        "baseline_eval": baseline_eval,
        "best_eval": search_result["best_eval"],
        "final_eval": search_result["current_eval"],
        "wall_time_sec": float(search_result["wall_time_sec"]),
        "sweep_history": search_result["sweep_history"],
        "final_stage_scores": search_result["final_score_data"],
    }
    _save_refine_outputs(
        out_dir=out_dir,
        best_solution=search_result["best_solution"],
        best_stage_plans=search_result["best_stage_plans"],
        info=out_info,
    )

    print(f"[REFINE] saved to: {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
