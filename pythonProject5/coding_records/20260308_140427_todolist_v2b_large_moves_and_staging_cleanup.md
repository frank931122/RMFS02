# todolist 执行记录（V2b 大动作 + 暂存区清理）

时间：2026-03-08 14:04:27 (Asia/Shanghai)

## 本轮执行目标
- 按 `todolist.md` 先推进 500 任务线：promote V2 最优 seed，开发 `robust_stage_refine_solver_v2b.py`。
- 新增两类大动作：`two_stage_joint_exact`、`window_ruin_recreate`。
- 增加双层评估：`search_gammas` 稀疏筛选，再 full gammas 确认。
- 记录命令与结果；清理误加的 staged 文件。

## 已执行关键命令
1. Promote 与重评分
- `Copy-Item '.\solution_exports\demo01 -500_seed_bundle' '.\solution_exports\demo01 -500_seed_bundle_before_v2large' -Recurse -Force`
- `Copy-Item '.\solution_exports\demo01 -500_seed_bundle\robust_refine_v2_top4_r1_seed11\refined_solution.json' '.\solution_exports\demo01 -500_seed_bundle\seed_solution.json' -Force`
- `Copy-Item '.\solution_exports\demo01 -500_seed_bundle\robust_refine_v2_top4_r1_seed11\refined_stage_plans.json' '.\solution_exports\demo01 -500_seed_bundle\seed_stage_plans.json' -Force`
- `python .\score_critical_stages.py --prefix "demo01 -500" --scen-dir scenario --bundle-dir ".\solution_exports\demo01 -500_seed_bundle" --gammas 0 3 6 9 12 15 18 --top-k 5`

2. 代码基线复制
- `Copy-Item .\robust_stage_refine_solver_v2.py .\robust_stage_refine_solver_v2b.py -Force`

3. 语法检查
- `python -m py_compile .\pythonProject5\robust_stage_refine_solver_v2b.py`

4. V2b 实验
- `python .\robust_stage_refine_solver_v2b.py --prefix "demo01 -500" --bundle-dir ".\solution_exports\demo01 -500_seed_bundle" --score-json ".\solution_exports\demo01 -500_seed_bundle\stage_scores_g0_3_6_9_12_15_18.json" --scen-dir scenario --gammas 0 3 6 9 12 15 18 --top-k-stages 4 --window-r 1 --sweep-iters 30 --max-sweeps 3 --seed 51 --rho 0.85 --exact-max-combos 16 --exact-max-seconds 2.5`
- `python .\robust_stage_refine_solver_v2b.py --prefix "demo01 -500" --bundle-dir ".\solution_exports\demo01 -500_seed_bundle" --score-json ".\solution_exports\demo01 -500_seed_bundle\stage_scores_g0_3_6_9_12_15_18.json" --scen-dir scenario --gammas 0 3 6 9 12 15 18 --top-k-stages 4 --window-r 1 --sweep-iters 30 --max-sweeps 3 --seed 52 --rho 0.85 --exact-max-combos 16 --exact-max-seconds 2.5`
- `seed=53` 运行被用户中断（未完成）。

5. Git 清理
- `git status --short`
- `git diff --cached --name-only`
- `git restore --staged .`

## 结果摘要
- Promote 后基线（500任务）：`ms_by_gamma={0:4458,3:6068,6:6358,9:6421,12:6404,15:6412,18:6412}`。
- `seed=51`：无改进。
- `seed=52`：有改进，`[BEST] ms_by_gamma={0:4458,3:6055,6:6345,9:6408,12:6391,15:6399,18:6399}`。
- `seed=53`：中断，待补跑。

## 代码改动点（v2b）
- 新增参数：`--search-gammas`、`--exact-max-combos`、`--exact-max-seconds`。
- 新增动作：`window_ruin_recreate`。
- 新增动作：`two_stage_joint_exact`（跨相邻两阶段联动精确动作，含组合/时长预算）。
- 新增流程：搜索层稀疏 gamma 预筛，通过后再做 full gamma 评估。
- 输出信息与 `out_info` 补充 `search_gammas`、exact 预算参数。
