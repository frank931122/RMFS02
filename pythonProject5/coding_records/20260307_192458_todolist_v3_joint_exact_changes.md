# Coding Record - 2026-03-07 19:24:58

## 任务来源
- 参考 `todolist.md`：冻结当前 V2 最优、复制出 V3、新增两个联合精确邻域并做首轮 V3 验证。
- 代码改动仅在 `pythonProject5/robust_stage_refine_solver_v3.py`。

## 本次关键修改指令
1. `Copy-Item .\robust_stage_refine_solver_v2.py .\robust_stage_refine_solver_v3.py -Force`
2. `apply_patch` 更新 `robust_stage_refine_solver_v3.py`：
   - 新参数：`--joint-k-storage`、`--joint-k-next`
   - 新函数：`best_joint_storage_assignment(...)`、`best_joint_next_assignment(...)`
   - `run_one_window_refine(...)` move 集合改为：
     - `joint_storage_exact`（加权2次）
     - `joint_next_exact`（加权2次）
     - `swap_storage` / `relocate_storage` / `swap_next`
   - 接入 `solve_multistage_refine(...)` 传参链
   - 主流程标识与输出改为 V3（`ROBUST_STAGE_REFINE_V3` / `adaptive_multi_window_v3_joint_exact`）
3. `python -m py_compile pythonProject5/robust_stage_refine_solver_v3.py`

## 本次流程执行指令（按 todolist）
1. `Copy-Item .\solution_exports\demo01_seed_bundle .\solution_exports\demo01_seed_bundle_best_v2_g5_415 -Recurse -Force`
2. `python .\robust_stage_refine_solver_v3.py --prefix demo01 --gammas 0 1 3 5 --stage-index 13 --window-r 2 --top-k-stages 1 --sweep-iters 20 --max-sweeps 2 --seed 21 --rho 0.90 --joint-k-storage 2 --joint-k-next 2`
3. `python .\score_critical_stages.py --prefix demo01 --gammas 0 1 3 5 --top-k 5`

## 关键运行结果
### V3 首轮
- `[BASE] repair=event g0=298.000 bundle=410.450 ms_by_gamma={0: 298.0, 1: 360.0, 3: 405.0, 5: 415.0}`
- `[BEST] bundle=410.450 max_ms=415.000 avg_ms=369.500 ms_by_gamma={0: 298.0, 1: 360.0, 3: 405.0, 5: 415.0}`
- `[SEARCH] accepts=0 wall_time_sec=9.163`
- `[REFINE] saved to: C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle\robust_refine_v3_top1_r2_seed21`

### score_critical_stages 复核
- `[GAMMA] gamma=0 makespan=298.000 source=event`
- `[GAMMA] gamma=1 makespan=360.000 source=event`
- `[GAMMA] gamma=3 makespan=405.000 source=event`
- `[GAMMA] gamma=5 makespan=415.000 source=event`

## 代码改动后快速基准（必跑）
- 命令：`powershell -ExecutionPolicy Bypass -File .\pythonProject5\bench.ps1 -Gammas "0" -Iters 200 -Seeds "0" -Tol 0.001`
- SCORE: `455.05334302500125`
- baseline_score: `494.749`
- PASS/FAIL: `PASS`
- wall time (summary.total_wall_time_sec): `1.067761900019832` 秒

## 变更文件
- `pythonProject5/robust_stage_refine_solver_v3.py`
- `pythonProject5/coding_records/20260307_192458_todolist_v3_joint_exact_changes.md`
