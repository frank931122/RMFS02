# Coding Record - 2026-03-07 18:42:23

- Task: follow todolist.md promote->rescore->rerun V2 workflow
- Workdir: `C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5`

## Command
$ Copy-Item '.\\solution_exports\\demo01_seed_bundle' '.\\solution_exports\\demo01_seed_bundle_before_promote_v2_seed10' -Recurse -Force

### Output
```text
(no output)
```

## Command
$ Copy-Item '.\\solution_exports\\demo01_seed_bundle\\robust_refine_v2_top4_r1_seed10\\refined_solution.json' '.\\solution_exports\\demo01_seed_bundle\\seed_solution.json' -Force

### Output
```text
(no output)
```

## Command
$ Copy-Item '.\\solution_exports\\demo01_seed_bundle\\robust_refine_v2_top4_r1_seed10\\refined_stage_plans.json' '.\\solution_exports\\demo01_seed_bundle\\seed_stage_plans.json' -Force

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
[GAMMA] gamma=5 makespan=415.000 source=event

=== TOP 5 CRITICAL STAGES ===
stage=13  score=0.8263  window_r1=[12, 13, 14]  tail=0.9952  delay=104.0000  future_rack=1.0
stage=12  score=0.8169  window_r1=[11, 12, 13]  tail=0.9687  delay=104.0000  future_rack=3.0
stage=14  score=0.7967  window_r1=[13, 14, 15]  tail=1.0000  delay=110.5556  future_rack=0.0
stage=11  score=0.7758  window_r1=[10, 11, 12]  tail=0.8892  delay=97.4444  future_rack=5.0
stage= 9  score=0.7470  window_r1=[8, 9, 10]  tail=0.7735  delay=87.1111  future_rack=10.0

[STAGE-SCORE] saved to: C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle\stage_scores_g0_1_3_5.json

```

## Command
$ python .\\robust_stage_refine_solver_v2.py --prefix demo01 --gammas 0 1 3 5 --top-k-stages 4 --window-r 1 --sweep-iters 40 --max-sweeps 3 --seed 11

### Output
```text
=== ROBUST_STAGE_REFINE_V2 ===
prefix=demo01
bundle_dir=C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle
score_json=C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle\stage_scores_g0_1_3_5.json
top_k_stages=4
window_r_init=1
sweep_iters=40
max_sweeps=3
gammas=[0, 1, 3, 5]
rho=0.850
[BASE] repair=event g0=298.000 bundle=408.175 ms_by_gamma={0: 298.0, 1: 360.0, 3: 405.0, 5: 415.0}

=== TOP 5 CRITICAL STAGES ===
stage=13  score=0.8263  window_r1=[12, 13, 14]  tail=0.9952  delay=104.0000  future_rack=1.0
stage=12  score=0.8169  window_r1=[11, 12, 13]  tail=0.9687  delay=104.0000  future_rack=3.0
stage=14  score=0.7967  window_r1=[13, 14, 15]  tail=1.0000  delay=110.5556  future_rack=0.0
stage=11  score=0.7758  window_r1=[10, 11, 12]  tail=0.8892  delay=97.4444  future_rack=5.0
stage= 9  score=0.7470  window_r1=[8, 9, 10]  tail=0.7735  delay=87.1111  future_rack=10.0

[SWEEP] idx=1 window_r=1 windows=[[12, 13, 14], [11, 12, 13], [13, 14, 15], [10, 11, 12]]
[WINDOW] sweep=1 idx=1/4 window=[12, 13, 14]
[WINDOW] sweep=1 idx=2/4 window=[11, 12, 13]
[WINDOW] sweep=1 idx=3/4 window=[13, 14, 15]
[WINDOW] sweep=1 idx=4/4 window=[10, 11, 12]
[SWEEP] no improvement at r=1, expand to r=2

[SWEEP] idx=2 window_r=2 windows=[[11, 12, 13, 14, 15], [10, 11, 12, 13, 14], [12, 13, 14, 15], [9, 10, 11, 12, 13]]
[WINDOW] sweep=2 idx=1/4 window=[11, 12, 13, 14, 15]
[WINDOW] sweep=2 idx=2/4 window=[10, 11, 12, 13, 14]
[WINDOW] sweep=2 idx=3/4 window=[12, 13, 14, 15]
[WINDOW] sweep=2 idx=4/4 window=[9, 10, 11, 12, 13]
[SWEEP] no improvement after full sweep, stop

[BEST] bundle=408.175 max_ms=415.000 avg_ms=369.500 ms_by_gamma={0: 298.0, 1: 360.0, 3: 405.0, 5: 415.0}
[SEARCH] accepts=0 wall_time_sec=60.474
[REFINE] saved to: C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle\robust_refine_v2_top4_r1_seed11

```

## Key Results
### score_critical_stages sources
- [GAMMA] gamma=0 makespan=298.000 source=event
- [GAMMA] gamma=1 makespan=360.000 source=event
- [GAMMA] gamma=3 makespan=405.000 source=event
- [GAMMA] gamma=5 makespan=415.000 source=event

### V2 best summary
- [BEST] bundle=408.175 max_ms=415.000 avg_ms=369.500 ms_by_gamma={0: 298.0, 1: 360.0, 3: 405.0, 5: 415.0}
- [REFINE] saved to: C:\Users\Administrator\PyCharmMiscProject\RMFS01\pythonProject5\solution_exports\demo01_seed_bundle\robust_refine_v2_top4_r1_seed11
