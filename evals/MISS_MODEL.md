# Miss model

Built 2026-12-04 by `python -m osu_coach.miss kingred139` from 20 of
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
