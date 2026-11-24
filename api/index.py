"""Vercel serverless entrypoint delegating all HTTP traffic to web.py's aiohttp app.

Fast-paths Discord interactions (/api/discord/interactions) so PINGs and cold-start
defers respond in milliseconds even while scout.db is still downloading from Turso.
"""
import asyncio
import http.client
import json
import os
import sys
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

# Mark Vercel environment before importing db/web so writable paths use /tmp.
os.environ.setdefault("VERCEL", "1")

DEFAULT_DISCORD_PUBLIC_KEY = "04a879a952883d8d858fffd7b73058c821d3149daa6c9a3c62b845aaa16d0beb"
EPHEMERAL_CMDS = frozenset({"leads", "script", "teach", "delete_deal", "dmmessage", "dmhistory", "analytics", "sendgame"})

_LOCK = threading.Lock()
_READY = threading.Event()
_HOLDER: dict = {}
_STARTED = False
_HOP_BY_HOP = frozenset({"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers", "transfer-encoding", "upgrade"})


def _start_backend() -> None:
    global _STARTED
    if _STARTED:
        return
    with _LOCK:
        if _STARTED:
            return
        _STARTED = True

        def _worker():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

            async def _start():
                import web as web_app
                app = web_app.create_app()
                runner = web_app.web.AppRunner(app)
                await runner.setup()
                site = web_app.web.TCPSite(runner, "127.0.0.1", 0)
                await site.start()
                sockets = getattr(site, "_server", None) and site._server.sockets
                if not sockets:
                    raise RuntimeError("Failed to bind local aiohttp backend socket")
                _HOLDER["port"] = int(sockets[0].getsockname()[1])

            try:
                loop.run_until_complete(_start())
            except Exception as exc:
                _HOLDER["err"] = exc
            finally:
                _READY.set()
            if "port" in _HOLDER:
                loop.run_forever()

        threading.Thread(target=_worker, name="vercel-aiohttp-bridge", daemon=True).start()


# Start warming the backend in the background immediately on container boot.
_start_backend()


def _ensure_backend_port(timeout: float = 45.0) -> int:
    _start_backend()
    _READY.wait(timeout=timeout)
    if "err" in _HOLDER:
        raise _HOLDER["err"]
    if "port" not in _HOLDER:
        raise TimeoutError("Timed out starting aiohttp backend")
    return _HOLDER["port"]


def _verify_discord(body: bytes, sig: str, ts: str) -> bool:
    key = (os.getenv("DISCORD_PUBLIC_KEY") or DEFAULT_DISCORD_PUBLIC_KEY).strip()
    if not (key and sig and ts):
        return False
    try:
        from nacl.signing import VerifyKey
        VerifyKey(bytes.fromhex(key)).verify(ts.encode() + body, bytes.fromhex(sig))
        return True
    except Exception:
        return False


def _is_thread_payload(payload: dict) -> bool:
    return (payload.get("channel") or {}).get("type") in (10, 11, 12)


_AGENCY_MODAL_SPECS = {
    "apply": (
        "📝 Scout Application",
        "Roblox & Scouting Experience",
        "Your Roblox username, past scouting/dev outreach experience, or tools used...",
        "Why Join & Daily Availability",
        "How many hours/DMs can you do daily, and why our agency?",
    ),
    "deal": (
        "🎮 Submit a Game / Deal",
        "Roblox Game Link",
        "https://www.roblox.com/games/...",
        "CCU, Visits & Owner Goal",
        "Current CCU, visits, D1/ARPDAU (if known), and Sell / Growth Partner / Funding",
    ),
    "studio": (
        "🏢 Studio Partnership Inquiry",
        "Studio Name & Portfolio",
        "Studio name, group link, website, or notable games...",
        "Deal Criteria, Budget & Commission",
        "Min CCU/visits/retention you buy or invest in, typical check size, finder fee...",
    ),
    "question": (
        "❓ Scout & General Question",
        "Topic (Scouting / Training / Marketing)",
        "e.g. Scouting rules, Training, Marketing, Payouts, General...",
        "Your Question",
        "Write your question clearly so we can help fast...",
    ),
    "tech": (
        "⚙️ Dashy & Tech Support",
        "Issue Summary",
        "Dashy Login / Discord Link / Alerts / Bug / Invite Code...",
        "Details or Screenshot Notes",
        "Describe what happened, error messages, or your Dashy username...",
    ),
    "report": (
        "🚨 Report a Bad Scout",
        "Scout Username / Discord Tag",
        "Who are you reporting?",
        "What Happened & Proof / Context",
        "Describe the issue (spamming devs, stealing leads, faking stats, leaking)...",
    ),
}


def _cold_callback_body(payload: dict) -> dict | None:
    t = payload.get("type")
    data = payload.get("data") or {}
    cid = data.get("custom_id", "")
    if t == 2:
        name = data.get("name")
        if name in EPHEMERAL_CMDS or (name == "ask" and not _is_thread_payload(payload)):
            return {"type": 5, "data": {"flags": 64}}
        return {"type": 5}
    if t == 3:
        if cid.startswith("agency:ticket:open:"):
            kind = cid.split(":", 3)[3]
            spec = _AGENCY_MODAL_SPECS.get(kind) or _AGENCY_MODAL_SPECS["question"]
            return {
                "type": 9,
                "data": {
                    "custom_id": f"agency:ticket:modal:{kind}",
                    "title": spec[0][:45],
                    "components": [
                        {
                            "type": 1,
                            "components": [{
                                "type": 4,
                                "custom_id": "field1",
                                "label": spec[1][:45],
                                "style": 1,
                                "placeholder": spec[2][:100],
                                "required": True,
                            }],
                        },
                        {
                            "type": 1,
                            "components": [{
                                "type": 4,
                                "custom_id": "field2",
                                "label": spec[3][:45],
                                "style": 2,
                                "placeholder": spec[4][:100],
                                "required": True,
                            }],
                        },
                    ],
                },
            }
        if cid == "agency:ticket:reply":
            return {
                "type": 9,
                "data": {
                    "custom_id": "agency:ticket:reply_modal",
                    "title": "💬 Add Details to Ticket",
                    "components": [{
                        "type": 1,
                        "components": [{
                            "type": 4,
                            "custom_id": "reply",
                            "label": "Additional details or message",
                            "style": 2,
                            "placeholder": "Type your update, links, or reply here...",
                            "required": True,
                        }],
                    }],
                },
            }
        if cid.startswith(("agency:ticket:claim", "agency:ticket:ping:", "agency:ticket:close")):
            return {"type": 5}
        if cid == "dashy:ticket:open":
            return {
                "type": 9,
                "data": {
                    "custom_id": "dashy:ticket:modal",
                    "title": "Open a Support Ticket",
                    "components": [{
                        "type": 1,
                        "components": [{
                            "type": 4,
                            "custom_id": "question",
                            "label": "How can we help you?",
                            "style": 2,
                            "placeholder": "e.g. How do I link my Discord? / I need an invite code / How do I use Scout Now?",
                            "required": True,
                        }],
                    }],
                },
            }
        if cid == "dashy:ticket:reply":
            return {
                "type": 9,
                "data": {
                    "custom_id": "dashy:ticket:reply_modal",
                    "title": "Reply to Support Ticket",
                    "components": [{
                        "type": 1,
                        "components": [{
                            "type": 4,
                            "custom_id": "question",
                            "label": "Your message or question",
                            "style": 2,
                            "placeholder": "Type your reply or question here...",
                            "required": True,
                        }],
                    }],
                },
            }
        if cid == "dashy:ask:open":
            return {
                "type": 9,
                "data": {
                    "custom_id": "dashy:ask:modal",
                    "title": "Ask the Gemini AI Scout",
                    "components": [{
                        "type": 1,
                        "components": [{
                            "type": 4,
                            "custom_id": "question",
                            "label": "Question or Roblox game link",
                            "style": 2,
                            "placeholder": "Paste a Roblox game link or ask anything...",
                            "required": True,
                        }],
                    }],
                },
            }
        if cid == "dashy:link:connect":
            return {
                "type": 9,
                "data": {
                    "custom_id": "dashy:link:code",
                    "title": "Connect your Dashy account",
                    "components": [{
                        "type": 1,
                        "components": [{
                            "type": 4,
                            "custom_id": "code",
                            "label": "Link code from the website",
                            "style": 1,
                            "placeholder": "e.g. K7MX2Q",
                            "min_length": 6,
                            "max_length": 8,
                            "required": True,
                        }],
                    }],
                },
            }
        if cid.startswith("lead:bad:"):
            uid = cid.split(":")[2]
            return {
                "type": 9,
                "data": {
                    "custom_id": f"badmodal:{uid}",
                    "title": "Why is it bad? (teaches the AI)",
                    "components": [{
                        "type": 1,
                        "components": [{
                            "type": 4,
                            "custom_id": "reason",
                            "label": "Reason (e.g. clone, dead, IP risk)",
                            "style": 1,
                            "placeholder": "clone of Grow a Garden / stolen assets / dead ratio...",
                            "required": True,
                        }],
                    }],
                },
            }
        if cid.startswith(("lead:skip:", "lead:remove:", "dm:again:")):
            return {"type": 6}
        if cid.startswith("lead:replied:"):
            return {"type": 5}
        return {"type": 5, "data": {"flags": 64}}
    if t == 5:
        if cid in ("dashy:ask:modal", "dashy:ticket:reply_modal", "agency:ticket:reply_modal") and _is_thread_payload(payload):
            return {"type": 5}
        if cid.startswith("agency:ticket:modal:"):
            return {"type": 5, "data": {"flags": 64}}
        return {"type": 5, "data": {"flags": 64}}
    return None


def _send_discord_callback(payload: dict, body: dict) -> bool:
    url = f"https://discord.com/api/v10/interactions/{payload['id']}/{payload['token']}/callback"
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "User-Agent": "DiscordBot (https://game-intel-dashboard.vercel.app, 1.0)",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=4) as r:
            return r.status < 300
    except Exception as e:
        print("cold callback failed:", repr(e))
        return False


class handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _send_json(self, status: int, data: dict):
        raw = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _proxy(self, req_body: bytes | None = None, extra_headers: dict | None = None):
        port = _ensure_backend_port()
        if req_body is None:
            length = int(self.headers.get("Content-Length") or 0)
            req_body = self.rfile.read(length) if length > 0 else None

        fwd_headers = {}
        for k, v in self.headers.items():
            kl = k.lower()
            if kl in _HOP_BY_HOP or kl in ("host", "content-length", "accept-encoding"):
                continue
            fwd_headers[k] = v
        if extra_headers:
            fwd_headers.update(extra_headers)

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=55)
        try:
            conn.request(self.command, self.path, body=req_body, headers=fwd_headers)
            resp = conn.getresponse()
            resp_body = b"" if self.command == "HEAD" else resp.read()
            self.send_response(resp.status)
            for k, v in resp.headers.items():
                kl = k.lower()
                if kl in _HOP_BY_HOP or kl == "content-length":
                    continue
                self.send_header(k, v)
            if resp.status not in (204, 304) and self.command != "HEAD":
                self.send_header("Content-Length", str(len(resp_body)))
            self.end_headers()
            if resp_body and resp.status not in (204, 304) and self.command != "HEAD":
                self.wfile.write(resp_body)
        finally:
            conn.close()

    def do_GET(self):
        self._proxy()

    def do_POST(self):
        if self.path.split("?", 1)[0] == "/api/discord/interactions":
            length = int(self.headers.get("Content-Length") or 0)
            req_body = self.rfile.read(length) if length > 0 else b""
            if not _verify_discord(
                req_body,
                self.headers.get("X-Signature-Ed25519", ""),
                self.headers.get("X-Signature-Timestamp", ""),
            ):
                self.send_response(401)
                self.end_headers()
                self.wfile.write(b"invalid request signature")
                return
            payload = json.loads(req_body)
            if payload.get("type") == 1:
                self._send_json(200, {"type": 1})
                return
            _start_backend()
            extra = {}
            if not _READY.wait(timeout=1.2):
                cb = _cold_callback_body(payload)
                if cb and _send_discord_callback(payload, cb):
                    if cb.get("type") == 9:
                        self.send_response(202)
                        self.end_headers()
                        return
                    extra["X-Discord-Predeferred"] = str(cb.get("type", 5))
            self._proxy(req_body=req_body, extra_headers=extra)
            return
        self._proxy()

    def do_PUT(self):
        self._proxy()

    def do_PATCH(self):
        self._proxy()

    def do_DELETE(self):
        self._proxy()

    def do_OPTIONS(self):
        self._proxy()

    def do_HEAD(self):
        self._proxy()
