"""Poll the server's text channels; exit (printing them) when new messages mention the bot or reply to it."""
import json, os, sys, time, urllib.request
API = "https://discord.com/api/v10"; ME = "1569749094870814720"
DM = ["1573074428001259641", "1571857796822204417", "1573074431717281904"]   # DMs with the server members
ASK = ["1573287832976494642"]   # #ask-the-bot: every message gets an answer, no @mention needed
CH = DM + ASK + ["1493334705112744040", "1569080383457464472", "1569749508794093708", "1570777230043385909"]
ST = os.environ.get("WATCH_STATE", "/tmp/claude_discord_state.json")
def get(p):
    r = urllib.request.urlopen(urllib.request.Request(API + p, headers={"User-Agent": "DiscordBot (scout, 1)"}), timeout=20)
    return json.load(r)
st = json.load(open(ST)) if os.path.exists(ST) else {}
init = not st
GUILD = "1493334704554774558"
def ask_threads():
    try:
        return [x["id"] for x in get(f"/guilds/{GUILD}/threads/active")["threads"] if x.get("parent_id") in ASK]
    except Exception as e:
        print("threads err", e, file=sys.stderr); return []
end = time.time() + float(sys.argv[1] if len(sys.argv) > 1 else 1500)
while time.time() < end:
    hits = []
    th = ask_threads()
    for c in CH + th:
        try:
            q = f"?limit=50&after={st[c]}" if c in st else "?limit=1"
            msgs = get(f"/channels/{c}/messages{q}")
        except Exception as e:
            print("err", c, e, file=sys.stderr); continue
        for m in msgs:
            st[c] = str(max(int(st.get(c, 0)), int(m["id"])))
            if init or m["author"]["id"] == ME: continue
            ref = (m.get("referenced_message") or {}).get("author", {}).get("id")
            if any(u["id"] == ME for u in m.get("mentions", [])) or ref == ME or c in DM or c in ASK or c in th:
                hits.append({"channel": c, "dm": c in DM, "ask_channel": c in ASK, "thread": c in th, "id": m["id"], "author": m["author"]["username"],
                             "content": m["content"], "attachments": [a["url"] for a in m.get("attachments", [])]})
    json.dump(st, open(ST, "w")); init = False
    if hits:
        print(json.dumps(sorted(hits, key=lambda h: int(h["id"])), indent=1)); sys.exit(0)
    time.sleep(2)
print("TIMEOUT no new mentions")
