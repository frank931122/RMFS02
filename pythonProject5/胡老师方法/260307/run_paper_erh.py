from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path
from typing import Any, Dict

from evaluator import RobustEvaluator
from paper_erh_sa_solver import solve_paper_method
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
        description="Run paper ERH/ERH-SA solver on a scenario and print key metrics."
    )
    ap.add_argument("--prefix", default="demo01", help="Scenario prefix under scenario/<prefix>.")
    ap.add_argument("--scen-dir", default="scenario", help="Scenario root directory.")
    ap.add_argument("--gamma", type=int, default=0, help="Robust evaluator gamma.")
    ap.add_argument("--q", type=int, default=3, help="ERH stage size Q.")
    ap.add_argument("--seed", type=int, default=0, help="Random seed for ERH-SA.")
    ap.add_argument("--sa-time", type=float, default=300.0, help="SA time limit in seconds.")
    ap.add_argument("--no-sa", action="store_true", help="Disable SA and run ERH only.")
    ap.add_argument("--release-mode", choices=["p", "q"], default="p", help="Cell release mode.")
    ap.add_argument("--verbose", action="store_true", help="Enable verbose output in solver/evaluator.")
    ap.add_argument("--out-json", default="", help="Optional output JSON path for run summary.")
    return ap.parse_args()


def format_float(v: Any) -> str:
    try:
        x = float(v)
        if math.isfinite(x):
            return f"{x:.3f}"
        return str(x)
    except Exception:
        return str(v)


def _json_safe(obj: Any):
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_json_safe(v) for v in obj]
    return str(obj)


def _stage_plan_to_dict(stage: Any) -> Dict[str, Any]:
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


def _save_seed_bundle(prefix: str, sol: Any, info: Dict[str, Any]) -> Path:
    out_dir = Path("solution_exports") / f"{prefix}_seed_bundle"
    out_dir.mkdir(parents=True, exist_ok=True)

    seed_solution = {
        "routes": {int(r): [int(x) for x in seq] for r, seq in sol.routes.items()},
        "shelf_seq": {int(c): [int(x) for x in seq] for c, seq in sol.shelf_seq.items()},
        "place": {int(j): int(s) for j, s in sol.place.items()},
    }

    stage_plans_raw = info.get("stage_plans", []) or []
    seed_stage_plans = [_stage_plan_to_dict(st) for st in stage_plans_raw]

    seed_info = {k: _json_safe(v) for k, v in info.items() if k != "stage_plans"}
    seed_info["stage_plans_count"] = len(seed_stage_plans)

    with open(out_dir / "seed_solution.json", "w", encoding="utf-8") as f:
        json.dump(seed_solution, f, ensure_ascii=False, indent=2)

    with open(out_dir / "seed_stage_plans.json", "w", encoding="utf-8") as f:
        json.dump(seed_stage_plans, f, ensure_ascii=False, indent=2)

    with open(out_dir / "seed_info.json", "w", encoding="utf-8") as f:
        json.dump(seed_info, f, ensure_ascii=False, indent=2)

    print(f"[SEED] exported to: {out_dir}")
    return out_dir


def main() -> int:
    args = parse_args()
    t0 = time.perf_counter()

    sc = build_scenario_from_prefix(
        prefix=str(args.prefix),
        distance=distance,
        D_setup=2.0,
        gamma_budget=0,
        K_near=12,
        scen_dir=str(args.scen_dir),
    )
    evaluator = build_evaluator(sc=sc, gamma=int(args.gamma))

    task_shelf_mapping = {int(k): int(v) for k, v in sc.task_shelf.items()}
    ws_fixed_seq = {int(k): [int(x) for x in seq] for k, seq in sc.ws_fixed_seq.items()}
    shelf_ids = sorted(int(s) for s in sc.shelf_init.keys())

    sol, info = solve_paper_method(
        evaluator=evaluator,
        task_shelf_mapping=task_shelf_mapping,
        ws_fixed_seq=ws_fixed_seq,
        shelf_ids=shelf_ids,
        Q=int(args.q),
        use_sa=(not bool(args.no_sa)),
        sa_time_limit=float(args.sa_time),
        seed=int(args.seed),
        verbose=bool(args.verbose),
        release_mode=str(args.release_mode),
    )

    wall = float(time.perf_counter() - t0)
    routes_len: Dict[int, int] = {int(r): len(seq) for r, seq in sorted(sol.routes.items())}
    _save_seed_bundle(str(args.prefix), sol, info)

    print("=== PAPER_ERH_RUN ===")
    print(f"prefix={args.prefix}")
    print(f"tasks={len(sc.J)}")
    print(f"gamma={int(args.gamma)}")
    print(f"use_sa={not bool(args.no_sa)}")
    print(f"q={int(args.q)}")
    print(f"seed={int(args.seed)}")
    print(f"sa_time={format_float(args.sa_time)}")
    print(f"release_mode={args.release_mode}")
    print(f"sim_makespan={format_float(info.get('sim_makespan'))}")
    print(f"evaluator_makespan={format_float(info.get('evaluator_makespan'))}")
    print(f"evaluator_feasible={info.get('evaluator_feasible')}")
    print(f"robust_fitness={format_float(info.get('robust_fitness'))}")
    print(f"iters={info.get('iters')}")
    print(f"T_end={format_float(info.get('T_end'))}")
    print(f"shelf_seq_rebuild_attempted={info.get('shelf_seq_rebuild_attempted')}")
    print(f"shelf_seq_rebuilt_from_routes={info.get('shelf_seq_rebuilt_from_routes')}")
    print(f"shelf_seq_rebuilt_from_pick_start={info.get('shelf_seq_rebuilt_from_pick_start')}")
    print(f"routes_len={routes_len}")
    print(f"shelf_seq_chains={len(sol.shelf_seq)}")
    print(f"place_size={len(sol.place)}")
    print(f"wall_time_sec={wall:.3f}")

    if not bool(info.get("evaluator_feasible")):
        if "debug_primary_cause" in info:
            print(f"debug_primary_cause={info.get('debug_primary_cause')}")
        if "debug_chain_violation_detail" in info:
            print("debug_chain_violation_detail=" + json.dumps(info.get("debug_chain_violation_detail"), ensure_ascii=False))
        if "debug_ws_order_violation_detail" in info:
            print("debug_ws_order_violation_detail=" + json.dumps(info.get("debug_ws_order_violation_detail"), ensure_ascii=False))
        if "debug_cell_conflict_detail" in info:
            print("debug_cell_conflict_detail=" + json.dumps(info.get("debug_cell_conflict_detail"), ensure_ascii=False))
        if "debug_pending_drop_count" in info:
            print(f"debug_pending_drop_count={info.get('debug_pending_drop_count')}")
        if "debug_pending_by_cell_top" in info:
            print("debug_pending_by_cell_top=" + json.dumps(info.get("debug_pending_by_cell_top"), ensure_ascii=False))
        if "debug_unscheduled_count" in info:
            print(f"debug_unscheduled_count={info.get('debug_unscheduled_count')}")
        if "rough_legacy_makespan" in info:
            print(f"rough_legacy_makespan={format_float(info.get('rough_legacy_makespan'))}")

    if args.out_json:
        safe_info = {k: _json_safe(v) for k, v in info.items() if k != "stage_plans"}
        safe_info["stage_plans_count"] = len(info.get("stage_plans", []) or [])

        out = {
            "prefix": str(args.prefix),
            "tasks": int(len(sc.J)),
            "gamma": int(args.gamma),
            "use_sa": bool(not args.no_sa),
            "q": int(args.q),
            "seed": int(args.seed),
            "sa_time_sec": float(args.sa_time),
            "release_mode": str(args.release_mode),
            "sim_makespan": info.get("sim_makespan"),
            "evaluator_makespan": info.get("evaluator_makespan"),
            "evaluator_feasible": info.get("evaluator_feasible"),
            "robust_fitness": info.get("robust_fitness"),
            "iters": info.get("iters"),
            "T_end": info.get("T_end"),
            "routes_len": routes_len,
            "shelf_seq_chains": int(len(sol.shelf_seq)),
            "place_size": int(len(sol.place)),
            "wall_time_sec": float(wall),
            "info": safe_info,
        }
        out_path = Path(args.out_json)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"out_json={out_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
