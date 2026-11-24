"""XGBoost for the AI picker. Trained where XGBoost is installed: an admin's "Train XGBoost" button on the
PC (`python xgb_picker.py`), or the Claude loop (`python xgb_loop.py`, which downloads the data from Turso).
Vercel doesn't install XGBoost and doesn't need to.

- The trained trees are saved as plain JSON, in Turso (table xgb_model) when it's configured, else in
  the local settings table. Every copy of the site runs them with the small pure-Python evaluator below and
  re-checks for a newer model every 10 minutes.
- Training settings (which settings to try, which features to leave out, how much it must win by) live in
  Turso table xgb_config, so the Claude loop can adjust them between runs without code changes.
- Every run is logged in xgb_runs (scores, settings, what was published) so the loop can see trends.
- Champion vs challenger: each run tunes a new model AND re-tests the live model's settings on the new
  data; the better one is refitted on all the data. It's only switched on when it beats the current picker
  (BoostedStumps+LogReg) on games neither trained on; then picker.score() blends the two 50/50.

    python xgb_picker.py          train and compare (switches on only if better)
    python xgb_picker.py force    train and switch on anyway
    python xgb_picker.py off      switch it off
"""
import importlib.util
import itertools
import json
import math
import os
import random
import struct
import threading
import time

SETTING = "picker_xgb"
CONFIG_SETTING = "picker_xgb_config"
MIN_HUMAN = 20            # same minimum as the picker's own accuracy test
RELOAD_S = 600            # how often a running site looks for a newer model
PARAMS = {"objective": "binary:logistic", "eval_metric": "auc", "max_depth": 3, "eta": 0.05,
          "subsample": 0.8, "colsample_bytree": 0.8, "min_child_weight": 2, "lambda": 2.0, "seed": 42,
          "nthread": 2}
ROUNDS = 160
DEFAULT_CONFIG = {
    # every combination is tried (up to max_combos, sampled when there are more)
    "grid": {"max_depth": [2, 3, 4], "eta": [0.03, 0.08], "rounds": [120, 300], "min_child_weight": [1, 3],
             "subsample": [0.8], "colsample_bytree": [0.8], "lambda": [2.0]},
    "max_combos": 120,
    "drop_features": [],          # picker features left out of XGBoost
    "min_gain": 0.005,            # ROC AUC it must beat the current picker by to switch on
    "tune_seeds": [7],            # splits used to pick settings
    "test_seeds": [42, 43],       # different splits for the fair final comparison
    "notes": "",                  # the loop's own notes on why it changed things
}

_MODEL = {"m": None, "loaded": 0.0, "syncing": False}
_AVAIL = {"v": None}


def available() -> bool:
    if _AVAIL["v"] is None:
        _AVAIL["v"] = importlib.util.find_spec("xgboost") is not None
    return _AVAIL["v"]


# ---------------- storage: Turso when configured, else the local settings table ----------------
_ready = {"v": False}


def _turso():
    try:
        import cloud_db
        t = cloud_db.connect()
    except Exception:
        return None
    if t and not _ready["v"]:
        t.executescript("""
        CREATE TABLE IF NOT EXISTS xgb_model(id INTEGER PRIMARY KEY, json TEXT NOT NULL, ts INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS xgb_config(id INTEGER PRIMARY KEY, json TEXT NOT NULL, ts INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS xgb_runs(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, by TEXT,
            json TEXT NOT NULL)
        """)
        _ready["v"] = True
    return t


def _get_local(table_or_setting: tuple[str, str]):
    table, setting = table_or_setting
    import db
    try:
        v = json.loads(db.get_setting(setting) or "null")
    except Exception:
        v = None
    if v is None and table == "xgb_model":   # last resort: the copy the Claude loop commits to git
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "xgb_model.json")
        try:
            with open(path, encoding="utf-8") as f:
                v = json.load(f) or None
        except Exception:
            v = None
    return v


def _get(table_or_setting: tuple[str, str]):
    table, _ = table_or_setting
    t = _turso()
    if t:
        try:
            r = t.execute(f"SELECT json FROM {table} WHERE id = 1").fetchone()
            if r:
                return json.loads(r[0])
        except Exception as e:
            print(f"xgb_picker: couldn't read {table} from Turso:", e)
    return _get_local(table_or_setting)


def _put(table_or_setting: tuple[str, str], value) -> None:
    table, setting = table_or_setting
    raw = json.dumps(value)
    import db
    db.set_setting(setting, raw)
    t = _turso()
    if t:
        t.execute(f"INSERT OR REPLACE INTO {table}(id, json, ts) VALUES(1, ?, ?)", (raw, int(time.time())))


_MODEL_AT = ("xgb_model", SETTING)
_CONFIG_AT = ("xgb_config", CONFIG_SETTING)


def config() -> dict:
    c = _get(_CONFIG_AT) or {}
    out = json.loads(json.dumps(DEFAULT_CONFIG))
    out.update({k: v for k, v in c.items() if k in DEFAULT_CONFIG and k != "grid"})
    out["grid"].update(c.get("grid") or {})
    return out


def set_config(changes: dict) -> dict:
    c = config()
    for k, v in changes.items():
        if k == "grid":
            c["grid"].update(v)
        elif k in DEFAULT_CONFIG:
            c[k] = v
        else:
            raise ValueError(f"unknown setting {k!r}; known: {', '.join(DEFAULT_CONFIG)}")
    _put(_CONFIG_AT, c)
    return c


def runs(limit: int = 10) -> list[dict]:
    t = _turso()
    out = []
    if t:
        try:
            for ts, by, raw in t.execute("SELECT ts, by, json FROM xgb_runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall():
                out.append({"ts": ts, "by": by, **json.loads(raw)})
        except Exception as e:
            print("xgb_picker: couldn't read runs:", e)
    return out


def _log_run(by: str, summary: dict) -> None:
    t = _turso()
    if t:
        try:
            t.execute("INSERT INTO xgb_runs(ts, by, json) VALUES(?, ?, ?)", (int(time.time()), by, json.dumps(summary)))
        except Exception as e:
            print("xgb_picker: couldn't log the run:", e)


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


def _refresh_from_turso_bg() -> None:
    if _MODEL["syncing"]:
        return
    _MODEL["syncing"] = True

    def _run():
        try:
            t = _turso()
            if not t:
                return
            r = t.execute(f"SELECT json FROM {_MODEL_AT[0]} WHERE id = 1").fetchone()
            if not r:
                return
            m = json.loads(r[0])
            old = _MODEL["m"]
            if not (old and m and old.get("trained_ts") == m.get("trained_ts") and old.get("active") == m.get("active")):
                _MODEL["m"] = m
            _MODEL["loaded"] = time.time()
        except Exception:
            pass
        finally:
            _MODEL["syncing"] = False

    threading.Thread(target=_run, daemon=True).start()


def model() -> dict | None:
    """The live model (instant local load on cold start; Turso check in background every RELOAD_S)."""
    now = time.time()
    if _MODEL["loaded"] == 0.0:
        local_m = _get_local(_MODEL_AT)
        if local_m is not None:
            _MODEL["m"] = local_m
            _MODEL["loaded"] = now
            _refresh_from_turso_bg()
            return _MODEL["m"]
    if now - _MODEL["loaded"] > RELOAD_S:
        if _MODEL["m"] is not None:
            _MODEL["loaded"] = now
            _refresh_from_turso_bg()
        else:
            m = _get(_MODEL_AT)
            old = _MODEL["m"]
            if not (old and m and old.get("trained_ts") == m.get("trained_ts") and old.get("active") == m.get("active")):
                _MODEL["m"] = m
            _MODEL["loaded"] = now
    return _MODEL["m"]


def version() -> tuple:
    m = model()
    return (m.get("trained_ts"), m.get("active")) if m else (None, None)


def info() -> dict:
    m = model() or {}
    return {k: m.get(k) for k in ("active", "roc_auc", "base_roc_auc", "n", "trained_ts", "note", "settings",
                                  "tried", "train_s", "by")} | {"installed_here": available()}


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


def _grid(cfg: dict) -> list[dict]:
    keys = list(cfg["grid"])
    combos = [dict(zip(keys, vals)) for vals in itertools.product(*(cfg["grid"][k] for k in keys))]
    if len(combos) > cfg["max_combos"]:
        combos = random.Random(1).sample(combos, cfg["max_combos"])
    return combos


def _params(g: dict) -> tuple[dict, int]:
    return PARAMS | {k: v for k, v in g.items() if k != "rounds"}, int(g.get("rounds") or ROUNDS)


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


def train(force: bool = False, by: str = "button") -> dict:
    """Tune, test champion vs challenger vs the current picker on fresh splits, publish. Returns a summary."""
    import picker
    cfg = config()
    t0 = time.time()
    rows = picker.dataset()
    human = [r for r in rows if r[3]]
    ai_rows = [r for r in rows if not r[3]]
    pos = sum(1 for r in human if r[0] == 1)
    if len(human) < MIN_HUMAN or pos == 0 or pos == len(human):
        return {"ok": False, "error": f"Needs at least {MIN_HUMAN} graded games with both good and bad "
                                      f"(you have {len(human)}: {pos} good). Grade more games first."}
    keys = [k for k in picker.FEATURE_KEYS if k not in set(cfg["drop_features"])]

    # 1. Challenger: try the settings grid on the tuning split(s), keep the best
    grid = _grid(cfg)
    tuned = []
    for g in grid:
        p, r = _params(g)
        tuned.append((_cv_auc(human, ai_rows, keys, p, r, cfg["tune_seeds"]), g))
    tuned.sort(key=lambda t: -t[0])
    candidates = [("challenger", tuned[0][1], keys)]
    live = model()
    if live and live.get("settings") and all(k in picker.FEATURE_KEYS for k in live.get("features") or []):
        candidates.append(("champion", live["settings"], live["features"]))

    # 2. Fair final test on different splits: each candidate and the current picker on the same games
    scored = []
    for name, g, ks in candidates:
        p, r = _params(g)
        scored.append((round(_cv_auc(human, ai_rows, ks, p, r, cfg["test_seeds"]), 3), name, g, ks))
    scored.sort(key=lambda t: -t[0])
    auc_x, winner, g, ks = scored[0]
    auc_b = round(_base_cv_auc(human, ai_rows, cfg["test_seeds"]), 3)

    # 3. Refit the winner on all the data (new grades included) and publish it
    p, r = _params(g)
    booster, d, X = _fit(rows, ks, p, r)
    m = _export(booster, d, X, ks)
    gain = booster.get_score(importance_type="gain")
    total = sum(gain.values()) or 1.0
    importance = {k: round(v / total, 3) for k, v in sorted(gain.items(), key=lambda kv: -kv[1])}
    better = auc_x >= auc_b + cfg["min_gain"]
    edges = {k: ("low" if g.get(k) == min(v) else "high") for k, v in cfg["grid"].items()
             if len(v) > 1 and g.get(k) in (min(v), max(v))}
    m.update({"active": bool(better or force), "roc_auc": auc_x, "base_roc_auc": auc_b, "n": len(rows),
              "human": len(human), "trained_ts": int(time.time()), "settings": g, "tried": len(grid),
              "train_s": round(time.time() - t0, 1), "by": by, "winner": winner,
              "note": ("Switched on: beats the current model." if better else
                       "Switched on by hand, although it doesn't beat the current model." if force else
                       "Kept off: it doesn't beat the current model yet. More graded games will help.")})
    _put(_MODEL_AT, {k: v for k, v in m.items() if k != "_c"})
    _MODEL.update({"m": m, "loaded": time.time()})
    summary = {"ok": True, "n": len(rows), "human": len(human), "good": pos, "roc_auc": auc_x, "base_roc_auc": auc_b,
               "active": m["active"], "winner": winner, "settings": g, "settings_at_grid_edge": edges,
               "candidates": [{"name": n, "roc_auc": a, "settings": gg} for a, n, gg, _ in scored],
               "top_tuning": [{"roc_auc": round(a, 3), "settings": gg} for a, gg in tuned[:5]],
               "feature_importance": dict(list(importance.items())[:12]),
               "unused_features": [k for k in ks if k not in gain], "dropped_features": cfg["drop_features"],
               "tried": len(grid), "train_s": m["train_s"], "note": m["note"], "config_notes": cfg.get("notes") or ""}
    _log_run(by, {k: v for k, v in summary.items() if k not in ("top_tuning",)})
    return {**summary, **info()}


def switch_off() -> dict:
    m = model()
    if m:
        m = {k: v for k, v in m.items() if k != "_c"} | {"active": False, "note": "Switched off by an admin."}
        _put(_MODEL_AT, m)
        _MODEL.update({"m": m, "loaded": time.time()})
    return {"ok": True, **info()}


if __name__ == "__main__":
    import sys
    arg = (sys.argv[1:] or [""])[0].lower()
    if arg == "off":
        print(switch_off())
    else:
        if not available():
            sys.exit("Install it first: pip install xgboost")
        print(json.dumps(train(force=arg == "force", by="pc"), indent=2))
