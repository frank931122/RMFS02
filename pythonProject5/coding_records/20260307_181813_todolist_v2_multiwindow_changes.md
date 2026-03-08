# Coding Record - 2026-03-07 18:18:13

## 任务来源
- 参考 `todolist.md`：升级为 V2（Adaptive Multi-Window Robust Refinement）。
- 仅在 `pythonProject5/` 内进行修改。

## 本次执行的关键修改指令
1. `Copy-Item .\robust_stage_refine_solver.py .\robust_stage_refine_solver_v2.py -Force`
2. `apply_patch` 更新 `pythonProject5/robust_stage_refine_solver_v2.py`：
   - 扩展参数：`--top-k-stages`、`--window-r`、`--sweep-iters`、`--max-sweeps`。
   - 新增函数：`build_candidate_windows(...)`、`mutate_stage_plan_local(...)`、`mutate_window_stage_plans(...)`、`run_one_window_refine(...)`、`solve_multistage_refine(...)`。
   - 新增多动作邻域：`swap_storage`、`relocate_storage`、`swap_next`、`joint_storage_next`、`two_stage_storage_move`。
   - 新增 incumbent 内存重评分逻辑（与 `score_critical_stages.py` 对齐），用于“改进后重算 stage score + 重建窗口池”。
   - 主流程改为：`窗口轮巡 -> 有改进即 promote -> 重新 score -> 无改进扩窗到 r=2`。

## 本次执行的验证指令
1. 语法检查：
   - `python -m py_compile pythonProject5/robust_stage_refine_solver_v2.py`
2. V2 小规模试跑：
   - `python .\robust_stage_refine_solver_v2.py --prefix demo01 --gammas 0 1 3 5 --sweep-iters 2 --max-sweeps 1 --top-k-stages 2 --seed 10`
   - 关键输出：`[REFINE] saved to: ...\robust_refine_v2_top2_r1_seed10`
3. 仓库规则快速基准：
   - `powershell -ExecutionPolicy Bypass -File .\pythonProject5\bench.ps1 -Gammas "0" -Iters 200 -Seeds "0" -Tol 0.001`

## 快速基准结果（必跑）
- SCORE: `455.0541289149987`
- baseline_score: `494.749`
- PASS/FAIL: `PASS`
- wall time (summary.total_wall_time_sec): `1.083551699994132` 秒
- 结果来源: `pythonProject5/bench_quick_demo01_summary.json`

## 变更文件
- `pythonProject5/robust_stage_refine_solver_v2.py`
- `pythonProject5/coding_records/20260307_181813_todolist_v2_multiwindow_changes.md`

## 追加复核
- 复跑快速基准一次（同命令）以确认稳定性：
  - SCORE: `455.054`
  - PASS/FAIL: `PASS`

## 追加修改与验证（同轮）
- 修复命令：`apply_patch`（`run_one_window_refine` 内将 `cand_stage_plans` 统一转换为 dict 形态，避免 `StagePlan` 下标访问错误）。
- 复核命令：`python -m py_compile pythonProject5/robust_stage_refine_solver_v2.py`
- 正式参数运行：
  - `python .\robust_stage_refine_solver_v2.py --prefix demo01 --gammas 0 1 3 5 --top-k-stages 4 --window-r 1 --sweep-iters 40 --max-sweeps 3 --seed 10`
  - 关键结果：`[BEST] ... ms_by_gamma={0: 298.0, 1: 360.0, 3: 405.0, 5: 415.0}`，`bundle=408.175`，`accepts=1`
  - 输出目录：`solution_exports\demo01_seed_bundle\robust_refine_v2_top4_r1_seed10`
- 代码改动后的最终快速基准（必跑）：
  - `powershell -ExecutionPolicy Bypass -File .\pythonProject5\bench.ps1 -Gammas "0" -Iters 200 -Seeds "0" -Tol 0.001`
  - SCORE: `455.0498931250011`
  - baseline_score: `494.749`
  - PASS/FAIL: `PASS`
  - wall time: `0.9986821000347845` 秒
