# Coding Records Summary - 2026-03-07 19:40:35

## 汇总范围
- 本文件汇总 `pythonProject5/coding_records/` 中截至当前的 6 份记录：
  - `20260307_131852_todolist_seed_bundle_changes.md`
  - `20260307_173542_todolist_refine_3rounds.md`
  - `20260307_181813_todolist_v2_multiwindow_changes.md`
  - `20260307_184223_todolist_v2_promote_rescore_seed11.md`
  - `20260307_185306_todolist_promote_seed10_rescore_seed12.md`
  - `20260307_192458_todolist_v3_joint_exact_changes.md`

## 时间线汇总
| 时间戳 | 主题 | 关键变更/动作 | 关键结果 |
|---|---|---|---|
| 20260307_131852 | seed bundle 导出能力接入 | 修改 `paper_erh_sa_solver.py`、`run_paper_erh.py`，补 `stage_plans` 暴露、seed 导出、out-json 安全序列化 | `run_paper_erh.py` 可导出 `seed_solution/seed_stage_plans/seed_info`；quick bench `SCORE=455.0286` `PASS` |
| 20260307_173542 | 连续 3 轮 V1 refine 流程 | 执行 promote -> rescore -> refine x3 | Round1 把 `g5: 428 -> 416`，`bundle: 420.238 -> 409.062`；Round2/3 无新增提升 |
| 20260307_181813 | 升级到 V2 多窗口自适应 | 新建 `robust_stage_refine_solver_v2.py`，加入 top-k 窗口轮巡 + 无改进扩窗 | 正式运行得到 `ms_by_gamma={298,360,405,415}`、`bundle=408.175`；quick bench `PASS` |
| 20260307_184223 | promote seed10 并跑 V2 seed11 | 将 `robust_refine_v2_top4_r1_seed10` 提升为 seed，再 rescore，再跑 V2 seed11 | 四个 gamma 均 `source=event`；seed11 无新增改进，保持 `bundle=408.175` |
| 20260307_185306 | promote 确认 + V2 seed12 | 继续闭环流程（promote/rescore/rerun） | `[BASE]` 确认已切到 `bundle=408.175, g5=415`；seed12 无新增改进；四个 gamma 均 `event` |
| 20260307_192458 | 升级到 V3（joint exact） | 新建 `robust_stage_refine_solver_v3.py`，新增 `joint_storage_exact` + `joint_next_exact` 与参数接入 | 首轮 V3（stage13,r2,rho0.90）无新增改进；四个 gamma 仍 `source=event`；quick bench `PASS` |

## 指标演进（关键里程碑）
- V1 起点（Round1 BASE）
  - `ms_by_gamma={0:303, 1:363, 3:411, 5:428}`
  - `bundle=420.238`
- V1 最佳（Round1 BEST）
  - `ms_by_gamma={0:298, 1:360, 3:405, 5:416}`
  - `bundle=409.062`
- V2 最佳（当前主 incumbent）
  - `ms_by_gamma={0:298, 1:360, 3:405, 5:415}`
  - `bundle=408.175`
- V3 首轮（rho=0.90）
  - `ms_by_gamma={0:298, 1:360, 3:405, 5:415}`
  - `bundle=410.450`（因 rho 变化导致 bundle 口径变化，不代表解本身退化）

## evaluator 状态汇总
- 在 `20260307_184223`、`20260307_185306`、`20260307_192458` 记录中，`score_critical_stages.py` 均显示：
  - `gamma=0/1/3/5` 全部 `source=event`
- 结论：当前 incumbent 在 event 口径下评估通过，非 rough fallback 结果。

## 快速基准汇总（代码改动轮次）
| 记录 | SCORE | PASS/FAIL |
|---|---:|---|
| 20260307_131852 | 455.0286281849985 | PASS |
| 20260307_181813（最终复核） | 455.0498931250011 | PASS |
| 20260307_192458 | 455.05334302500125 | PASS |

## 当前状态（截至本汇总）
- 当前最佳已知解（以 V2 口径）：
  - `ms_by_gamma={0:298, 1:360, 3:405, 5:415}`
  - `bundle=408.175`（`rho=0.85`）
- 结果产物位置：
  - `pythonProject5/solution_exports/demo01_seed_bundle/robust_refine_v2_top4_r1_seed10/`
- V3 文件已就位：
  - `pythonProject5/robust_stage_refine_solver_v3.py`

## 相关文件清单（主要）
- 代码文件：
  - `pythonProject5/paper_erh_sa_solver.py`
  - `pythonProject5/run_paper_erh.py`
  - `pythonProject5/robust_stage_refine_solver.py`
  - `pythonProject5/robust_stage_refine_solver_v2.py`
  - `pythonProject5/robust_stage_refine_solver_v3.py`
  - `pythonProject5/score_critical_stages.py`
- 关键产物：
  - `pythonProject5/solution_exports/demo01_seed_bundle/seed_solution.json`
  - `pythonProject5/solution_exports/demo01_seed_bundle/seed_stage_plans.json`
  - `pythonProject5/solution_exports/demo01_seed_bundle/stage_scores_g0_1_3_5.json`
- 记录文件目录：
  - `pythonProject5/coding_records/`
