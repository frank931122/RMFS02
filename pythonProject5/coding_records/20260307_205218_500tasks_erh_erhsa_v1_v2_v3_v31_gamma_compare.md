# 500任务条件下 ERH / ERH-SA / V1 / V2 / V3 / V3.1 对比记录（2026-03-07 20:52:18）

## 实验目标
- 在 `500` 任务场景下（`prefix = demo01 -500`）重新运行并对比以下方法的 `evaluator_makespan`：
  - `ERH`
  - `ERH-SA`
  - `V1`
  - `V2`
  - `V3`
  - `V3.1`
- 对比 gamma：`0,3,6,9,12,15,18`

## 本次执行命令（按实际执行顺序）
1. `python .\run_paper_erh.py --prefix "demo01 -500" --scen-dir scenario --gamma 0 --q 3 --seed 0 --sa-time 300 --no-sa --out-json .\solution_exports\demo01-500_runs\erh_gamma0_out.json`
2. `python .\score_critical_stages.py --prefix "demo01 -500" --scen-dir scenario --gammas 0 3 6 9 12 15 18 --top-k 5 --out-json .\solution_exports\demo01-500_runs\erh_ms_by_gamma.json`
3. `Copy-Item -Path '.\solution_exports\demo01 -500_seed_bundle' -Destination '.\solution_exports\demo01 -500_seed_bundle_erh' -Recurse -Force`
4. `python .\run_paper_erh.py --prefix "demo01 -500" --scen-dir scenario --gamma 0 --q 3 --seed 0 --sa-time 300 --out-json .\solution_exports\demo01-500_runs\erh_sa_gamma0_out.json`
5. `python .\score_critical_stages.py --prefix "demo01 -500" --scen-dir scenario --gammas 0 3 6 9 12 15 18 --top-k 5 --out-json .\solution_exports\demo01-500_runs\erh_sa_ms_by_gamma.json`
6. `Copy-Item -Path '.\solution_exports\demo01 -500_seed_bundle' -Destination '.\solution_exports\demo01 -500_seed_bundle_erh_sa' -Recurse -Force`
7. `python .\robust_stage_refine_solver.py --prefix "demo01 -500" --bundle-dir ".\solution_exports\demo01 -500_seed_bundle" --score-json .\solution_exports\demo01-500_runs\erh_sa_ms_by_gamma.json --scen-dir scenario --gammas 0 3 6 9 12 15 18 --iters 60 --seed 1 --rho 0.85 --q 3 --release-mode p`
8. `python .\robust_stage_refine_solver_v2.py --prefix "demo01 -500" --bundle-dir ".\solution_exports\demo01 -500_seed_bundle" --score-json .\solution_exports\demo01-500_runs\erh_sa_ms_by_gamma.json --scen-dir scenario --gammas 0 3 6 9 12 15 18 --top-k-stages 4 --window-r 1 --sweep-iters 40 --max-sweeps 3 --seed 11 --rho 0.85 --q 3 --release-mode p`
9. `python .\robust_stage_refine_solver_v3.py --prefix "demo01 -500" --bundle-dir ".\solution_exports\demo01 -500_seed_bundle" --score-json .\solution_exports\demo01-500_runs\erh_sa_ms_by_gamma.json --scen-dir scenario --gammas 0 3 6 9 12 15 18 --stage-index 13 --window-r 2 --top-k-stages 1 --sweep-iters 20 --max-sweeps 2 --seed 21 --rho 0.90 --joint-k-storage 2 --joint-k-next 2 --q 3 --release-mode p`
10. `python .\robust_stage_refine_solver_v3.py --prefix "demo01 -500" --bundle-dir ".\solution_exports\demo01 -500_seed_bundle" --score-json .\solution_exports\demo01-500_runs\erh_sa_ms_by_gamma.json --scen-dir scenario --gammas 0 3 6 9 12 15 18 --stage-index 13 --window-r 1 --top-k-stages 1 --sweep-iters 20 --max-sweeps 2 --seed 41 --rho 0.85 --joint-k-storage 2 --joint-k-next 2 --q 3 --release-mode p`
11. `python .\robust_stage_refine_solver_v3.py --prefix "demo01 -500" --bundle-dir ".\solution_exports\demo01 -500_seed_bundle" --score-json .\solution_exports\demo01-500_runs\erh_sa_ms_by_gamma.json --scen-dir scenario --gammas 0 3 6 9 12 15 18 --stage-index 12 --window-r 1 --top-k-stages 1 --sweep-iters 20 --max-sweeps 2 --seed 42 --rho 0.85 --joint-k-storage 2 --joint-k-next 2 --q 3 --release-mode p`

## evaluator_makespan 对比结果
| Method | g0 | g3 | g6 | g9 | g12 | g15 | g18 |
|---|---:|---:|---:|---:|---:|---:|---:|
| ERH | 4696 | 6343 | 6618 | 6658 | 6660 | 6670 | 6670 |
| ERH-SA | 4469 | 6080 | 6378 | 6453 | 6437 | 6445 | 6445 |
| V1 | 4469 | 6080 | 6378 | 6453 | 6437 | 6445 | 6445 |
| V2 | **4458** | **6068** | **6358** | **6421** | **6404** | **6412** | **6412** |
| V3（历史配置：seed21/r2/rho0.90） | 4469 | 6080 | 6378 | 6453 | 6437 | 6445 | 6445 |
| V3.1（seed41） | 4469 | 6080 | 6378 | 6453 | 6437 | 6445 | 6445 |
| V3.1（seed42） | 4469 | 6080 | 6378 | 6453 | 6437 | 6445 | 6445 |

> 备注：`V3.1` 两个种子结果一致；若按“V3.1最佳值”汇总，与上表相同。

## 运行耗时与搜索接受情况
| Method | wall_time_sec | accepts/iters |
|---|---:|---|
| ERH | 1.806 | `use_sa=False, iters=None` |
| ERH-SA | 35.962 | `use_sa=True, iters=440` |
| V1 | 179.241 | `0/60` |
| V2 | 717.729 | `8`（多窗口总accept） |
| V3（seed21） | 252.898 | `0` |
| V3.1（seed41） | 333.234 | `0` |
| V3.1（seed42） | 155.156 | `0` |

## 结论
- 在当前 `500` 任务与本次命令配置下，`V2` 在全部 gamma（`0,3,6,9,12,15,18`）上均优于其余方法。
- `V1`、`V3`、`V3.1` 本轮均未优于 `ERH-SA` 基线。

## 关键输出文件
- `solution_exports/demo01-500_runs/erh_ms_by_gamma.json`
- `solution_exports/demo01-500_runs/erh_sa_ms_by_gamma.json`
- `solution_exports/demo01 -500_seed_bundle/robust_refine_stage168_r1/refined_info.json`
- `solution_exports/demo01 -500_seed_bundle/robust_refine_v2_top4_r1_seed11/refined_info.json`
- `solution_exports/demo01 -500_seed_bundle/robust_refine_v3_top1_r2_seed21/refined_info.json`
- `solution_exports/demo01 -500_seed_bundle/robust_refine_v3_top1_r1_seed41/refined_info.json`
- `solution_exports/demo01 -500_seed_bundle/robust_refine_v3_top1_r1_seed42/refined_info.json`
