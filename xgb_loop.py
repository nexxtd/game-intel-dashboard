"""One round of the XGBoost loop (run by Claude on a schedule, or by hand anywhere with Turso access).

    python xgb_loop.py                 download the newest data from Turso, tune, test, publish, save a copy
    python xgb_loop.py --always        train even when no new games were graded since the last run
    python xgb_loop.py config          show the training settings
    python xgb_loop.py config '<json>' change them, e.g. '{"grid": {"max_depth": [3, 4, 5]}, "notes": "why"}'
    python xgb_loop.py history         the last runs

Each run prints a JSON summary for whoever runs the loop to read: scores, which settings won and whether
they sit at the edge of the grid (then widen it), feature importance and unused features (candidates to
drop), the run history. The model goes live through Turso (the site re-checks every 10 minutes) and a copy
is written to models/ (xgb_model.json, xgb_runs.md) so it can be committed and pushed.
"""
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
MODELS_DIR = os.path.join(HERE, "models")


def _load_env():
    try:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(HERE, ".env"))
    except Exception:
        pass


def _use_turso_copy() -> str:
    """Download scout.db from Turso and point db.py at it (must run before anything imports db)."""
    import cloud_base
    if not cloud_base.enabled():
        sys.exit("Turso isn't configured here: set TURSO_DATABASE_URL and TURSO_AUTH_TOKEN.")
    path = os.path.join(tempfile.gettempdir(), "xgb_loop", "scout.db")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if not cloud_base.download(path):
        sys.exit("Couldn't download scout.db from Turso.")
    os.environ["SCOUT_DB_PATH"] = path
    return path


def _save_copy(xp, summary: dict) -> None:
    os.makedirs(MODELS_DIR, exist_ok=True)
    m = xp.model() or {}
    with open(os.path.join(MODELS_DIR, "xgb_model.json"), "w", encoding="utf-8") as f:
        json.dump({k: v for k, v in m.items() if k != "_c"}, f, separators=(",", ":"))
    lines = ["# XGBoost runs (newest first)", "",
             "| When (UTC) | By | Graded | XGBoost | Current picker | Live | Winner | Settings |",
             "|---|---|---|---|---|---|---|---|"]
    for r in xp.runs(50):
        lines.append(f"| {time.strftime('%Y-%m-%d %H:%M', time.gmtime(r['ts']))} | {r.get('by')} | {r.get('human')} "
                     f"| {r.get('roc_auc')} | {r.get('base_roc_auc')} | {'on' if r.get('active') else 'off'} "
                     f"| {r.get('winner')} | `{json.dumps(r.get('settings'))}` |")
    cfg = xp.config()
    lines += ["", "## Current training settings", "", "```json", json.dumps(cfg, indent=2), "```"]
    with open(os.path.join(MODELS_DIR, "xgb_runs.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def main(argv: list[str]) -> None:
    _load_env()
    cmd = argv[0] if argv and not argv[0].startswith("--") else "run"
    if cmd == "run":
        _use_turso_copy()
    import xgb_picker as xp
    if cmd == "config":
        if len(argv) > 1:
            print(json.dumps(xp.set_config(json.loads(argv[1])), indent=2))
        else:
            print(json.dumps(xp.config(), indent=2))
        return
    if cmd == "history":
        print(json.dumps(xp.runs(15), indent=2))
        return
    if not xp.available():
        sys.exit("Install it first: pip install xgboost")
    import picker
    rows = picker.dataset()
    human = sum(1 for r in rows if r[3])
    last = (xp.runs(1) or [{}])[0]
    cfg_ts_changed = (xp.config().get("notes") or "") != (last.get("config_notes") or "")
    if "--always" not in argv and last.get("human") == human and not cfg_ts_changed \
            and time.time() - last.get("ts", 0) < 7 * 86400:
        print(json.dumps({"skipped": True, "reason": f"no new graded games since the last run ({human})",
                          "last_run": last, "history": xp.runs(5)}, indent=2))
        return
    summary = xp.train(by="claude-loop")
    if summary.get("ok"):
        _save_copy(xp, summary)
    summary["history"] = [{k: r.get(k) for k in ("ts", "by", "human", "roc_auc", "base_roc_auc", "active", "winner")}
                          for r in xp.runs(8)]
    summary["config"] = xp.config()
    print(json.dumps(summary, indent=2, default=str))


if __name__ == "__main__":
    main(sys.argv[1:])
