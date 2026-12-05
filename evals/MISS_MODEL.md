# Miss model

Built 2026-12-05 by `python -m osu_coach.miss kingred139` from 20 of
kingred139's replays on 20 maps. How it works: README, Miss model.

Each map is predicted by a model trained on the other maps only. AUC: how often a note
it happened to got a higher chance than one it didn't (0.5 is guessing, 1 is perfect).
Log loss: how surprised the chances were by what happened (lower is better).
'Patterns only' leaves out how far into the map a note is.

## Missed notes

113 of 6460 notes (1.7%).

| Model | AUC | 95% range | Circles only | Sliders only | Log loss |
|---|---|---|---|---|---|
| the player's average | - | - | - | - | 0.0885 |
| logistic | 0.72 | 0.65 to 0.80 | 0.75 | 0.68 | 0.0829 |
| XGBoost, patterns only | 0.74 | 0.70 to 0.79 | 0.76 | 0.70 | 0.0812 |
| XGBoost | 0.76 | 0.71 to 0.82 | 0.78 | 0.74 | 0.0798 |

XGBoost's chances against what happened, from the notes it thought safest to the riskiest:

| Notes | Predicted | Happened |
|---|---|---|
| 1292 | 0.4% | 0.5% |
| 1292 | 0.6% | 0.4% |
| 1292 | 1.0% | 1.0% |
| 1292 | 1.7% | 1.7% |
| 1292 | 4.6% | 5.2% |

## Notes hit outside the 300 window, or missed

972 of 6460 notes (15.0%).

| Model | AUC | 95% range | Circles only | Sliders only | Log loss |
|---|---|---|---|---|---|
| the player's average | - | - | - | - | 0.4261 |
| logistic | 0.59 | 0.54 to 0.65 | 0.60 | 0.58 | 0.4170 |
| XGBoost, patterns only | 0.62 | 0.57 to 0.66 | 0.62 | 0.61 | 0.4104 |
| XGBoost | 0.62 | 0.57 to 0.66 | 0.62 | 0.61 | 0.4103 |

XGBoost's chances against what happened, from the notes it thought safest to the riskiest:

| Notes | Predicted | Happened |
|---|---|---|
| 1292 | 8.4% | 9.1% |
| 1292 | 10.6% | 13.2% |
| 1292 | 12.9% | 12.5% |
| 1292 | 15.9% | 15.2% |
| 1292 | 23.6% | 25.2% |

## Why: what the model looks at (missed notes)

SHAP values from the model trained on every note: how much each feature moved each
note's chance, as a factor on the odds (x1.5: half as likely again). A feature is
steady when it's among the 5 that matter most in over half of the models trained
with one map left out: importance that hangs on one map isn't steady. Steady isn't
meaningful by itself (the models share most of their notes): look at how much the
odds move too. This says what the model uses, not what causes misses: a feature can
stand in for another that goes with it.

| Feature | Importance | Among the top | Safest notes (how many) | Riskiest notes (how many) |
|---|---|---|---|---|
| Time since the last note | 0.392 | 20 of 20 | 327 to 353 ms (1352): x0.58 | 66 to 162 ms (1291): x1.36 |
| How far into the map | 0.367 | 20 of 20 | 23% to 44% (1292): x0.65 | 82% to 100% (1292): x1.64 |
| Time since the last note, in beats | 0.264 | 20 of 20 | 1.00 beats (1363): x0.70 | 0.25 to 0.50 beats (1374): x1.32 |
| Distance to the next note | 0.232 | 20 of 20 | 0.0 to 0.5 diameters (1286): x0.56 | 2.5 to 5.8 diameters (1285): x1.26 |
| Distance from the last note | 0.128 | 13 of 20 | 0.0 to 0.5 diameters (1286): x0.74 | 2.5 to 5.8 diameters (1285): x1.23 |
| Quick notes in a row | 0.101 | 2 of 20 | 0 (5559): x0.93 | 3 to 12 (208): x2.36 |
| Speed needed | 0.096 | 4 of 20 | 0 to 5 diameters/s (1285): x0.81 | 14 to 38 diameters/s (1285): x1.13 |
| Time to get there | 0.075 | 0 of 20 | none (18): x0.92 | 42 to 114 ms (1382): x1.12 |
| Time to the next note | 0.068 | 1 of 20 | 356 to 11035 ms (1205): x0.91 | 163 to 176 ms (1298): x1.08 |
| Angle between the moves | 0.057 | 0 of 20 | 58° to 87° (1083): x0.96 | 129° to 180° (1083): x1.13 |
| BPM | 0.049 | 0 of 20 | 172 to 174 (1003): x0.96 | 185 to 262 (1181): x1.06 |
| 300 window | 0.044 | 0 of 20 | 36 ms (271): x0.96 | 32 ms (1452): x1.08 |
| Circle radius | 0.019 | 0 of 20 | 36.5 px (5186): x0.99 | 37.8 px (355): x1.06 |
| Right after a slider | 0.013 | 0 of 20 | yes (2999): x0.98 | no (3461): x1.01 |
| A slider's head | 0.000 | 0 of 20 | no (3451): x1.00 | no (3451): x1.00 |
| Approach time | 0.000 | 0 of 20 | 600 ms (6181): x1.00 | 600 ms (6181): x1.00 |

### Time since the last note

| Notes | Count | Odds of a miss | Missed |
|---|---|---|---|
| 66 to 162 ms | 1291 | x1.36 | 3.3% |
| 163 to 176 ms | 1298 | x1.31 | 2.9% |
| 177 to 326 ms | 1281 | x0.92 | 1.8% |
| 327 to 353 ms | 1352 | x0.58 | 0.4% |
| 356 to 11035 ms | 1220 | x0.59 | 0.4% |
| none | 18 | x0.60 | 0.0% |

### How far into the map

| Notes | Count | Odds of a miss | Missed |
|---|---|---|---|
| 0% to 23% | 1292 | x0.65 | 0.9% |
| 23% to 44% | 1292 | x0.65 | 0.9% |
| 44% to 64% | 1292 | x0.78 | 1.4% |
| 64% to 82% | 1292 | x1.16 | 2.6% |
| 82% to 100% | 1292 | x1.64 | 3.0% |

### Time since the last note, in beats

| Notes | Count | Odds of a miss | Missed |
|---|---|---|---|
| 0.25 to 0.50 beats | 1374 | x1.32 | 3.5% |
| 0.50 beats | 1203 | x1.12 | 2.7% |
| 0.50 to 1.00 beats | 1329 | x0.83 | 1.4% |
| 1.00 beats | 1363 | x0.70 | 0.5% |
| 1.00 to 32.00 beats | 1173 | x0.70 | 0.5% |
| none | 18 | x0.71 | 0.0% |

### Distance to the next note

| Notes | Count | Odds of a miss | Missed |
|---|---|---|---|
| 0.0 to 0.5 diameters | 1286 | x0.56 | 0.7% |
| 0.5 to 1.5 diameters | 1284 | x0.91 | 1.6% |
| 1.5 to 2.0 diameters | 1284 | x1.09 | 2.1% |
| 2.0 to 2.5 diameters | 1285 | x1.19 | 2.3% |
| 2.5 to 5.8 diameters | 1285 | x1.26 | 2.0% |
| none | 36 | x0.98 | 2.8% |

### Distance from the last note

| Notes | Count | Odds of a miss | Missed |
|---|---|---|---|
| 0.0 to 0.5 diameters | 1286 | x0.74 | 1.6% |
| 0.5 to 1.5 diameters | 1284 | x1.01 | 2.2% |
| 1.5 to 2.0 diameters | 1284 | x1.00 | 1.2% |
| 2.0 to 2.5 diameters | 1285 | x1.09 | 1.9% |
| 2.5 to 5.8 diameters | 1285 | x1.23 | 1.9% |
| none | 36 | x0.80 | 0.0% |
