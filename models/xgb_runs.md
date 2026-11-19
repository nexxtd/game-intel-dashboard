# XGBoost runs (newest first)

| When (UTC) | By | Graded | XGBoost | Current picker | Live | Winner | Settings |
|---|---|---|---|---|---|---|---|
| 2026-11-19 19:54 | claude-loop | 303 | 0.86 | 0.827 | on | champion | `{"max_depth": 4, "eta": 0.03, "rounds": 120, "min_child_weight": 1, "subsample": 0.8, "colsample_bytree": 0.8, "lambda": 2.0}` |
| 2026-11-19 19:53 | claude-loop | 303 | 0.86 | 0.827 | on | challenger | `{"max_depth": 4, "eta": 0.03, "rounds": 120, "min_child_weight": 1, "subsample": 0.8, "colsample_bytree": 0.8, "lambda": 2.0}` |

## Current training settings

```json
{
  "grid": {
    "max_depth": [
      3,
      4,
      5,
      6
    ],
    "eta": [
      0.01,
      0.03,
      0.05
    ],
    "rounds": [
      60,
      120,
      200
    ],
    "min_child_weight": [
      0.5,
      1,
      2
    ],
    "subsample": [
      0.8
    ],
    "colsample_bytree": [
      0.8
    ],
    "lambda": [
      2.0
    ]
  },
  "max_combos": 108,
  "drop_features": [],
  "min_gain": 0.005,
  "tune_seeds": [
    7
  ],
  "test_seeds": [
    42,
    43
  ],
  "notes": "round 2: best was at the edge (depth 4, eta 0.03, 120 trees, min_child_weight 1) so widened past it"
}
```
