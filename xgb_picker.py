"""XGBoost for the AI picker, trained only when an admin asks (the "Train XGBoost" button, or
`python xgb_picker.py`), on the PC: Vercel doesn't install XGBoost.

The trained trees are saved as plain JSON in the settings table (key picker_xgb), so every copy of the
site uses the model with the small pure-Python evaluator below, without XGBoost installed. The PC's
scout.db upload to Turso (cloud_base) carries it to the site.

It only switches on when it beats the current picker (BoostedStumps+LogReg) on the same out-of-fold test
(games it didn't train on). Then picker.score() blends the two 50/50. With few graded games it usually
loses (XGBoost wants a few hundred), and the site keeps the current model.

    python xgb_picker.py          train and compare (switches on only if better)
    python xgb_picker.py force    train and switch on anyway
    python xgb_picker.py off      switch it off
"""
import json
import math
import random
import struct
import time

SETTING = "picker_xgb"
MIN_HUMAN = 20            # same minimum as the picker's own accuracy test
MIN_GAIN = 0.005          # ROC AUC it must beat the current model by
PARAMS = {"objective": "binary:logistic", "eval_metric": "auc", "max_depth": 3, "eta": 0.05,
          "subsample": 0.8, "colsample_bytree": 0.8, "min_child_weight": 2, "lambda": 2.0, "seed": 42,
          "nthread": 2}
ROUNDS = 160

_MODEL = {"m": None, "loaded": False}


def available() -> bool:
    try:
        import xgboost  # noqa: F401
        return True
    except Exception:
        return False


# ---------------- using a saved model (no XGBoost needed) ----------------
def _f32(v: float) -> float:
    """XGBoost compares features as 32-bit floats: do the same so answers match it exactly."""
    return struct.unpack("f", struct.pack("f", v))[0]


def _compile(m: dict) -> list:
    """Each tree as {node id: (feature, threshold, yes, no, missing)} or {node id: leaf value}, built once."""
    if "_c" not in m:
        out = []
        for t in m["trees"]:
            nodes, stack = {}, [t]
            while stack:
                n = stack.pop()
                if "leaf" in n:
                    nodes[n["nodeid"]] = float(n["leaf"])
                else:
                    nodes[n["nodeid"]] = (n["split"], _f32(n["split_condition"]), n["yes"], n["no"], n["missing"])
                    stack.extend(n.get("children") or [])
            out.append(nodes)
        m["_c"] = out
    return m["_c"]


def _margin(m: dict, x: dict) -> float:
    xs = {k: (None if v is None or (isinstance(v, float) and math.isnan(v)) else _f32(float(v))) for k, v in x.items()}
    z = m["offset"]
    for nodes in _compile(m):
        n = nodes[0]
        while type(n) is tuple:
            v = xs.get(n[0])
            n = nodes[n[4] if v is None else (n[2] if v < n[1] else n[3])]
        z += n
    return z


def predict(x: dict, m: dict | None = None) -> float | None:
    """Probability the game is good, or None when no XGBoost model is switched on."""
    m = m or model()
    if not m or not m.get("active"):
        return None
    z = _margin(m, x)
    return 1.0 / (1.0 + math.exp(-max(-35.0, min(35.0, z))))


def model() -> dict | None:
    if not _MODEL["loaded"]:
        import db
        try:
            _MODEL["m"] = json.loads(db.get_setting(SETTING) or "null")
        except Exception:
            _MODEL["m"] = None
        _MODEL["loaded"] = True
    return _MODEL["m"]


def info() -> dict:
    m = model() or {}
    return {k: m.get(k) for k in ("active", "roc_auc", "base_roc_auc", "n", "trained_ts", "note", "settings",
                                  "tried", "train_s")} | {
        "installed_here": available()}


# ---------------- training (needs XGBoost) ----------------
def _matrix(rows, keys):
    import numpy as np
    X = np.array([[float("nan") if x.get(k) is None else float(x[k]) for k in keys] for _, x, _, _ in rows],
                 dtype=float)
    y = np.array([r[0] for r in rows], dtype=float)
    w = np.array([r[2] for r in rows], dtype=float)
    return X, y, w


def _fit(rows, keys, params=None, rounds=None):
    import xgboost as xgb
    X, y, w = _matrix(rows, keys)
    d = xgb.DMatrix(X, label=y, weight=w, feature_names=keys, missing=float("nan"))
    return xgb.train(params or PARAMS, d, num_boost_round=rounds or ROUNDS), d, X


# Settings tried when training ("train a lot"): tree depth, learning speed, number of trees, smallest leaf
GRID = [{"max_depth": d, "eta": e, "rounds": r, "min_child_weight": c}
        for d in (2, 3, 4) for e in (0.03, 0.08) for r in (120, 300) for c in (1, 3)]


def _folds(human, seed: int, k: int = 5) -> list[list[int]]:
    """k groups with the same mix of good and bad games, each tested by a model that never saw it."""
    pos_i = [i for i, r in enumerate(human) if r[0] == 1]
    neg_i = [i for i, r in enumerate(human) if r[0] == 0]
    rng = random.Random(seed)
    rng.shuffle(pos_i)
    rng.shuffle(neg_i)
    folds = [[] for _ in range(k)]
    for n, i in enumerate(pos_i):
        folds[n % k].append(i)
    for n, i in enumerate(neg_i):
        folds[n % k].append(i)
    return [f for f in folds if f]


def _cv_auc(human, ai_rows, keys, params, rounds, seeds) -> float:
    import picker
    import xgboost as xgb
    y_t, p_t = [], []
    for seed in seeds:
        for va in _folds(human, seed):
            vs = set(va)
            tr = [human[i] for i in range(len(human)) if i not in vs] + ai_rows
            if len({r[0] for r in tr}) < 2:
                continue
            booster, _, _ = _fit(tr, keys, params, rounds)
            Xv, yv, _ = _matrix([human[i] for i in va], keys)
            p_t += list(booster.predict(xgb.DMatrix(Xv, feature_names=keys, missing=float("nan"))))
            y_t += list(yv)
    return picker._roc_auc([int(v) for v in y_t], [float(v) for v in p_t])


def _base_cv_auc(human, ai_rows, seeds) -> float:
    import picker
    y_t, p_t = [], []
    for seed in seeds:
        for va in _folds(human, seed):
            vs = set(va)
            tr = [human[i] for i in range(len(human)) if i not in vs] + ai_rows
            if len({r[0] for r in tr}) < 2:
                continue
            w, mn, sd, b, med, sb, slr, st = picker._fit(tr)
            for i in va:
                y_t.append(human[i][0])
                p_t.append(picker._predict_model(human[i][1], w, mn, sd, b, med, sb, slr, st)[0])
    return picker._roc_auc(y_t, p_t)


def _row(X, j, keys) -> dict:
    return {k: (None if math.isnan(X[j][i]) else float(X[j][i])) for i, k in enumerate(keys)}


def _export(booster, d, X, keys) -> dict:
    """Trees as JSON plus the constant XGBoost adds (read off a real prediction, so any version works).
    Checks the copy gives XGBoost's own answers before it can be saved."""
    trees = [json.loads(t) for t in booster.get_dump(dump_format="json")]
    m = {"trees": trees, "offset": 0.0, "features": keys}
    raw = booster.predict(d, output_margin=True)
    m["offset"] = float(raw[0]) - _margin(m, _row(X, 0, keys))
    worst = max(abs(float(raw[j]) - _margin(m, _row(X, j, keys))) for j in range(len(raw)))
    if worst > 1e-3:
        raise RuntimeError(f"exported XGBoost model doesn't match XGBoost (off by {worst:.4f})")
    return m


def train(force: bool = False) -> dict:
    """Train, compare with the current picker on the same held-out games, save. Returns info()."""
    import db
    import picker
    keys = list(picker.FEATURE_KEYS)
    rows = picker.dataset()
    human = [r for r in rows if r[3]]
    ai_rows = [r for r in rows if not r[3]]
    pos = sum(1 for r in human if r[0] == 1)
    if len(human) < MIN_HUMAN or pos == 0 or pos == len(human):
        return {"ok": False, "error": f"Needs at least {MIN_HUMAN} graded games with both good and bad "
                                      f"(you have {len(human)}: {pos} good). Grade more games first."}

    # 1. Tuning: try every setting in GRID on one split of the graded games, keep the best
    t0 = time.time()
    best = None
    for g in GRID:
        params = PARAMS | {k: v for k, v in g.items() if k != "rounds"}
        auc = _cv_auc(human, ai_rows, keys, params, g["rounds"], seeds=(7,))
        if best is None or auc > best[0]:
            best = (auc, params, g["rounds"], g)
    _, params, rounds, chosen = best

    # 2. Fair final test on two fresh splits (not the one used for tuning), same games for both models
    seeds = (42, 43)
    auc_x = round(_cv_auc(human, ai_rows, keys, params, rounds, seeds), 3)
    auc_b = round(_base_cv_auc(human, ai_rows, seeds), 3)

    booster, d, X = _fit(rows, keys, params, rounds)
    m = _export(booster, d, X, keys)
    m["settings"] = chosen
    m["tried"] = len(GRID)
    m["train_s"] = round(time.time() - t0, 1)
    better = auc_x >= auc_b + MIN_GAIN
    m.update({"active": bool(better or force), "roc_auc": auc_x, "base_roc_auc": auc_b, "n": len(rows),
              "trained_ts": int(time.time()),
              "note": ("Switched on: beats the current model." if better else
                       "Switched on by hand, although it doesn't beat the current model." if force else
                       "Kept off: it doesn't beat the current model yet. More graded games will help.")})
    db.set_setting(SETTING, json.dumps({k: v for k, v in m.items() if k != "_c"}))
    _MODEL.update({"m": m, "loaded": True})
    return {"ok": True, **info()}


def switch_off() -> dict:
    import db
    m = model()
    if m:
        m["active"] = False
        m["note"] = "Switched off by an admin."
        db.set_setting(SETTING, json.dumps({k: v for k, v in m.items() if k != "_c"}))
    return {"ok": True, **info()}


if __name__ == "__main__":
    import sys
    arg = (sys.argv[1:] or [""])[0].lower()
    if arg == "off":
        print(switch_off())
    else:
        if not available():
            sys.exit("Install it first: pip install xgboost")
        print(json.dumps(train(force=arg == "force"), indent=2))
