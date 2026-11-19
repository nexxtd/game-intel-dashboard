"""Hosted account store (Turso / libSQL) so logins survive Vercel restarts.

Used only for the users and sessions tables in auth.py, and only when TURSO_DATABASE_URL and
TURSO_AUTH_TOKEN are set (the Vercel Turso integration adds both). Without them the app keeps
using the local scout.db exactly as before.

Talks to Turso's HTTP API with the standard library, and behaves like a sqlite3 connection:
execute() returns a cursor with fetchone/fetchall/lastrowid/rowcount, duplicate keys raise
sqlite3.IntegrityError, and commit() is a no-op (each statement commits on the server).
"""
import base64
import json
import re
import os
import http.client
import sqlite3
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


def _arg(v):
    if v is None:
        return {"type": "null"}
    if isinstance(v, bool):
        return {"type": "integer", "value": str(int(v))}
    if isinstance(v, int):
        return {"type": "integer", "value": str(v)}
    if isinstance(v, float):
        return {"type": "float", "value": v}
    if isinstance(v, (bytes, bytearray)):
        return {"type": "blob", "base64": base64.b64encode(bytes(v)).decode()}
    return {"type": "text", "value": str(v)}


def _val(c):
    t = c.get("type")
    if t == "null":
        return None
    if t == "integer":
        return int(c["value"])
    if t == "float":
        return float(c["value"])
    if t == "blob":
        b64 = c.get("base64") or ""
        return base64.b64decode(b64 + "=" * (-len(b64) % 4))   # Turso sends base64 without padding
    return c.get("value")


class _Cursor:
    def __init__(self, rows, rowcount, lastrowid):
        self._rows, self.rowcount, self.lastrowid = rows, rowcount, lastrowid

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    def __iter__(self):
        return iter(self._rows)


class _Body:
    def __init__(self, raw: bytes):
        self._raw = raw

    def read(self, *a):
        return self._raw

    def close(self):
        pass


class TursoDB:
    def __init__(self, url: str, token: str, timeout: float = 10.0):
        url = url.strip()
        if url.startswith("libsql://"):
            url = "https://" + url[len("libsql://"):]
        self.endpoint = url.rstrip("/") + "/v2/pipeline"
        self.token = token.strip()
        self.timeout = timeout
        u = urllib.parse.urlparse(self.endpoint)
        self._host, self._port, self._path = u.hostname, u.port or 443, u.path
        self._proxied = bool(urllib.request.getproxies().get("https")) and not urllib.request.proxy_bypass(u.hostname)
        self._ctx = ssl.create_default_context()
        self._local = threading.local()

    def _post(self, body: bytes) -> dict:
        """POST on a kept-alive HTTPS connection (one per thread). A fresh connection costs a DNS lookup,
        a TCP handshake and a TLS handshake: 3-4 extra round trips on every query. Through a proxy
        (HTTPS_PROXY) fall back to urllib, which knows how to tunnel."""
        headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
        if self._proxied:
            req = urllib.request.Request(self.endpoint, data=body, method="POST", headers=headers)
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read().decode())
        for attempt in range(2):
            conn = getattr(self._local, "conn", None)
            fresh = conn is None or time.monotonic() - getattr(self._local, "used", 0) > 50
            if fresh:
                if conn is not None:
                    conn.close()
                conn = self._local.conn = http.client.HTTPSConnection(self._host, self._port, timeout=self.timeout,
                                                                      context=self._ctx)
            try:
                conn.request("POST", self._path, body=body, headers=headers)
                r = conn.getresponse()
                raw = r.read()
                self._local.used = time.monotonic()
            except (http.client.HTTPException, OSError) as e:
                conn.close()
                self._local.conn = None
                stale = isinstance(e, (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError))
                if attempt == 0 and not fresh and stale:
                    continue   # the server had closed this idle connection: retry once on a new one
                raise urllib.error.URLError(e) from None
            if r.status >= 400:
                raise urllib.error.HTTPError(self.endpoint, r.status, r.reason, r.headers, _Body(raw))
            return json.loads(raw.decode())

    def _run(self, stmts):
        body = {"requests": [{"type": "execute", "stmt": s} for s in stmts] + [{"type": "close"}]}
        try:
            data = self._post(json.dumps(body).encode())
        except urllib.error.HTTPError as e:
            hint = f" (token sent: {len(self.token)} chars, starts {self.token[:6]!r}, {self.token.count('.')} dots)"
            raise sqlite3.OperationalError(f"Turso HTTP {e.code}: {e.read()[:200]!r}{hint}") from None
        except (urllib.error.URLError, TimeoutError) as e:
            raise sqlite3.OperationalError(f"Turso unreachable: {e}") from None
        out = []
        for res in data.get("results", [])[:len(stmts)]:
            if res.get("type") == "error":
                msg = (res.get("error") or {}).get("message", "error")
                if "UNIQUE" in msg or "constraint" in msg.lower():
                    raise sqlite3.IntegrityError(msg)
                raise sqlite3.OperationalError(msg)
            out.append(res["response"]["result"])
        return out

    def execute(self, sql, params=()):
        res = self._run([{"sql": sql, "args": [_arg(p) for p in params]}])[0]
        rows = [tuple(_val(c) for c in row) for row in res.get("rows", [])]
        last = res.get("last_insert_rowid")
        return _Cursor(rows, res.get("affected_row_count", 0), int(last) if last not in (None, "") else None)

    def executescript(self, script):
        stmts = [s.strip() for s in script.split(";") if s.strip()]
        if stmts:
            self._run([{"sql": s} for s in stmts])

    def commit(self):
        pass


_CONN: dict = {}


def _clean(v: str) -> str:
    """Pasted keys often pick up invisible characters (zero-width spaces, smart quotes, line breaks)
    that break the HTTP header. URLs and tokens are plain ASCII, so keep only that."""
    out = "".join(c for c in v if 33 <= ord(c) < 127).strip("'\"")
    # Pasted the whole .env line, quotes, "Bearer ..." or extra text? Pull out the real value
    m = re.search(r"eyJ[\w-]+\.[\w-]+\.[\w-]+", out) or re.search(r"(?:libsql|https)://[\w.-]+", out)
    if m:
        out = m.group(0)
    if out != v.strip():
        print(f"cloud_db: removed {len(v) - len(out)} stray characters from a Turso setting")
    return out


def connect():
    """TursoDB when configured, else None (caller falls back to the local database)."""
    url = _clean(os.getenv("TURSO_DATABASE_URL") or os.getenv("LIBSQL_URL") or "")
    token = _clean(os.getenv("TURSO_AUTH_TOKEN") or os.getenv("LIBSQL_AUTH_TOKEN") or "")
    if url and token:
        key = (url, token)
        if key not in _CONN:
            _CONN.clear()
            _CONN[key] = TursoDB(url, token)
        return _CONN[key]
    return None


def stmt(sql: str, params=()) -> dict:
    """One statement for TursoDB._run (a whole batch goes in one HTTP round trip)."""
    return {"sql": sql, "args": [_arg(p) for p in params]}


def rows_of(result: dict) -> list[tuple]:
    return [tuple(_val(c) for c in row) for row in result.get("rows", [])]
