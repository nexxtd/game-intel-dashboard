"""User authentication, registration, profile management, and session tokens."""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time

import config
import db

COOKIE_NAME = "dashy_session"
SESSION_TTL_S = 30 * 86400
SHORT_SESSION_TTL_S = 86400
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

import cloud_db

# Accounts live in Turso when it's configured (survives Vercel restarts); otherwise in scout.db.
CLOUD = cloud_db.connect()
DB = CLOUD or db.DB
DB.executescript("""
CREATE TABLE IF NOT EXISTS auth_meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS users(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    email TEXT DEFAULT '',
    display_name TEXT DEFAULT '',
    password_hash TEXT NOT NULL,
    role TEXT DEFAULT 'scout',
    scout_name TEXT DEFAULT '',
    discord_tag TEXT DEFAULT '',
    bio TEXT DEFAULT '',
    created_ts INTEGER,
    last_login_ts INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username_lower ON users(LOWER(username));
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_lower ON users(LOWER(email)) WHERE email != '';
CREATE TABLE IF NOT EXISTS sessions(
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    created_ts INTEGER,
    expires_ts INTEGER
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
""")
DB.commit()


def _secret_key() -> bytes:
    """Stable signing secret persisted in settings (shared across restarts and Vercel cold containers)."""
    env_sec = (os.getenv("SESSION_SECRET") or "").strip()
    if env_sec:
        return hashlib.sha256(env_sec.encode("utf-8")).digest()
    if _SECRET_CACHE:
        return _SECRET_CACHE[0]
    if CLOUD:
        row = CLOUD.execute("SELECT value FROM auth_meta WHERE key='auth_secret'").fetchone()
        sec = row[0] if row else None
        if not sec:
            CLOUD.execute("INSERT OR IGNORE INTO auth_meta(key, value) VALUES('auth_secret', ?)",
                          (hashlib.sha256(secrets.token_bytes(32)).hexdigest(),))
            sec = CLOUD.execute("SELECT value FROM auth_meta WHERE key='auth_secret'").fetchone()[0]
        _SECRET_CACHE.append(sec.encode("utf-8"))
        return _SECRET_CACHE[0]
    sec = db.get_setting("auth_secret")
    if not sec:
        seed = os.getenv("DISCORD_TOKEN") or secrets.token_urlsafe(32)
        sec = hashlib.sha256(f"roscouts-auth:{seed}".encode("utf-8")).hexdigest()
        try:
            db.set_setting("auth_secret", sec)
        except Exception:
            pass
    return sec.encode("utf-8")


_SECRET_CACHE: list[bytes] = []
_SESSION_CACHE: dict[str, tuple[float, dict]] = {}   # cloud only: token -> (cached_at, user)


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)
    return f"pbkdf2_sha256$200000${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        alg, iters_s, salt_hex, hash_hex = str(stored).split("$", 3)
        if alg != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            bytes.fromhex(salt_hex),
            int(iters_s),
        )
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


def safe_next_url(raw: str | None) -> str:
    """Allow only safe internal redirect paths."""
    val = (raw or "").strip()
    if not val or not val.startswith("/") or val.startswith("//") or "\\" in val or "\r" in val or "\n" in val:
        return "/"
    return val


def _public_user(row) -> dict | None:
    if not row:
        return None
    if isinstance(row, dict):
        u = row
    else:
        keys = ("id", "username", "email", "display_name", "role", "scout_name", "discord_tag", "bio", "created_ts", "last_login_ts")
        u = dict(zip(keys, row))
    username = u.get("username") or ""
    display = u.get("display_name") or username
    return {
        "id": int(u["id"]),
        "username": username,
        "email": u.get("email") or "",
        "display_name": display,
        "role": u.get("role") or "scout",
        "scout_name": u.get("scout_name") or display or config.SCOUT_NAME,
        "discord_tag": u.get("discord_tag") or "",
        "bio": u.get("bio") or "",
        "created_ts": u.get("created_ts") or 0,
        "last_login_ts": u.get("last_login_ts") or 0,
    }


def _select_user_by_id(uid: int) -> dict | None:
    row = DB.execute(
        "SELECT id, username, email, display_name, role, scout_name, discord_tag, bio, created_ts, last_login_ts "
        "FROM users WHERE id=?",
        (int(uid),),
    ).fetchone()
    return _public_user(row)


def users_count() -> int:
    row = DB.execute("SELECT COUNT(*) FROM users").fetchone()
    return int(row[0]) if row else 0


def create_user(
    username: str,
    password: str,
    email: str = "",
    display_name: str = "",
    scout_name: str = "",
    discord_tag: str = "",
) -> dict:
    uname = (username or "").strip()
    if not USERNAME_RE.match(uname):
        raise ValueError("Username must be 3-32 characters (letters, numbers, ., _, -).")
    if not password or len(password) < 6:
        raise ValueError("Password must be at least 6 characters.")
    if len(password) > 128:
        raise ValueError("Password is too long.")

    clean_email = (email or "").strip().lower()
    if clean_email and not EMAIL_RE.match(clean_email):
        raise ValueError("Please enter a valid email address.")

    disp = (display_name or "").strip()[:60] or uname
    sname = (scout_name or "").strip()[:60] or disp
    dtag = (discord_tag or "").strip()[:60]
    role = "admin" if users_count() == 0 else "scout"
    now = int(time.time())
    pw_hash = hash_password(password)

    try:
        cur = DB.execute(
            "INSERT INTO users(username, email, display_name, password_hash, role, scout_name, discord_tag, bio, created_ts, last_login_ts) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (uname, clean_email, disp, pw_hash, role, sname, dtag, "", now, now),
        )
        DB.commit()
    except sqlite3.IntegrityError:
        if DB.execute("SELECT 1 FROM users WHERE LOWER(username)=LOWER(?)", (uname,)).fetchone():
            raise ValueError("That username is already taken.")
        if clean_email and DB.execute("SELECT 1 FROM users WHERE LOWER(email)=LOWER(?)", (clean_email,)).fetchone():
            raise ValueError("An account with that email already exists.")
        raise ValueError("Account could not be created.")

    return _select_user_by_id(cur.lastrowid)


def authenticate_user(identifier: str, password: str) -> dict | None:
    ident = (identifier or "").strip()
    if not ident or not password:
        return None
    row = DB.execute(
        "SELECT id, username, email, display_name, role, scout_name, discord_tag, bio, created_ts, last_login_ts, password_hash "
        "FROM users WHERE LOWER(username)=LOWER(?) OR (email != '' AND LOWER(email)=LOWER(?)) LIMIT 1",
        (ident, ident),
    ).fetchone()
    if not row:
        return None
    if not verify_password(password, row[-1]):
        return None
    now = int(time.time())
    DB.execute("UPDATE users SET last_login_ts=? WHERE id=?", (now, row[0]))
    DB.commit()
    return _public_user((*row[:-1],))


def _sign_payload(payload_b64: str) -> str:
    return hmac.new(_secret_key(), payload_b64.encode("ascii"), hashlib.sha256).hexdigest()


def create_session(user: dict, remember: bool = True) -> tuple[str, int]:
    now = int(time.time())
    ttl = SESSION_TTL_S if remember else SHORT_SESSION_TTL_S
    exp = now + ttl
    tok = secrets.token_urlsafe(24)
    DB.execute("DELETE FROM sessions WHERE expires_ts < ?", (now,))
    DB.execute("INSERT OR REPLACE INTO sessions(token, user_id, created_ts, expires_ts) VALUES(?,?,?,?)",
               (tok, int(user["id"]), now, exp))
    DB.commit()

    payload = {
        "t": tok,
        "id": int(user["id"]),
        "u": user["username"],
        "e": user.get("email") or "",
        "d": user.get("display_name") or user["username"],
        "r": user.get("role") or "scout",
        "s": user.get("scout_name") or user.get("display_name") or user["username"],
        "dt": user.get("discord_tag") or "",
        "exp": exp,
    }
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = _sign_payload(b64)
    return f"{b64}.{sig}", ttl


def verify_session_cookie(cookie_val: str | None) -> dict | None:
    if not cookie_val or "." not in cookie_val:
        return None
    try:
        b64, sig = cookie_val.rsplit(".", 1)
        expected = _sign_payload(b64)
        if not hmac.compare_digest(sig, expected):
            return None
        padded = b64 + "=" * (-len(b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        now = int(time.time())
        if int(payload.get("exp") or 0) < now:
            return None
        tok = payload.get("t") or ""
        if CLOUD:
            hit = _SESSION_CACHE.get(tok)
            if hit and time.time() - hit[0] < 60:
                return hit[1]
        row = DB.execute("SELECT user_id, expires_ts FROM sessions WHERE token=?", (tok,)).fetchone()
        if row:
            if int(row[1] or 0) < now:
                DB.execute("DELETE FROM sessions WHERE token=?", (tok,))
                DB.commit()
                return None
            u = _select_user_by_id(row[0])
            if u and CLOUD:
                _SESSION_CACHE[tok] = (time.time(), u)
            if u:
                return u
            return None
        # Without a cloud store, /tmp/scout.db on Vercel may reset on cold start; trust a valid HMAC token there.
        # With Turso the session table is durable, so a missing row really means logged out.
        if os.environ.get("VERCEL") and not CLOUD:
            return _public_user({
                "id": int(payload.get("id") or 0),
                "username": payload.get("u") or "",
                "email": payload.get("e") or "",
                "display_name": payload.get("d") or payload.get("u") or "",
                "role": payload.get("r") or "scout",
                "scout_name": payload.get("s") or payload.get("d") or "",
                "discord_tag": payload.get("dt") or "",
            })
        return None
    except Exception:
        return None


def delete_session_cookie(cookie_val: str | None) -> None:
    if not cookie_val or "." not in cookie_val:
        return
    try:
        b64, sig = cookie_val.rsplit(".", 1)
        if not hmac.compare_digest(sig, _sign_payload(b64)):
            return
        padded = b64 + "=" * (-len(b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        tok = payload.get("t")
        if tok:
            _SESSION_CACHE.pop(tok, None)
            DB.execute("DELETE FROM sessions WHERE token=?", (tok,))
            DB.commit()
    except Exception:
        pass


def update_profile(
    user_id: int,
    display_name: str | None = None,
    email: str | None = None,
    scout_name: str | None = None,
    discord_tag: str | None = None,
    bio: str | None = None,
    current_password: str | None = None,
    new_password: str | None = None,
) -> dict:
    uid = int(user_id)
    row = DB.execute("SELECT password_hash FROM users WHERE id=?", (uid,)).fetchone()
    if not row:
        raise ValueError("Account not found.")

    sets, vals = [], []
    if display_name is not None:
        disp = display_name.strip()[:60]
        if not disp:
            raise ValueError("Display name cannot be empty.")
        sets.append("display_name=?")
        vals.append(disp)
    if email is not None:
        clean_email = email.strip().lower()
        if clean_email and not EMAIL_RE.match(clean_email):
            raise ValueError("Please enter a valid email address.")
        sets.append("email=?")
        vals.append(clean_email)
    if scout_name is not None:
        sets.append("scout_name=?")
        vals.append(scout_name.strip()[:60])
    if discord_tag is not None:
        sets.append("discord_tag=?")
        vals.append(discord_tag.strip()[:60])
    if bio is not None:
        sets.append("bio=?")
        vals.append(bio.strip()[:240])
    if new_password:
        if len(new_password) < 6:
            raise ValueError("New password must be at least 6 characters.")
        if not current_password or not verify_password(current_password, row[0]):
            raise ValueError("Current password is incorrect.")
        sets.append("password_hash=?")
        vals.append(hash_password(new_password))

    if sets:
        try:
            DB.execute(f"UPDATE users SET {', '.join(sets)} WHERE id=?", (*vals, uid))
            DB.commit()
        except sqlite3.IntegrityError:
            raise ValueError("That email is already linked to another account.")
        for k in [k for k, (_, u) in _SESSION_CACHE.items() if u.get("id") == uid]:
            _SESSION_CACHE.pop(k, None)
    return _select_user_by_id(uid)

