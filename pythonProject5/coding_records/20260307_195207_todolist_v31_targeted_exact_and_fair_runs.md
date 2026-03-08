# Coding Record - 2026-03-07 19:52:07

## 任务来源
- 参考 `todolist.md`：先做 3 组公平 V3 验证；若无改进则进入 V3.1 代码升级。
- 代码改动限定在 `pythonProject5/robust_stage_refine_solver_v3.py`。

## 第一阶段：公平 V3 验证（按 todolist）
执行命令：
1. `python .\robust_stage_refine_solver_v3.py --prefix demo01 --gammas 0 1 3 5 --stage-index 13 --window-r 1 --top-k-stages 1 --sweep-iters 20 --max-sweeps 1 --seed 31 --rho 0.85 --joint-k-storage 2 --joint-k-next 2`
2. `python .\robust_stage_refine_solver_v3.py --prefix demo01 --gammas 0 1 3 5 --stage-index 12 --window-r 1 --top-k-stages 1 --sweep-iters 20 --max-sweeps 1 --seed 32 --rho 0.85 --joint-k-storage 2 --joint-k-next 2`
3. `python .\robust_stage_refine_solver_v3.py --prefix demo01 --gammas 0 1 3 5 --top-k-stages 2 --window-r 1 --sweep-iters 20 --max-sweeps 2 --seed 33 --rho 0.85 --joint-k-storage 2 --joint-k-next 2`

结果摘要：
- 三组运行均为：
  - `[BASE] ... bundle=408.175 ... ms_by_gamma={0: 298.0, 1: 360.0, 3: 405.0, 5: 415.0}`
  - `[BEST] ... bundle=408.175 ... ms_by_gamma={0: 298.0, 1: 360.0, 3: 405.0, 5: 415.0}`
  - `accepts=0`
- 结论：满足 todolist 条件，进入 V3.1 升级。

## 第二阶段：V3.1 代码升级
关键修改指令：
1. `apply_patch`（在 `robust_stage_refine_solver_v3.py` 新增定向选点与联动邻域）
2. `python -m py_compile pythonProject5/robust_stage_refine_solver_v3.py`

主要改动点：
- 新增参数（保留并使用）：`--joint-k-storage`、`--joint-k-next`
- 新增定向选点函数：
  - `rank_storage_tasks_for_exact(...)`
  - `rank_next_tasks_for_exact(...)`
- 新增联动邻域：
  - `best_joint_storage_next_assignment(...)`
  - move 名称：`joint_storage_next_exact`
- `run_one_window_refine(...)` move 集合升级：
  - 强化 exact move（`joint_storage_exact`/`joint_next_exact`/`joint_storage_next_exact`）
  - 保留 `swap_storage`/`relocate_storage`/`swap_next` 作为回退邻域

## 第三阶段：V3.1 首轮验证（按 todolist示例）
执行命令：
1. `python .\robust_stage_refine_solver_v3.py --prefix demo01 --gammas 0 1 3 5 --stage-index 13 --window-r 1 --top-k-stages 1 --sweep-iters 20 --max-sweeps 2 --seed 41 --rho 0.85 --joint-k-storage 2 --joint-k-next 2`
2. `python .\robust_stage_refine_solver_v3.py --prefix demo01 --gammas 0 1 3 5 --stage-index 12 --window-r 1 --top-k-stages 1 --sweep-iters 20 --max-sweeps 2 --seed 42 --rho 0.85 --joint-k-storage 2 --joint-k-next 2`

结果摘要：
- seed41：`[BEST] bundle=408.175 ... g5=415.0`，`accepts=0`
- seed42：`[BEST] bundle=408.175 ... g5=415.0`，`accepts=0`
- 结论：本轮 V3.1 首测仍未突破当前 incumbent。

## 代码改动后快速基准（必跑）
- 命令：`powershell -ExecutionPolicy Bypass -File .\pythonProject5\bench.ps1 -Gammas "0" -Iters 200 -Seeds "0" -Tol 0.001`
- SCORE: `455.05568600999834`
- baseline_score: `494.749`
- PASS/FAIL: `PASS`
- wall time (summary.total_wall_time_sec): `1.1146798999980092` 秒

## 本轮变更文件
- `pythonProject5/robust_stage_refine_solver_v3.py`
- `pythonProject5/coding_records/20260307_195207_todolist_v31_targeted_exact_and_fair_runs.md`
