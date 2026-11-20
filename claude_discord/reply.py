"""Post a reply. In #ask-the-bot a top-level message gets its own thread (named after the question) and the
answer goes inside it; inside a thread, DMs and other channels it just replies."""
import json, sys, urllib.request
API = "https://discord.com/api/v10"; ASK = "1573287832976494642"
H = {"Content-Type": "application/json", "User-Agent": "DiscordBot (scout, 1)"}
def call(path, body=None):
    req = urllib.request.Request(API + path, json.dumps(body).encode() if body is not None else None, H)
    return json.load(urllib.request.urlopen(req, timeout=20))
ch, mid, text = sys.argv[1], sys.argv[2], sys.stdin.read().strip()
target, ref = ch, True
if ch == ASK:
    try:
        q = (call(f"/channels/{ch}/messages/{mid}", None) if False else json.load(urllib.request.urlopen(
            urllib.request.Request(f"{API}/channels/{ch}/messages/{mid}", headers=H), timeout=20)))
        name = " ".join((q.get("content") or "question").split())[:90] or "question"
        target = call(f"/channels/{ch}/messages/{mid}/threads", {"name": name, "auto_archive_duration": 1440})["id"]
        ref = False
    except Exception as e:
        print("thread failed, replying in channel:", e, file=sys.stderr)
for i in range(0, len(text), 1900):
    body = {"content": text[i:i+1900], "allowed_mentions": {"parse": []}}
    if i == 0 and ref: body["message_reference"] = {"message_id": mid}
    print(call(f"/channels/{target}/messages", body).get("id"))
