"""Self-training pure-Python ML picker combining L2 Logistic Regression + Gradient Boosted Stumps."""
from datetime import datetime, timezone
import json
import math
import random
import re
import time

import config
import db

DB = db.DB
DB.execute("""
CREATE TABLE IF NOT EXISTS picker_labels(
  universe_id INTEGER PRIMARY KEY,
  label INTEGER,
  game_json TEXT,
  source TEXT,
  ts INTEGER
)""")
DB.commit()

STATE = {
    "weights": {},
    "means": {},
    "stds": {},
    "medians": {},
    "bias": 0.0,
    "stumps": [],
    "stump_base": 0.0,
    "stump_lr": 0.08,
    "n": 0,
    "pos": 0,
    "neg": 0,
    "accuracy": None,
    "roc_auc": None,
    "pr_auc": None,
    "f1": None,
    "p25": None,
    "trained_ts": 0,
    "top_pos": [],
    "top_neg": [],
    "outcomes": 0,
    "by_claude": 0,
    "by_ai": 0,
    "by_human": 0,
}

NUMERIC = [
    "log_ccu",
    "log_visits",
    "log_eff",
    "golden_margin",
    "log_fav",
    "fav_rate",
    "log_age",
    "log_since_update",
    "growth",
    "max_players",
    "is_group",
    "verified",
    "copy_allowed",
    "licensed",
    "upd_tag",
    "has_emoji",
    "desc_len_log",
    "like_ratio",
    "has_votes",
    "above_300_ccu",
    "in_visit_window",
    "has_discord_hint",
]

TEXT_FLAG_PATTERNS = {
    "flag_steal": r"\bsteal a\b|\bstealing\b",
    "flag_brainrot": r"\bbrainrot\b|\bobunga\b|\bskibidi\b",
    "flag_rng": r"\brng\b",
    "flag_modded": r"\bmodded\b|\[mod\]|\breupload\b|\buncopylocked\b|\bfree admin\b|\bclone\b|\bfan ?game\b|\bunofficial\b",
    "flag_anime_ip": r"\banime\b|\bnaruto\b|\bone piece\b|\bbleach\b|\bjujutsu\b|\bgoku\b|\bsonic\b|\bmario\b|\bpokemon\b|\bpikachu\b|\bdemon slayer\b",
    "flag_untitled": r"\buntitled\b",
    "flag_sim": r"\bsimulator\b",
    "flag_tycoon": r"\btycoon\b",
    "flag_obby": r"\bobby\b|\bparkour\b|\btower\b",
    "flag_horror": r"\bhorror\b|\bscary\b|\bbackrooms\b",
    "flag_rpg": r"\brpg\b|\bdungeon\b|\bquest\b|\badventure\b",
    "flag_sandbox": r"\bsandbox\b|\bbuild\b|\bcraft\b|\bsurvival\b",
    "flag_codes": r"\bcodes?\b|\bevent\b|\bseason\b",
    "flag_alpha_beta": r"\b(alpha|beta|early access|demo)\b",
    "flag_blocked": None,
}
TEXT_FLAGS = list(TEXT_FLAG_PATTERNS.keys())
FEATURE_KEYS = NUMERIC + TEXT_FLAGS

LABELS = {
    "log_ccu": "active players",
    "log_visits": "total visits",
    "log_eff": "CCU per 1M visits",
    "golden_margin": "Golden Ratio margin",
    "log_fav": "favourites",
    "fav_rate": "favourite rate",
    "log_age": "game age",
    "log_since_update": "time since update",
    "growth": "CCU trend",
    "max_players": "server size",
    "is_group": "group game",
    "verified": "verified studio",
    "copy_allowed": "uncopylocked",
    "licensed": "studio API/all-genre",
    "upd_tag": "update tag in title",
    "has_emoji": "emoji in title",
    "desc_len_log": "description detail",
    "like_ratio": "like ratio",
    "has_votes": "public vote signal",
    "above_300_ccu": "300+ CCU threshold",
    "in_visit_window": "100K-999K visit window",
    "has_discord_hint": "community link/tag in text",
    "flag_steal": "'Steal a' title pattern",
    "flag_brainrot": "brainrot meme copy",
    "flag_rng": "RNG title",
    "flag_modded": "modded/clone/reupload signal",
    "flag_anime_ip": "anime/branded IP risk",
    "flag_untitled": "'untitled' in title",
    "flag_sim": "simulator",
    "flag_tycoon": "tycoon",
    "flag_obby": "obby/parkour",
    "flag_horror": "horror",
    "flag_rpg": "RPG/adventure",
    "flag_sandbox": "sandbox/craft",
    "flag_codes": "codes/event framing",
    "flag_alpha_beta": "alpha/beta/early access",
    "flag_blocked": "blocked keyword/symbol",
}

BINARY_FLAGS = {
    "is_group", "verified", "copy_allowed", "licensed", "upd_tag", "has_emoji",
    "has_votes", "above_300_ccu", "in_visit_window", "has_discord_hint", *TEXT_FLAGS,
}

STOP = {
    "the", "and", "for", "with", "that", "this", "from", "your", "you", "are",
    "have", "has", "was", "will", "not", "all", "can", "out", "new", "more",
    "now", "like", "just", "play", "game", "roblox", "update", "beta", "alpha",
}


def _days(iso: str | None) -> float | None:
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        return max(1.0, (datetime.now(timezone.utc) - dt).total_seconds() / 86400.0)
    except Exception:
        return None


def _golden_tier_need(visits: float) -> float:
    if visits <= 1_000_000:
        return 150.0
    if visits <= 10_000_000:
        return 80.0
    if visits <= 100_000_000:
        return 40.0
    return 20.0


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))


def _game_for(uid: int) -> dict | None:
    g = db.get_game_meta(uid)
    if g and g.get("created"):
        return g
    gc = db.get_game_cache(uid)
    if gc and gc.get("created"):
        return gc
    row = DB.execute("SELECT game_json FROM picker_labels WHERE universe_id=?", (uid,)).fetchone()
    if row and row[0]:
        try:
            gj = json.loads(row[0])
            if gj:
                return gj
        except Exception:
            pass
    return g or gc


def _growth_for(uid: int, snaps_map: dict | None = None) -> float | None:
    if snaps_map is not None:
        h = snaps_map.get(uid, [])
    else:
        h = DB.execute("SELECT ts, ccu, visits FROM snapshots WHERE universe_id=? ORDER BY ts ASC", (uid,)).fetchall()
    if len(h) >= 2 and (h[0][1] or 0) > 0:
        return max(-1.0, min(2.0, ((h[-1][1] or 0) - (h[0][1] or 0)) / max(h[0][1] or 1, 1)))
    return None


def features(g: dict, votes: dict | None = None, growth: float | None = None) -> dict[str, float | None]:
    """Extract leakage-free pre-outreach features from Roblox metadata, votes, and trend."""
    uid = g.get("id")
    if votes is None and uid:
        votes = db.get_votes_meta(uid)
    if growth is None and uid:
        growth = _growth_for(uid)

    name = str(g.get("name") or "")
    desc = str(g.get("description") or "")
    creator = g.get("creator") or {}
    cname = str(creator.get("name") or "")
    ctype = str(creator.get("type") or "")
    ccu = max(0.0, float(g.get("playing") or 0))
    visits = max(0.0, float(g.get("visits") or 0))
    eff = ccu / max(visits / 1_000_000.0, 1e-6) if visits > 0 else 0.0
    need = _golden_tier_need(visits)
    fav = max(0.0, float(g.get("favoritedCount") or 0))
    age = _days(g.get("created"))
    since_upd = _days(g.get("updated"))

    up = max(0.0, float((votes or {}).get("upVotes") or 0))
    down = max(0.0, float((votes or {}).get("downVotes") or 0))
    tot_votes = up + down
    like_ratio = (up / tot_votes) if tot_votes >= 10 else None

    low_all = f"{name} {desc} {cname}".lower()
    low_title = name.lower()

    out: dict[str, float | None] = {
        "log_ccu": math.log1p(ccu),
        "log_visits": math.log1p(visits),
        "log_eff": math.log1p(eff),
        "golden_margin": math.log((eff + 1.0) / need) if eff > 0 else -5.0,
        "log_fav": math.log1p(fav) if g.get("favoritedCount") is not None else None,
        "fav_rate": math.log1p(max(0.0, fav) * 1000.0 / max(visits, 1.0)) if (g.get("favoritedCount") is not None and visits > 0) else None,
        "log_age": math.log1p(age) if age is not None else None,
        "log_since_update": math.log1p(since_upd) if since_upd is not None else None,
        "growth": growth,
        "max_players": float(g.get("maxPlayers") or 0) if g.get("maxPlayers") is not None else None,
        "is_group": 1.0 if ctype == "Group" else (0.0 if ctype else None),
        "verified": 1.0 if creator.get("hasVerifiedBadge") else 0.0,
        "copy_allowed": 1.0 if g.get("copyingAllowed") else 0.0,
        "licensed": 1.0 if (g.get("isAllGenreAllowed") or g.get("studioAccessToApisAllowed")) else 0.0,
        "upd_tag": 1.0 if re.search(r"\[[^\]]*(upd|new|beta|v\d|part|event)[^\]]*\]", low_title) else 0.0,
        "has_emoji": 1.0 if any(ord(c) > 0x2600 for c in name) else 0.0,
        "desc_len_log": math.log1p(len(desc)) if g.get("created") else None,
        "like_ratio": like_ratio,
        "has_votes": 1.0 if like_ratio is not None else 0.0,
        "above_300_ccu": 1.0 if ccu >= 300 else 0.0,
        "in_visit_window": 1.0 if (config.MIN_VISITS <= visits <= config.MAX_VISITS) else 0.0,
        "has_discord_hint": 1.0 if ("discord" in low_all or "guilded" in low_all or ".gg/" in low_all) else 0.0,
    }

    for k, pat in TEXT_FLAG_PATTERNS.items():
        if pat is None:
            continue
        out[k] = 1.0 if re.search(pat, low_title if k == "flag_untitled" else low_all) else 0.0

    is_blk, _ = config.check_blocked(name, desc)
    out["flag_blocked"] = 1.0 if is_blk else 0.0
    return out


def remember(uid: int, label: int, game: dict | None = None, source: str = "you"):
    g = game or _game_for(uid) or {"id": uid}
    if g and g.get("created"):
        db.save_games_meta([g])
    DB.execute(
        "INSERT OR REPLACE INTO picker_labels(universe_id, label, game_json, source, ts) VALUES(?,?,?,?,?)",
        (uid, 1 if label > 0 else -1, json.dumps(g), source, int(time.time())),
    )
    DB.commit()


def dataset() -> list[tuple[int, dict, float, bool]]:
    """Build deduplicated training rows (y, raw_feats, sample_weight, is_human)."""
    meta_map = db.get_all_games_meta()
    votes_map = db.get_all_votes_meta()
    snaps_map: dict[int, list] = {}
    for uid, ts, ccu, visits in DB.execute("SELECT universe_id, ts, ccu, visits FROM snapshots ORDER BY ts ASC"):
        snaps_map.setdefault(uid, []).append((ts, ccu, visits))

    records: dict[int, dict] = {}

    # 1. picker_labels (ordered chronologically so latest intentional label wins)
    for uid, label, gj, src, ts in DB.execute(
        "SELECT universe_id, label, game_json, source, ts FROM picker_labels WHERE universe_id IS NOT NULL ORDER BY ts ASC"
    ):
        if not uid:
            continue
        g = meta_map.get(uid)
        if not g and gj:
            try:
                g = json.loads(gj)
            except Exception:
                g = None
        if not g:
            continue
        g.setdefault("id", uid)
        is_human = (src != "ai_guide")
        wt = 0.45 if src == "ai_guide" else (2.5 if src == "deal" else 1.0)
        records[uid] = {"uid": uid, "y": 1 if label > 0 else 0, "g": g, "w": wt, "human": is_human}

    # 2. Explicit human feedback overrides any prior label
    for uid, name, verdict, ccu, visits in DB.execute(
        "SELECT universe_id, name, verdict, ccu, visits FROM feedback WHERE universe_id IS NOT NULL ORDER BY ts ASC"
    ):
        g = dict(meta_map.get(uid) or db.get_game_cache(uid) or {})
        g.setdefault("id", uid)
        if not g.get("name"):
            g["name"] = name
        if not g.get("playing"):
            g["playing"] = ccu or 0
        if not g.get("visits"):
            g["visits"] = visits or 0
        records[uid] = {"uid": uid, "y": 1 if str(verdict).lower() == "good" else 0, "g": g, "w": 1.3, "human": True}

    # 3. High-signal outreach/deal outcomes (real conversion outcomes!)
    for uid, name, st in DB.execute(
        "SELECT universe_id, name, status FROM leads WHERE status IN ('deal', 'interested', 'replied')"
    ):
        g = dict(meta_map.get(uid) or db.get_game_cache(uid) or {})
        if not g:
            continue
        g.setdefault("id", uid)
        if not g.get("name"):
            g["name"] = name
        wt = 2.5 if st == "deal" else 1.6
        records[uid] = {"uid": uid, "y": 1, "g": g, "w": wt, "human": True}

    out = []
    for uid, r in sorted(records.items()):
        x = features(r["g"], votes=votes_map.get(uid), growth=_growth_for(uid, snaps_map))
        out.append((r["y"], x, r["w"], r["human"]))
    return out


# ---------------- Pure-Python Models (Fold-Safe) ----------------
def _compute_medians(rows: list[tuple[int, dict, float, bool]]) -> dict[str, float]:
    medians = {}
    for k in FEATURE_KEYS:
        vals = sorted(float(x[k]) for _, x, _, _ in rows if x.get(k) is not None)
        medians[k] = vals[len(vals) // 2] if vals else 0.0
    return medians


def _impute_row(x: dict, medians: dict[str, float]) -> list[float]:
    return [float(medians[k] if x.get(k) is None else x[k]) for k in FEATURE_KEYS]


def _fit_logreg(rows: list[tuple[int, dict, float, bool]], medians: dict[str, float], reg: float = 0.11, epochs: int = 320, seed: int = 42):
    X_raw = [_impute_row(x, medians) for _, x, _, _ in rows]
    means, stds = {}, {}
    n = len(rows)
    for j, k in enumerate(FEATURE_KEYS):
        col = [v[j] for v in X_raw]
        mu = sum(col) / max(n, 1)
        var = sum((c - mu) ** 2 for c in col) / max(n, 1)
        means[k] = mu
        stds[k] = max(math.sqrt(var), 1e-3)

    X_z = [[(v[j] - means[k]) / stds[k] for j, k in enumerate(FEATURE_KEYS)] for v in X_raw]
    pos_w = sum(w for y, _, w, _ in rows if y == 1)
    neg_w = sum(w for y, _, w, _ in rows if y == 0)
    tot_w = max(pos_w + neg_w, 1e-6)
    pos_rate = max(1e-3, min(1.0 - 1e-3, pos_w / tot_w))
    b = math.log(pos_rate / (1.0 - pos_rate))
    cls_pos = tot_w / (2.0 * max(pos_w, 1e-6))
    cls_neg = tot_w / (2.0 * max(neg_w, 1e-6))

    d = len(FEATURE_KEYS)
    w_vec = [0.0] * d
    order = list(range(n))
    rng = random.Random(seed)
    for ep in range(epochs):
        lr = 0.06 / (1.0 + 0.008 * ep)
        rng.shuffle(order)
        for i in order:
            y, _, sample_w, _ = rows[i]
            cw = sample_w * (cls_pos if y == 1 else cls_neg)
            xi = X_z[i]
            p = _sigmoid(b + sum(w_vec[j] * xi[j] for j in range(d)))
            err = (p - y) * cw
            b -= lr * err
            for j in range(d):
                w_vec[j] -= lr * (err * xi[j] + reg * w_vec[j])

    weights = {k: w_vec[j] for j, k in enumerate(FEATURE_KEYS)}
    return weights, means, stds, b


def _fit_stumps(rows: list[tuple[int, dict, float, bool]], medians: dict[str, float], n_trees: int = 35, lr: float = 0.08, reg_lambda: float = 5.0, seed: int = 42):
    X = [_impute_row(x, medians) for _, x, _, _ in rows]
    ys = [y for y, _, _, _ in rows]
    ws = [w for _, _, w, _ in rows]
    n = len(rows)
    pos_w = sum(ws[i] for i in range(n) if ys[i] == 1)
    tot_w = max(sum(ws), 1e-6)
    pos_rate = max(1e-3, min(1.0 - 1e-3, pos_w / tot_w))
    base = math.log(pos_rate / (1.0 - pos_rate))
    scores = [base] * n
    d = len(FEATURE_KEYS)
    rng = random.Random(seed)
    stumps = []

    for _ in range(n_trees):
        probs = [_sigmoid(s) for s in scores]
        grad = [ws[i] * (probs[i] - ys[i]) for i in range(n)]
        hess = [ws[i] * max(probs[i] * (1.0 - probs[i]), 1e-4) for i in range(n)]
        sub_idx = rng.sample(range(n), max(10, int(n * 0.8)))
        G_tot = sum(grad[i] for i in sub_idx)
        H_tot = sum(hess[i] for i in sub_idx)
        parent_sc = (G_tot * G_tot) / (H_tot + reg_lambda)

        best_gain = 1e-6
        best = None
        feat_sub = rng.sample(range(d), max(8, int(d * 0.75)))
        for j in feat_sub:
            ordered = sorted(sub_idx, key=lambda i: X[i][j])
            G_L = 0.0
            H_L = 0.0
            for pos in range(len(ordered) - 1):
                idx = ordered[pos]
                nxt = ordered[pos + 1]
                G_L += grad[idx]
                H_L += hess[idx]
                if X[idx][j] == X[nxt][j]:
                    continue
                H_R = H_tot - H_L
                if H_L < 3.5 or H_R < 3.5:
                    continue
                G_R = G_tot - G_L
                gain = 0.5 * ((G_L * G_L) / (H_L + reg_lambda) + (G_R * G_R) / (H_R + reg_lambda) - parent_sc)
                if gain > best_gain:
                    best_gain = gain
                    best = (
                        j,
                        FEATURE_KEYS[j],
                        0.5 * (X[idx][j] + X[nxt][j]),
                        -G_L / (H_L + reg_lambda),
                        -G_R / (H_R + reg_lambda),
                    )
        if best is None:
            continue
        stumps.append(best)
        feat_idx, _, thr, left_v, right_v = best
        for i in range(n):
            scores[i] += lr * (left_v if X[i][feat_idx] <= thr else right_v)
    return base, lr, stumps


def _predict_model(x: dict, weights: dict, means: dict, stds: dict, bias: float, medians: dict, stump_base: float, stump_lr: float, stumps: list):
    vec = _impute_row(x, medians)
    z_map = {k: (vec[j] - means.get(k, 0.0)) / stds.get(k, 1.0) for j, k in enumerate(FEATURE_KEYS)}

    # Linear component
    z_lr = bias
    contrib = {}
    for j, k in enumerate(FEATURE_KEYS):
        c = weights.get(k, 0.0) * z_map[k]
        z_lr += c
        contrib[k] = c
    p_lr = _sigmoid(z_lr)

    # Boosted stumps component (non-linear thresholds)
    if stumps:
        z_st = stump_base
        for feat_idx, k, thr, left_v, right_v in stumps:
            delta = stump_lr * (left_v if vec[feat_idx] <= thr else right_v)
            z_st += delta
            contrib[k] = contrib.get(k, 0.0) + delta
        p_st = _sigmoid(z_st)
        p = 0.65 * p_st + 0.35 * p_lr
    else:
        p = p_lr

    rows = [(k, contrib[k], z_map[k]) for k in FEATURE_KEYS]
    return p, rows


def _roc_auc(y_true: list[int], y_prob: list[float]) -> float:
    pairs = sorted(zip(y_prob, y_true), key=lambda t: t[0])
    n_pos = sum(y_true)
    n_neg = len(y_true) - n_pos
    if not n_pos or not n_neg:
        return 0.5
    rank_sum = 0.0
    i = 0
    while i < len(pairs):
        j = i
        while j < len(pairs) and pairs[j][0] == pairs[i][0]:
            j += 1
        avg_r = (i + 1 + j) / 2.0
        for k in range(i, j):
            if pairs[k][1] == 1:
                rank_sum += avg_r
        i = j
    return (rank_sum - n_pos * (n_pos + 1) / 2.0) / (n_pos * n_neg)


def _pr_auc(y_true: list[int], y_prob: list[float]) -> float:
    pairs = sorted(zip(y_prob, y_true), key=lambda t: -t[0])
    n_pos = sum(y_true)
    if not n_pos:
        return 0.0
    tp = fp = 0
    prev_rec = area = 0.0
    for _, y in pairs:
        if y == 1:
            tp += 1
        else:
            fp += 1
        rec = tp / n_pos
        prec = tp / (tp + fp)
        area += (rec - prev_rec) * prec
        prev_rec = rec
    return area


def _fit(rows: list[tuple[int, dict, float, bool]]):
    medians = _compute_medians(rows)
    weights, means, stds, bias = _fit_logreg(rows, medians)
    s_base, s_lr, stumps = _fit_stumps(rows, medians)
    return weights, means, stds, bias, medians, s_base, s_lr, stumps


def train() -> dict:
    """Evaluate strictly out-of-fold on human labels, then fit final ensemble."""
    rows = dataset()
    human_idx = [i for i, r in enumerate(rows) if r[3]]
    ai_rows = [r for r in rows if not r[3]]
    pos = sum(1 for y, _, _, _ in rows if y == 1)
    neg = len(rows) - pos

    if len(rows) < 6 or pos == 0 or neg == 0:
        STATE.update({"n": len(rows), "pos": pos, "neg": neg, "accuracy": None, "trained_ts": int(time.time())})
        return status()

    acc = roc = pr = f1 = p25 = None
    if len(human_idx) >= 20:
        human_rows = [rows[i] for i in human_idx]
        pos_i = [i for i, r in enumerate(human_rows) if r[0] == 1]
        neg_i = [i for i, r in enumerate(human_rows) if r[0] == 0]
        rng = random.Random(42)
        rng.shuffle(pos_i)
        rng.shuffle(neg_i)
        folds = [[] for _ in range(5)]
        for k, idx in enumerate(pos_i):
            folds[k % 5].append(idx)
        for k, idx in enumerate(neg_i):
            folds[k % 5].append(idx)

        y_eval, p_eval = [], []
        for f_k, va_idx in enumerate(folds):
            va_set = set(va_idx)
            tr_split = [human_rows[i] for i in range(len(human_rows)) if i not in va_set] + ai_rows
            if len({r[0] for r in tr_split}) < 2:
                continue
            w, mn, sd, b, med, sb, slr, st = _fit(tr_split)
            for idx in va_idx:
                y_i, x_i, _, _ = human_rows[idx]
                pr_i, _ = _predict_model(x_i, w, mn, sd, b, med, sb, slr, st)
                y_eval.append(y_i)
                p_eval.append(pr_i)

        if y_eval:
            tp = sum(1 for y, p in zip(y_eval, p_eval) if y == 1 and p >= 0.5)
            fp = sum(1 for y, p in zip(y_eval, p_eval) if y == 0 and p >= 0.5)
            fn = sum(1 for y, p in zip(y_eval, p_eval) if y == 1 and p < 0.5)
            tn = sum(1 for y, p in zip(y_eval, p_eval) if y == 0 and p < 0.5)
            acc = round((tp + tn) / len(y_eval), 3)
            prec = tp / max(tp + fp, 1)
            rec = tp / max(tp + fn, 1)
            f1 = round(2 * prec * rec / max(prec + rec, 1e-9), 3)
            roc = round(_roc_auc(y_eval, p_eval), 3)
            pr = round(_pr_auc(y_eval, p_eval), 3)
            top_k = sorted(zip(p_eval, y_eval), key=lambda t: -t[0])[:min(25, len(y_eval))]
            p25 = round(sum(y for _, y in top_k) / max(len(top_k), 1), 3)

    w, mn, sd, b, med, sb, slr, st = _fit(rows)
    # Importance combining linear weights and stump split frequency
    stump_counts = {}
    for _, k, _, lv, rv in st:
        stump_counts[k] = stump_counts.get(k, 0.0) + abs(rv - lv) * 0.4
    ranked = sorted(FEATURE_KEYS, key=lambda k: w.get(k, 0.0) + stump_counts.get(k, 0.0) * (1 if w.get(k, 0.0) >= 0 else -1), reverse=True)
    top_pos = [_label(k) for k in ranked[:5]]
    top_neg = [_label(k) for k in sorted(FEATURE_KEYS, key=lambda k: w.get(k, 0.0))[:5]]

    deal_outcomes = DB.execute("SELECT COUNT(*) FROM leads WHERE status IN ('deal', 'interested', 'replied')").fetchone()[0]
    deal_labels = DB.execute("SELECT COUNT(*) FROM picker_labels WHERE source='deal'").fetchone()[0]

    STATE.update({
        "weights": w,
        "means": mn,
        "stds": sd,
        "medians": med,
        "bias": b,
        "stumps": st,
        "stump_base": sb,
        "stump_lr": slr,
        "n": len(rows),
        "pos": pos,
        "neg": neg,
        "accuracy": acc,
        "roc_auc": roc,
        "pr_auc": pr,
        "f1": f1,
        "p25": p25,
        "trained_ts": int(time.time()),
        "top_pos": top_pos,
        "top_neg": top_neg,
        "outcomes": max(deal_outcomes, deal_labels),
        "by_claude": DB.execute("SELECT COUNT(*) FROM picker_labels WHERE source='claude'").fetchone()[0],
        "by_ai": DB.execute("SELECT COUNT(*) FROM picker_labels WHERE source='ai_guide'").fetchone()[0],
        "by_human": len(human_idx),
    })
    db.set_setting("picker_trained_ts", str(STATE["trained_ts"]))
    try:
        db.set_setting("picker_model", json.dumps(STATE))
    except Exception as e:
        print("picker model save failed:", e)
    return status()


def _load_saved() -> bool:
    """Reuse the last trained model so a fresh server doesn't spend ~5s retraining before the first page loads."""
    try:
        saved = json.loads(db.get_setting("picker_model") or "null")
    except Exception:
        return False
    if not isinstance(saved, dict) or not saved.get("weights") or not saved.get("trained_ts"):
        return False
    saved["stumps"] = [tuple(s) for s in saved.get("stumps") or []]
    STATE.update({k: v for k, v in saved.items() if k in STATE})
    return True


def ensure_trained():
    if not STATE["trained_ts"] and not _load_saved():
        train()


def _label(k: str) -> str:
    return LABELS.get(k, k)


def _dir_label(k: str, zv: float) -> str:
    if k in BINARY_FLAGS:
        return _label(k) if zv > 0 else "not " + _label(k)
    if k in NUMERIC and k in STATE["means"]:
        return ("high " if zv > 0 else "low ") + _label(k)
    return _label(k)


def status() -> dict:
    return {
        k: STATE[k]
        for k in ("n", "pos", "neg", "accuracy", "roc_auc", "pr_auc", "f1", "p25", "trained_ts", "top_pos", "top_neg")
    } | {
        "ready": bool(STATE["weights"]),
        "trust": round(_trust(), 2),
        "outcomes": STATE.get("outcomes", 0),
        "by_claude": STATE.get("by_claude", 0),
        "by_ai": STATE.get("by_ai", 0),
        "by_human": STATE.get("by_human", 0),
        "model_type": "BoostedStumps+LogReg",
    }


def _trust() -> float:
    if not STATE["weights"]:
        return 0.0
    return min(0.88, STATE["n"] / 90.0)


def _prior(g: dict) -> float:
    ccu = max(0, g.get("playing") or 0)
    visits = max(0, g.get("visits") or 0)
    if not visits:
        return 0.3
    per_m = ccu / (visits / 1e6)
    stick = max(0.0, min(1.0, math.log10(max(per_m, 1) / 300) / math.log10(60)))
    size = max(0.0, min(1.0, (math.log10(ccu + 1) - 1.7) / 2.3))
    fav = g.get("favoritedCount")
    favs = max(0.0, min(1.0, (max(0, fav) / visits) * 1000 / 30)) if fav is not None else 0.5
    upd = _days(g.get("updated") or "")
    fresh = 1.0 if (upd and upd <= 14) else 0.6 if (upd and upd <= 45) else 0.3
    return 0.45 * stick + 0.2 * size + 0.2 * favs + 0.15 * fresh


def score(g: dict) -> dict:
    x = features(g)
    prior = _prior(g)
    if STATE["weights"]:
        p, contrib = _predict_model(
            x, STATE["weights"], STATE["means"], STATE["stds"], STATE["bias"],
            STATE["medians"], STATE["stump_base"], STATE["stump_lr"], STATE["stumps"],
        )
    else:
        p, contrib = prior, []
    t = _trust()
    final = t * p + (1.0 - t) * prior
    contrib.sort(key=lambda kv: -kv[1])
    why = [_dir_label(k, zv) for k, c, zv in contrib[:3] if c > 0.07]
    against = [_dir_label(k, zv) for k, c, zv in sorted(contrib, key=lambda kv: kv[1])[:2] if c < -0.07]
    ccu = max(0, g.get("playing") or 0)
    size = max(0.15, min(1.0, (math.log10(ccu + 1) - 1.7) / 2.0))
    return {
        "ai_score": round(final * 100),
        "payout": round(final * size * 100),
        "model": round(p * 100),
        "prior": round(prior * 100),
        "why": why,
        "against": against,
    }


def _filtered_games(games: list[dict]):
    for g in games:
        uid = g.get("id")
        if not uid or db.is_dismissed(uid) or db.is_game_rejected(uid):
            continue
        if (g.get("visits") or 0) > config.MAX_VISITS:
            continue
        is_blk, _ = config.check_blocked(g.get("name", ""), g.get("description", ""))
        if is_blk:
            continue
        yield g


def picks(games: list[dict], n: int = 30, sort: str = "payout") -> list[dict]:
    ensure_trained()
    labelled = {r[0] for r in DB.execute("SELECT universe_id FROM picker_labels WHERE source NOT IN ('claude', 'ai_guide')")} | \
               {r[0] for r in DB.execute("SELECT universe_id FROM feedback")}
    out = []
    for g in _filtered_games(games):
        uid = g["id"]
        lead = db.get_lead(uid)
        if lead and lead[3] not in ("new",):
            continue
        s = score(g)
        out.append({
            "id": uid,
            "name": g.get("name"),
            "placeId": g.get("rootPlaceId"),
            "ccu": g.get("playing") or 0,
            "visits": g.get("visits") or 0,
            "creator": (g.get("creator") or {}).get("name"),
            "genre": g.get("genre_l1") or g.get("genre"),
            "queued": bool(lead),
            "labelled": uid in labelled,
            **s,
        })
    if sort == "ccu":
        out.sort(key=lambda r: (-r["ccu"], -r["ai_score"]))
    elif sort == "payout":
        out.sort(key=lambda r: (-r["payout"], -r["ccu"]))
    else:
        out.sort(key=lambda r: (-r["ai_score"], -r["ccu"]))
    return out[:n]


def next_to_label(games: list[dict]) -> dict | None:
    """Pick the unlabelled game the model is least certain about (active learning)."""
    ensure_trained()
    labelled = {r[0] for r in DB.execute("SELECT universe_id FROM picker_labels WHERE source NOT IN ('claude', 'ai_guide')")} | \
               {r[0] for r in DB.execute("SELECT universe_id FROM feedback")}
    best, best_gap = None, 99.0
    for g in _filtered_games(games):
        uid = g["id"]
        if uid in labelled:
            continue
        s = score(g)
        gap = abs(s["ai_score"] - 50)
        if gap < best_gap:
            best, best_gap = (g, s), gap
    if not best:
        return None
    g, s = best
    return {
        "id": g["id"],
        "name": g.get("name"),
        "placeId": g.get("rootPlaceId"),
        "ccu": g.get("playing") or 0,
        "visits": g.get("visits") or 0,
        "creator": (g.get("creator") or {}).get("name"),
        "genre": g.get("genre_l1") or g.get("genre"),
        "favorites": g.get("favoritedCount"),
        **s,
    }


# ---------------- Speed: remember scores ----------------
# Scoring a game runs thousands of text checks. A game's score only changes when its numbers
# change or the model retrains, so cache it on exactly those inputs.
_score_uncached = score
_SCORE_CACHE: dict = {}


def score(g: dict) -> dict:
    key = (g.get("id"), g.get("playing"), g.get("visits"), g.get("updated"), g.get("favoritedCount"),
           g.get("name"), STATE.get("trained_ts"), len(STATE.get("weights") or {}))
    hit = _SCORE_CACHE.get(key)
    if hit is None:
        if len(_SCORE_CACHE) > 20000:
            _SCORE_CACHE.clear()
        hit = _score_uncached(g)
        _SCORE_CACHE[key] = hit
    return {**hit, "why": list(hit["why"]), "against": list(hit["against"])}
