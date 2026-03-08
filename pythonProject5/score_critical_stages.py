from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Tuple

_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

from evaluator import RobustEvaluator
from paper_erh_sa_solver import evaluate_two_stage_event_gate, evaluate_rough_legacy
from scenario import build_scenario_from_prefix
from utils import distance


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


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="Score robust critical stages from exported paper seed bundle."
    )
    ap.add_argument("--prefix", default="demo01", help="Scenario prefix.")
    ap.add_argument(
        "--bundle-dir",
        default="",
        help="Optional explicit seed bundle directory. Default: solution_exports/<prefix>_seed_bundle",
    )
    ap.add_argument("--scen-dir", default="scenario", help="Scenario root directory.")
    ap.add_argument(
        "--gammas",
        nargs="*",
        type=int,
        default=[0, 1, 3, 5],
        help="Gamma list for robust stage scoring.",
    )
    ap.add_argument("--top-k", type=int, default=5, help="How many top stages to print.")
    ap.add_argument("--out-json", default="", help="Optional explicit output JSON path.")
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


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _load_seed_solution(bundle_dir: Path) -> Dict[str, Dict[int, Any]]:
    raw = _load_json(bundle_dir / "seed_solution.json")
    return {
        "routes": {int(r): [int(x) for x in seq] for r, seq in raw.get("routes", {}).items()},
        "shelf_seq": {int(c): [int(x) for x in seq] for c, seq in raw.get("shelf_seq", {}).items()},
        "place": {int(j): int(s) for j, s in raw.get("place", {}).items()},
    }


def _normalize_stage_plan(stage: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "stage_index": int(stage.get("stage_index", 0)),
        "F": [int(x) for x in stage.get("F", [])],
        "W": [int(x) for x in stage.get("W", [])],
        "open_cells_before": [int(x) for x in stage.get("open_cells_before", [])],
        "place_map": {
            int(k): int(v) for k, v in (stage.get("place_map", {}) or {}).items()
        },
        "next_map": {
            int(k): (int(v) if v is not None else None)
            for k, v in (stage.get("next_map", {}) or {}).items()
        },
    }


def _load_stage_plans(bundle_dir: Path) -> List[Dict[str, Any]]:
    raw = _load_json(bundle_dir / "seed_stage_plans.json")
    return [_normalize_stage_plan(st) for st in raw]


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


def _window(stage_idx: int, stage_count: int, radius: int = 1) -> List[int]:
    lo = max(1, int(stage_idx) - int(radius))
    hi = min(int(stage_count), int(stage_idx) + int(radius))
    return list(range(lo, hi + 1))


def _evaluate_one_gamma(
    *,
    sc: Any,
    gamma: int,
    seed_solution: Dict[str, Dict[int, Any]],
) -> Tuple[float, Dict[str, Any], str]:
    evaluator = build_evaluator(sc=sc, gamma=int(gamma))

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


def main() -> int:
    args = parse_args()

    bundle_dir = _resolve_bundle_dir(prefix=str(args.prefix), bundle_dir=str(args.bundle_dir))
    scen_dir = _resolve_existing_dir(str(args.scen_dir))

    seed_solution = _load_seed_solution(bundle_dir)
    stage_plans = _load_stage_plans(bundle_dir)
    stage_count = len(stage_plans)

    if stage_count == 0:
        raise RuntimeError("seed_stage_plans.json is empty, cannot score stages.")

    gammas = sorted(set(int(g) for g in (args.gammas or [0, 1, 3, 5])))
    if 0 not in gammas:
        gammas = [0] + gammas

    sc = build_scenario_from_prefix(
        prefix=str(args.prefix),
        distance=distance,
        D_setup=2.0,
        gamma_budget=0,
        K_near=12,
        scen_dir=str(scen_dir),
    )

    task_shelf_mapping = {int(k): int(v) for k, v in sc.task_shelf.items()}
    D = {int(k): float(v) for k, v in sc.D.items()}

    ms_by_gamma: Dict[int, float] = {}
    source_by_gamma: Dict[int, str] = {}
    stage_end_by_gamma: Dict[int, Dict[int, float]] = {}
    stage_cover_by_gamma: Dict[int, Dict[int, int]] = {}

    print("=== STAGE_CRITICALITY_ANALYSIS ===")
    print(f"prefix={args.prefix}")
    print(f"bundle_dir={bundle_dir}")
    print(f"stage_count={stage_count}")
    print(f"gammas={gammas}")

    for g in gammas:
        ms, diag, source = _evaluate_one_gamma(
            sc=sc,
            gamma=int(g),
            seed_solution=seed_solution,
        )
        finish_times = _extract_finish_times(diag, D)
        stage_end, covered = _compute_stage_end(stage_plans, finish_times)

        ms_by_gamma[int(g)] = float(ms)
        source_by_gamma[int(g)] = str(source)
        stage_end_by_gamma[int(g)] = stage_end
        stage_cover_by_gamma[int(g)] = covered

        ms_txt = f"{ms:.3f}" if math.isfinite(ms) else "inf"
        print(f"[GAMMA] gamma={g} makespan={ms_txt} source={source}")

    g_target = max(gammas)
    pos_gammas = [g for g in gammas if g > 0]
    weight_sum = float(sum(pos_gammas)) if pos_gammas else 1.0
    gamma_weights = {int(g): float(g) / weight_sum for g in pos_gammas}

    # global cell reuse from stage place decisions
    cell_freq = Counter()
    for st in stage_plans:
        for s in st["place_map"].values():
            cell_freq[int(s)] += 1

    # precompute future W-tasks after each stage
    future_W_after: Dict[int, List[int]] = {}
    all_stage_ids = [int(st["stage_index"]) for st in stage_plans]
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
            "suggested_window_r1": _window(idx, stage_count, radius=1),
            "suggested_window_r2": _window(idx, stage_count, radius=2),
            "F": [int(x) for x in st["F"]],
            "W": [int(x) for x in st["W"]],
            "features_raw": {
                "tail_ratio_target_gamma": float(tail_ratio_raw.get(idx, 0.0)),
                "gamma_delay_bundle": float(gamma_delay_raw.get(idx, 0.0)),
                "future_rack_pressure": float(future_rack_raw.get(idx, 0.0)),
                "cell_pressure": float(cell_pressure_raw.get(idx, 0.0)),
                "stage_size": float(stage_size_raw.get(idx, 0.0)),
            },
            "features_norm": {
                "tail_ratio_target_gamma": float(tail_ratio_n.get(idx, 0.0)),
                "gamma_delay_bundle": float(gamma_delay_n.get(idx, 0.0)),
                "future_rack_pressure": float(future_rack_n.get(idx, 0.0)),
                "cell_pressure": float(cell_pressure_n.get(idx, 0.0)),
                "stage_size": float(stage_size_n.get(idx, 0.0)),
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

    top_k = max(1, int(args.top_k))
    print("")
    print(f"=== TOP {top_k} CRITICAL STAGES ===")
    for row in results[:top_k]:
        print(
            f"stage={row['stage_index']:2d}  "
            f"score={row['score']:.4f}  "
            f"window_r1={row['suggested_window_r1']}  "
            f"tail={row['features_raw']['tail_ratio_target_gamma']:.4f}  "
            f"delay={row['features_raw']['gamma_delay_bundle']:.4f}  "
            f"future_rack={row['features_raw']['future_rack_pressure']:.1f}"
        )

    out_json = (
        Path(args.out_json).resolve()
        if str(args.out_json).strip()
        else bundle_dir / f"stage_scores_g{'_'.join(str(g) for g in gammas)}.json"
    )
    out_json.parent.mkdir(parents=True, exist_ok=True)

    out = {
        "prefix": str(args.prefix),
        "bundle_dir": str(bundle_dir),
        "scenario_dir": str(scen_dir),
        "gammas": [int(g) for g in gammas],
        "ms_by_gamma": {str(g): float(ms_by_gamma[int(g)]) for g in gammas},
        "eval_source_by_gamma": {str(g): str(source_by_gamma[int(g)]) for g in gammas},
        "stage_count": int(stage_count),
        "top_k": results[:top_k],
        "all_stages": results,
    }

    out_json.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("")
    print(f"[STAGE-SCORE] saved to: {out_json}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())