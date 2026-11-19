import json, sys, urllib.request
ch, mid, text = sys.argv[1], sys.argv[2], sys.stdin.read().strip()
for i in range(0, len(text), 1900):
    body = {"content": text[i:i+1900], "allowed_mentions": {"parse": []}}
    if i == 0: body["message_reference"] = {"message_id": mid}
    req = urllib.request.Request(f"https://discord.com/api/v10/channels/{ch}/messages", json.dumps(body).encode(),
          {"Content-Type": "application/json", "User-Agent": "DiscordBot (scout, 1)"})
    print(urllib.request.urlopen(req, timeout=20).status)
