"""Build artifacts/dashy/data.json: a read-only snapshot of Dashy's games for the artifact version of the app.

Usage: python artifacts/export_snapshot.py [path/to/scout.db]
With no path it downloads the newest scout.db from Turso (needs TURSO_* in .env).
The live site is untouched; this only reads.
"""
import json
import os
import sqlite3
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
OUT = os.path.join(ROOT, "artifacts", "dashy", "data.json")


def get_db() -> str:
    if len(sys.argv) > 1:
        return sys.argv[1]
    from dotenv import load_dotenv
    load_dotenv(os.path.join(ROOT, ".env"))
    import cloud_base
    dest = os.path.join(tempfile.gettempdir(), "dashy_snapshot.db")
    if not cloud_base.download(dest):
        dest = os.path.join(ROOT, "scout.db")
        print("Using the local scout.db instead")
    return dest


def main():
    c = sqlite3.connect(get_db())
    c.row_factory = sqlite3.Row
    now = int(time.time())
    games: dict[int, dict] = {}

    def g(uid: int) -> dict:
        return games.setdefault(int(uid), {"u": int(uid)})

    picks = json.load(open(os.path.join(ROOT, "claude_picks.json"), encoding="utf8"))
    for p in picks.get("picks", []):
        x = g(p["uid"])
        x.update(n=p.get("name"), p=p.get("place_id"), cr=p.get("creator"), ccu=p.get("ccu"), v=p.get("visits"),
                 ai=p.get("ai"), tier=p.get("tier"), partner=p.get("partner"), why=p.get("why"), concept=p.get("concept"),
                 like=p.get("like"), pick=p.get("rank"))

    wl = c.execute("""SELECT * FROM watchlist WHERE status='breakout' ORDER BY breakout_ts DESC LIMIT 200""").fetchall()
    wl += c.execute("""SELECT * FROM watchlist WHERE status='watching' ORDER BY last_ccu DESC LIMIT 250""").fetchall()
    for r in wl:
        x = g(r["universe_id"])
        x.setdefault("n", r["name"]); x.setdefault("p", r["place_id"]); x.setdefault("cr", r["creator"])
        x["ccu"] = x.get("ccu") or r["last_ccu"]; x["v"] = x.get("v") or r["last_visits"]
        x.update(peak=r["peak_ccu"], g24=round(r["growth_24h"] or 0, 3), wl=r["status"])
        if r["ai_score"] is not None:
            x.setdefault("ai", r["ai_score"])
        if r["status"] == "breakout":
            x.update(bo=r["breakout_reason"], bots=r["breakout_ts"])

    for r in c.execute("SELECT * FROM leads WHERE status != 'bad'"):
        x = g(r["universe_id"])
        x.setdefault("n", r["name"])
        x.update(lead=r["status"], score=r["score"], lts=r["updated_ts"])
        if r["notes"]:
            x["notes"] = r["notes"]

    for r in c.execute("SELECT * FROM outreach WHERE contacted_ts IS NOT NULL OR (contact IS NOT NULL AND contact != '')"):
        if int(r["universe_id"]) not in games:
            continue
        x = games[int(r["universe_id"])]
        x.update(owner=r["owner"] or "", contact=r["contact"] or "", dmAt=r["contacted_ts"], repAt=r["replied_ts"],
                 fu=r["followups"] or 0)

    for uid, x in games.items():
        r = c.execute("SELECT data_json FROM games_meta WHERE universe_id=?", (uid,)).fetchone()
        if not r:
            continue
        m = json.loads(r[0])
        cr = m.get("creator") or {}
        x.setdefault("n", m.get("name")); x["n"] = x.get("n") or m.get("name")
        x["p"] = x.get("p") or m.get("rootPlaceId")
        x["cr"] = x.get("cr") or cr.get("name")
        x.update(crt=cr.get("type"), crid=cr.get("id"), gen=m.get("genre_l1") or m.get("genre"),
                 created=(m.get("created") or "")[:10], upd=(m.get("updated") or "")[:10], fav=m.get("favoritedCount"),
                 desc=(m.get("description") or "").strip()[:220])
        x["ccu"] = x.get("ccu") or m.get("playing"); x["v"] = x.get("v") or m.get("visits")

    # 3-day CCU sparkline (12 points) for picks and breakouts
    since = now - 3 * 86400
    for uid, x in games.items():
        if not (x.get("pick") or x.get("wl") == "breakout"):
            continue
        rows = c.execute("SELECT ts, ccu FROM snapshots WHERE universe_id=? AND ts>=? ORDER BY ts", (uid, since)).fetchall()
        if len(rows) >= 3:
            step = max(1, len(rows) // 12)
            x["spark"] = [int(r[1] or 0) for r in rows[::step]][-12:]

    out = [ {k: v for k, v in x.items() if v not in (None, "", [])} for x in games.values() if x.get("n")]
    deals = [dict(r) for r in c.execute("SELECT id, game, amount, my_cut, note, ts FROM deals")]
    snap = {"generated": now, "picks_generated": picks.get("generated"), "games": out,
            "deals_seed": deals,
            "studios": [r[0] for r in c.execute("SELECT name FROM studios")]}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf8") as f:
        json.dump(snap, f, ensure_ascii=False, separators=(",", ":"))
    print(f"Wrote {len(out)} games, {os.path.getsize(OUT) // 1024} KB -> {OUT}")


if __name__ == "__main__":
    main()
