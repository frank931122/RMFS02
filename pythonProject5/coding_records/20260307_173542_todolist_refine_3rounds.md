# Todolist 执行记录 - 2026-03-07 17:35:42

- 工作目录: `C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5`
- 目标: 按 todolist 执行 3 轮连续 refinement (Score -> Refine -> Promote incumbent)

## Command
$ Copy-Item '.\\solution_exports\\demo01_seed_bundle' 'C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle_backup_round0' -Recurse -Force

### Output
```text
(no output)
```

## Command
$ Copy-Item '.\\solution_exports\\demo01_seed_bundle\\robust_refine_stage13_r1\\refined_solution.json' '.\\solution_exports\\demo01_seed_bundle\\seed_solution.json' -Force

### Output
```text
(no output)
```

## Command
$ Copy-Item '.\\solution_exports\\demo01_seed_bundle\\robust_refine_stage13_r1\\refined_stage_plans.json' '.\\solution_exports\\demo01_seed_bundle\\seed_stage_plans.json' -Force

### Output
```text
(no output)
```

## Round 1

## Command
$ python .\\score_critical_stages.py --prefix demo01 --gammas 0 1 3 5 --top-k 5

### Output
```text
=== STAGE_CRITICALITY_ANALYSIS ===
prefix=demo01
bundle_dir=C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle
stage_count=15
gammas=[0, 1, 3, 5]
[GAMMA] gamma=0 makespan=303.000 source=event
[GAMMA] gamma=1 makespan=363.000 source=event
[GAMMA] gamma=3 makespan=411.000 source=event
[GAMMA] gamma=5 makespan=428.000 source=event

=== TOP 5 CRITICAL STAGES ===
stage=12  score=0.8316  window_r1=[11, 12, 13]  tail=0.9696  delay=110.0000  future_rack=3.0
stage=13  score=0.8284  window_r1=[12, 13, 14]  tail=1.0000  delay=112.1111  future_rack=1.0
stage=11  score=0.7962  window_r1=[10, 11, 12]  tail=0.8995  delay=103.8889  future_rack=5.0
stage=14  score=0.7764  window_r1=[13, 14, 15]  tail=0.9673  delay=110.6667  future_rack=0.0
stage= 9  score=0.7331  window_r1=[8, 9, 10]  tail=0.7500  delay=87.1111  future_rack=10.0

[STAGE-SCORE] saved to: C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle\stage_scores_g0_1_3_5.json

```

## Command
$ python .\\robust_stage_refine_solver.py --prefix demo01 --gammas 0 1 3 5 --iters 60 --seed 1

### Output
```text
=== ROBUST_STAGE_REFINE_V1 ===
prefix=demo01
bundle_dir=C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle
score_json=C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle\stage_scores_g0_1_3_5.json
target_stage=12
window=[11, 12, 13]
iters=60
gammas=[0, 1, 3, 5]
rho=0.850
[BASE] repair=event g0=303.000 bundle=420.238 ms_by_gamma={0: 303.0, 1: 363.0, 3: 411.0, 5: 428.0}
[BEST] it=002 move=relocate_storage@stage11 bundle=418.537 g5=426.000 repair=pick_start_rebuild
[BEST] it=004 move=swap_storage@stage12 bundle=412.062 g5=419.000 repair=pick_start_rebuild
[BEST] it=014 move=swap_storage@stage11 bundle=409.062 g5=416.000 repair=pick_start_rebuild

[BEST] iter=14 bundle=409.062 max_ms=416.000 avg_ms=369.750 ms_by_gamma={0: 298.0, 1: 360.0, 3: 405.0, 5: 416.0}
[SEARCH] accepts=3/60 wall_time_sec=11.393
[REFINE] saved to: C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle\robust_refine_stage12_r1

```

## Round 2

## Command
$ Copy-Item 'C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle\robust_refine_stage12_r1\refined_solution.json' '.\\solution_exports\\demo01_seed_bundle\\seed_solution.json' -Force

### Output
```text
(no output)
```

## Command
$ Copy-Item 'C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle\robust_refine_stage12_r1\refined_stage_plans.json' '.\\solution_exports\\demo01_seed_bundle\\seed_stage_plans.json' -Force

### Output
```text
(no output)
```

## Command
$ python .\\score_critical_stages.py --prefix demo01 --gammas 0 1 3 5 --top-k 5

### Output
```text
=== STAGE_CRITICALITY_ANALYSIS ===
prefix=demo01
bundle_dir=C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle
stage_count=15
gammas=[0, 1, 3, 5]
[GAMMA] gamma=0 makespan=298.000 source=event
[GAMMA] gamma=1 makespan=360.000 source=event
[GAMMA] gamma=3 makespan=405.000 source=event
[GAMMA] gamma=5 makespan=416.000 source=event

=== TOP 5 CRITICAL STAGES ===
stage=12  score=0.8358  window_r1=[11, 12, 13]  tail=0.9663  delay=104.0000  future_rack=3.0
stage=13  score=0.8148  window_r1=[12, 13, 14]  tail=1.0000  delay=106.3333  future_rack=1.0
stage=14  score=0.7956  window_r1=[13, 14, 15]  tail=0.9976  delay=110.5556  future_rack=0.0
stage=11  score=0.7748  window_r1=[10, 11, 12]  tail=0.8870  delay=97.4444  future_rack=5.0
stage= 9  score=0.7461  window_r1=[8, 9, 10]  tail=0.7716  delay=87.1111  future_rack=10.0

[STAGE-SCORE] saved to: C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle\stage_scores_g0_1_3_5.json

```

## Command
$ python .\\robust_stage_refine_solver.py --prefix demo01 --gammas 0 1 3 5 --iters 60 --seed 2

### Output
```text
=== ROBUST_STAGE_REFINE_V1 ===
prefix=demo01
bundle_dir=C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle
score_json=C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle\stage_scores_g0_1_3_5.json
target_stage=12
window=[11, 12, 13]
iters=60
gammas=[0, 1, 3, 5]
rho=0.850
[BASE] repair=event g0=298.000 bundle=409.062 ms_by_gamma={0: 298.0, 1: 360.0, 3: 405.0, 5: 416.0}

[BEST] iter=0 bundle=409.062 max_ms=416.000 avg_ms=369.750 ms_by_gamma={0: 298.0, 1: 360.0, 3: 405.0, 5: 416.0}
[SEARCH] accepts=0/60 wall_time_sec=11.485
[REFINE] saved to: C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle\robust_refine_stage12_r1

```

## Round 3

## Command
$ Copy-Item 'C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle\robust_refine_stage12_r1\refined_solution.json' '.\\solution_exports\\demo01_seed_bundle\\seed_solution.json' -Force

### Output
```text
(no output)
```

## Command
$ Copy-Item 'C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle\robust_refine_stage12_r1\refined_stage_plans.json' '.\\solution_exports\\demo01_seed_bundle\\seed_stage_plans.json' -Force

### Output
```text
(no output)
```

## Command
$ python .\\score_critical_stages.py --prefix demo01 --gammas 0 1 3 5 --top-k 5

### Output
```text
=== STAGE_CRITICALITY_ANALYSIS ===
prefix=demo01
bundle_dir=C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle
stage_count=15
gammas=[0, 1, 3, 5]
[GAMMA] gamma=0 makespan=298.000 source=event
[GAMMA] gamma=1 makespan=360.000 source=event
[GAMMA] gamma=3 makespan=405.000 source=event
[GAMMA] gamma=5 makespan=416.000 source=event

=== TOP 5 CRITICAL STAGES ===
stage=12  score=0.8358  window_r1=[11, 12, 13]  tail=0.9663  delay=104.0000  future_rack=3.0
stage=13  score=0.8148  window_r1=[12, 13, 14]  tail=1.0000  delay=106.3333  future_rack=1.0
stage=14  score=0.7956  window_r1=[13, 14, 15]  tail=0.9976  delay=110.5556  future_rack=0.0
stage=11  score=0.7748  window_r1=[10, 11, 12]  tail=0.8870  delay=97.4444  future_rack=5.0
stage= 9  score=0.7461  window_r1=[8, 9, 10]  tail=0.7716  delay=87.1111  future_rack=10.0

[STAGE-SCORE] saved to: C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle\stage_scores_g0_1_3_5.json

```

## Command
$ python .\\robust_stage_refine_solver.py --prefix demo01 --gammas 0 1 3 5 --iters 60 --seed 3

### Output
```text
=== ROBUST_STAGE_REFINE_V1 ===
prefix=demo01
bundle_dir=C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle
score_json=C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle\stage_scores_g0_1_3_5.json
target_stage=12
window=[11, 12, 13]
iters=60
gammas=[0, 1, 3, 5]
rho=0.850
[BASE] repair=event g0=298.000 bundle=409.062 ms_by_gamma={0: 298.0, 1: 360.0, 3: 405.0, 5: 416.0}

[BEST] iter=0 bundle=409.062 max_ms=416.000 avg_ms=369.750 ms_by_gamma={0: 298.0, 1: 360.0, 3: 405.0, 5: 416.0}
[SEARCH] accepts=0/60 wall_time_sec=10.958
[REFINE] saved to: C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle\robust_refine_stage12_r1

```

## Round Summary
| round | target_stage | window | gamma0 | gamma1 | gamma3 | gamma5 | bundle_obj | saved_dir |
|---|---:|---|---:|---:|---:|---:|---:|---|
| 1 | 12 | [11, 12, 13] | 298.000 | 360.000 | 405.000 | 416.000 | 409.062 | C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle\robust_refine_stage12_r1 |
| 2 | 12 | [11, 12, 13] | 298.000 | 360.000 | 405.000 | 416.000 | 409.062 | C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle\robust_refine_stage12_r1 |
| 3 | 12 | [11, 12, 13] | 298.000 | 360.000 | 405.000 | 416.000 | 409.062 | C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle\robust_refine_stage12_r1 |
