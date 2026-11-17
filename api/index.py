"""Vercel serverless entrypoint delegating all HTTP traffic to web.py's aiohttp app."""
import asyncio
import http.client
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

# Mark Vercel environment before importing db/web so writable paths use /tmp.
os.environ.setdefault("VERCEL", "1")

import web as web_app

_LOCK = threading.Lock()
_PORT = None
_HOP_BY_HOP = frozenset({"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers", "transfer-encoding", "upgrade"})


def _ensure_backend_port() -> int:
    global _PORT
    if _PORT is not None:
        return _PORT
    with _LOCK:
        if _PORT is not None:
            return _PORT
        ready = threading.Event()
        holder: dict = {}

        def _worker():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

            async def _start():
                app = web_app.create_app()
                runner = web_app.web.AppRunner(app)
                await runner.setup()
                site = web_app.web.TCPSite(runner, "127.0.0.1", 0)
                await site.start()
                sockets = getattr(site, "_server", None) and site._server.sockets
                if not sockets:
                    raise RuntimeError("Failed to bind local aiohttp backend socket")
                holder["port"] = sockets[0].getsockname()[1]

            try:
                loop.run_until_complete(_start())
            except Exception as exc:
                holder["err"] = exc
            finally:
                ready.set()
            if "port" in holder:
                loop.run_forever()

        t = threading.Thread(target=_worker, name="vercel-aiohttp-bridge", daemon=True)
        t.start()
        ready.wait(timeout=20)
        if "err" in holder:
            raise holder["err"]
        if "port" not in holder:
            raise TimeoutError("Timed out starting aiohttp backend")
        _PORT = int(holder["port"])
        return _PORT


class handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _proxy(self):
        port = _ensure_backend_port()
        length = int(self.headers.get("Content-Length") or 0)
        req_body = self.rfile.read(length) if length > 0 else None

        fwd_headers = {}
        for k, v in self.headers.items():
            kl = k.lower()
            if kl in _HOP_BY_HOP or kl in ("host", "content-length", "accept-encoding"):
                continue
            fwd_headers[k] = v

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
