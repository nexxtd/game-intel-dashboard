"""Accounts: sign-up with an invite code, password sign-in, profiles and session cookies.

Where accounts live: in Turso when TURSO_DATABASE_URL / TURSO_AUTH_TOKEN are set, so every copy of
the site (Vercel runs many, plus the PC) sees the same people and a username can only be taken
once. Without Turso they live in the local scout.db.

Sessions are signed cookies (HMAC), not database rows, so any copy can check them without a
database round trip. Changing your password signs out your other sessions.

Admins: detrix and nexxt keep their old ids (1001/1002) so games they already claimed stay theirs.
Set their passwords on the PC:   .venv/Scripts/python.exe auth.py set-admin detrix
Set the sign-up invite code:     .venv/Scripts/python.exe auth.py invite <code>   (or from Settings)
Pull a game off the home page:   .venv/Scripts/python.exe auth.py showcase-hide <roblox link or id>
  (undo: showcase-show <id>, list: showcase-hidden)
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time

import cloud_db
import config
import db

COOKIE_NAME = "dashy_session"
SESSION_TTL_S = 30 * 86400
SHORT_SESSION_TTL_S = 86400
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PBKDF2_ITERS = 200_000

# The two admins, with their ids from before accounts existed
ADMINS = {"detrix": 1001, "nexxt": 1002}
TOS_VERSION = "2026-11-25"   # added click & page activity logging
_TOS_CACHE: dict[int, tuple[float, dict]] = {}

_USER_COLS = ("id", "username", "email", "display_name", "role", "scout_name", "discord_tag", "bio",
              "created_ts", "last_login_ts", "pw_changed_ts", "disabled")
_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS users(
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
        last_login_ts INTEGER,
        pw_changed_ts INTEGER DEFAULT 0,
        disabled INTEGER DEFAULT 0)""",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username_lower ON users(LOWER(username))",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_lower ON users(LOWER(email)) WHERE email != ''",
    "CREATE TABLE IF NOT EXISTS app_kv(key TEXT PRIMARY KEY, value TEXT)",
]

# Local tables (always created: the local fallback, and older copies of scout.db)
for _sql in _SCHEMA:
    db.DB.execute(_sql)
for _col in ("pw_changed_ts INTEGER DEFAULT 0", "disabled INTEGER DEFAULT 0"):
    try:
        db.DB.execute(f"ALTER TABLE users ADD COLUMN {_col}")
    except Exception:
        pass
db.DB.commit()

_ready = {"turso": False}


class _LocalAccounts:
    """The local connection, used safely from worker threads: run the statement AND read its rows
    while holding the connection lock. (Two threads running the same SQL on one connection share a
    cached statement, and one of them would read back nothing.)"""

    def execute(self, sql, params=()):
        D = db.DB
        with D._lock:
            cur = D.execute(sql, params)
            rows = cur.fetchall() if cur.description else []
            return cloud_db._Cursor(rows, cur.rowcount, cur.lastrowid)

    def commit(self):
        db.DB.commit()


_LOCAL = _LocalAccounts()


def _udb():
    """Where accounts live: Turso if configured, else the local database."""
    t = cloud_db.connect()
    if t is None:
        return _LOCAL
    if not _ready["turso"]:
        t._run([{"sql": s} for s in _SCHEMA])
        _ready["turso"] = True
    return t


def shared_accounts() -> bool:
    return cloud_db.connect() is not None


# ---------------- small key/value store (secret, invite code) ----------------
def _kv_get(key: str) -> str | None:
    row = _udb().execute("SELECT value FROM app_kv WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def _kv_set(key: str, value: str) -> None:
    _udb().execute("INSERT INTO app_kv(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (key, value))


_SECRET: dict = {}


def _secret_key() -> bytes:
    """Cookie signing key. Must be the same on every copy of the site, so it comes from SESSION_SECRET,
    else it is created once and kept in the account store."""
    if "k" in _SECRET:
        return _SECRET["k"]
    env_sec = (os.getenv("SESSION_SECRET") or "").strip()
    if env_sec:
        key = hashlib.sha256(env_sec.encode("utf-8")).digest()
    else:
        U = _udb()
        U.execute("INSERT OR IGNORE INTO app_kv(key, value) VALUES('auth_secret', ?)", (secrets.token_hex(32),))
        key = hashlib.sha256(("roscouts-auth:" + _kv_get("auth_secret")).encode("utf-8")).digest()
    _SECRET["k"] = key
    return key


# Sign-up without an invite code. Set INVITE_REQUIRED=1 (env) to need the admin's code again.
INVITE_REQUIRED = os.getenv("INVITE_REQUIRED", "0").strip() == "1"


def get_invite_code() -> str:
    return (_kv_get("invite_code") or os.getenv("INVITE_CODE") or "").strip()


def set_invite_code(code: str) -> str:
    code = (code or "").strip()
    if code and not re.fullmatch(r"[A-Za-z0-9_-]{6,64}", code):
        raise ValueError("Invite code: 6-64 letters, numbers, - or _.")
    _kv_set("invite_code", code)
    return code


# ---------------- passwords ----------------
def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERS)
    return f"pbkdf2_sha256${PBKDF2_ITERS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        alg, iters_s, salt_hex, hash_hex = str(stored).split("$", 3)
        if alg != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iters_s))
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


# A fixed hash to compare against when the username doesn't exist, so a wrong username takes as
# long as a wrong password (no way to probe which usernames exist).
_DUMMY: dict = {}


def _dummy_hash() -> str:
    if "h" not in _DUMMY:
        _DUMMY["h"] = hash_password(secrets.token_hex(8))
    return _DUMMY["h"]


def _check_password(password: str) -> str | None:
    if not password or len(password) < 6:
        return "Password must be at least 6 characters."
    if len(password) > 128:
        return "Password is too long."
    return None


def safe_next_url(raw: str | None) -> str:
    """Allow only safe internal redirect paths."""
    val = (raw or "").strip()
    if not val or not val.startswith("/") or val.startswith("//") or "\\" in val or "\r" in val or "\n" in val:
        return "/"
    return val


def _public_user(row) -> dict | None:
    if not row:
        return None
    u = row if isinstance(row, dict) else dict(zip(_USER_COLS, row))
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


# ---------------- user lookups (cached: checked on every request) ----------------
_USER_CACHE: dict[int, tuple[float, tuple | None]] = {}
_USER_TTL_S = 60
_cache_lock = threading.Lock()


def _load_user_row(uid: int) -> tuple | None:
    return _udb().execute(f"SELECT {', '.join(_USER_COLS)} FROM users WHERE id=?", (int(uid),)).fetchone()


def _user_row_cached(uid: int) -> tuple | None:
    now = time.monotonic()
    hit = _USER_CACHE.get(uid)
    if hit and hit[0] > now:
        return hit[1]
    row = _load_user_row(uid)
    with _cache_lock:
        if len(_USER_CACHE) > 5000:
            _USER_CACHE.clear()
        _USER_CACHE[uid] = (now + _USER_TTL_S, row)
    return row


def _forget_user(uid: int) -> None:
    _USER_CACHE.pop(int(uid), None)


def _select_user_by_id(uid: int) -> dict | None:
    return _public_user(_load_user_row(uid))


def users_count() -> int:
    row = _udb().execute("SELECT COUNT(*) FROM users").fetchone()
    return int(row[0]) if row else 0


def get_tos_status(user_id: int) -> dict:
    uid = int(user_id)
    now = time.monotonic()
    hit = _TOS_CACHE.get(uid)
    if hit and hit[0] > now:
        return hit[1]
    raw = _kv_get(f"tos_accepted:{uid}")
    res = {"accepted": False, "ts": 0, "version": ""}
    if raw:
        try:
            d = json.loads(raw)
            if isinstance(d, dict) and d.get("version") == TOS_VERSION:
                res = {"accepted": True, "ts": int(d.get("ts") or 0), "version": TOS_VERSION}
        except Exception:
            pass
    _TOS_CACHE[uid] = (now + 60.0, res)
    return res


def accept_tos(user_id: int) -> dict:
    uid = int(user_id)
    now_ts = int(time.time())
    payload = {"accepted": True, "ts": now_ts, "version": TOS_VERSION}
    _kv_set(f"tos_accepted:{uid}", json.dumps(payload))
    _TOS_CACHE[uid] = (time.monotonic() + 60.0, payload)
    return payload


def all_tos_statuses() -> dict[int, dict]:
    out: dict[int, dict] = {}
    try:
        rows = _udb().execute("SELECT key, value FROM app_kv WHERE key LIKE 'tos_accepted:%'").fetchall()
        for k, v in rows:
            try:
                uid = int(str(k).split(":", 1)[1])
                d = json.loads(v or "{}")
                out[uid] = {
                    "accepted": bool(d.get("version") == TOS_VERSION),
                    "ts": int(d.get("ts") or 0),
                    "version": str(d.get("version") or ""),
                }
            except Exception:
                pass
    except Exception:
        pass
    return out


def list_users() -> list[dict]:
    rows = _udb().execute(f"SELECT {', '.join(_USER_COLS)} FROM users ORDER BY id").fetchall()
    tos_map = all_tos_statuses()
    out = []
    for r in rows:
        u = _public_user(r)
        u["disabled"] = bool(dict(zip(_USER_COLS, r)).get("disabled"))
        st = tos_map.get(u["id"]) or {"accepted": False, "ts": 0, "version": ""}
        u["tos_accepted"] = st["accepted"]
        u["tos_ts"] = st["ts"]
        out.append(u)
    return out


# ---------------- sign-up / sign-in ----------------
def create_user(username: str, password: str, invite_code: str = "", email: str = "", display_name: str = "",
                scout_name: str = "", discord_tag: str = "", accept_tos_flag: bool = False) -> dict:
    if not accept_tos_flag:
        raise ValueError("You must read and accept the Terms of Service to create an account.")
    if INVITE_REQUIRED:
        expected = get_invite_code()
        if not expected:
            raise ValueError("Sign-up is closed right now. Ask an admin for an invite.")
        if not hmac.compare_digest((invite_code or "").strip().encode(), expected.encode()):
            raise ValueError("That invite code isn't right. Ask an admin for the current one.")
    uname = (username or "").strip()
    if not USERNAME_RE.match(uname):
        raise ValueError("Username must be 3-32 characters (letters, numbers, ., _, -).")
    if uname.lower() in ADMINS:
        raise ValueError("That username is taken.")
    bad = _check_password(password)
    if bad:
        raise ValueError(bad)
    clean_email = (email or "").strip().lower()
    if clean_email and not EMAIL_RE.match(clean_email):
        raise ValueError("Please enter a valid email address.")
    disp = (display_name or "").strip()[:60] or uname
    now = int(time.time())
    U = _udb()
    try:
        cur = U.execute(
            "INSERT INTO users(username, email, display_name, password_hash, role, scout_name, discord_tag, bio, "
            "created_ts, last_login_ts, pw_changed_ts, disabled) VALUES(?,?,?,?,?,?,?,?,?,?,?,0)",
            (uname, clean_email, disp, hash_password(password), "scout", (scout_name or "").strip()[:60] or disp,
             (discord_tag or "").strip()[:60], "", now, now, 0),
        )
        U.commit()
    except sqlite3.IntegrityError:
        if U.execute("SELECT 1 FROM users WHERE LOWER(username)=LOWER(?)", (uname,)).fetchone():
            raise ValueError("That username is taken.")
        if clean_email and U.execute("SELECT 1 FROM users WHERE LOWER(email)=LOWER(?)", (clean_email,)).fetchone():
            raise ValueError("An account with that email already exists.")
        raise ValueError("Account could not be created.")
    uid = cur.lastrowid or U.execute("SELECT id FROM users WHERE LOWER(username)=LOWER(?)", (uname,)).fetchone()[0]
    try:
        accept_tos(uid)
    except Exception:
        pass
    user = _select_user_by_id(uid)
    if user:
        user["tos_accepted"] = True
        user["tos_ts"] = now
    return user


def authenticate_user(identifier: str, password: str) -> dict | None:
    ident = (identifier or "").strip()
    if not ident or not password or len(password) > 128:
        return None
    U = _udb()
    row = U.execute(
        f"SELECT {', '.join(_USER_COLS)}, password_hash FROM users "
        "WHERE LOWER(username)=LOWER(?) OR (email != '' AND LOWER(email)=LOWER(?)) LIMIT 1",
        (ident, ident),
    ).fetchone()
    if not row:
        verify_password(password, _dummy_hash())
        return None
    if not verify_password(password, row[-1]):
        return None
    info = dict(zip(_USER_COLS, row))
    if info.get("disabled"):
        return None
    U.execute("UPDATE users SET last_login_ts=? WHERE id=?", (int(time.time()), info["id"]))
    U.commit()
    return _public_user(info)


def reset_user_password(identifier: str | int, new_password: str) -> dict:
    """Reset the password for any user (admin or scout) by ID, username, or display name.
    Updates the password hash, invalidates old sessions, and syncs across Turso/local DB."""
    bad = _check_password(new_password)
    if bad:
        raise ValueError(bad.replace("Password", "New password"))
    U = _udb()
    row = None
    if isinstance(identifier, int) or (isinstance(identifier, str) and identifier.isdigit()):
        row = U.execute("SELECT id, username FROM users WHERE id=?", (int(identifier),)).fetchone()
    if not row and isinstance(identifier, str):
        ident = identifier.strip().lower()
        row = U.execute(
            "SELECT id, username FROM users WHERE LOWER(username)=? OR LOWER(display_name)=? LIMIT 1",
            (ident, ident),
        ).fetchone()
    if not row:
        raise ValueError(f"User '{identifier}' not found.")
    uid, uname = int(row[0]), str(row[1])
    now = int(time.time())
    U.execute(
        "UPDATE users SET password_hash=?, pw_changed_ts=? WHERE id=?",
        (hash_password(new_password), now, uid),
    )
    U.commit()
    _forget_user(uid)
    return _select_user_by_id(uid)


def set_admin_password(name: str, password: str) -> dict:
    """PC-only: create or reset one of the two admin accounts."""
    key = (name or "").strip().lower()
    if key not in ADMINS:
        raise ValueError(f"Admins are {', '.join(ADMINS)}.")
    bad = _check_password(password)
    if bad:
        raise ValueError(bad)
    now = int(time.time())
    U = _udb()
    U.execute(
        "INSERT INTO users(id, username, email, display_name, password_hash, role, scout_name, discord_tag, bio, "
        "created_ts, last_login_ts, pw_changed_ts, disabled) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,0) "
        "ON CONFLICT(id) DO UPDATE SET password_hash=excluded.password_hash, role='admin', "
        "pw_changed_ts=excluded.pw_changed_ts, disabled=0",
        (ADMINS[key], key, "", key, hash_password(password), "admin", key, "", "", now, 0, now),
    )
    U.commit()
    _forget_user(ADMINS[key])
    return _select_user_by_id(ADMINS[key])


def set_disabled(user_id: int, disabled: bool) -> None:
    uid = int(user_id)
    if uid in ADMINS.values():
        raise ValueError("Admins can't be switched off here.")
    U = _udb()
    row = U.execute("SELECT role FROM users WHERE id=?", (uid,)).fetchone()
    if disabled and row and row[0] == "admin":
        raise ValueError("Remove Admin role before disabling this user.")
    U.execute("UPDATE users SET disabled=?, pw_changed_ts=? WHERE id=?", (1 if disabled else 0, int(time.time()), uid))
    U.commit()
    _forget_user(uid)


def set_role(user_id: int, role: str) -> dict:
    """Promote a user to admin or demote them back to scout."""
    uid = int(user_id)
    role = (role or "").strip().lower()
    if role not in ("admin", "scout"):
        raise ValueError("Role must be 'admin' or 'scout'.")
    if uid in ADMINS.values() and role != "admin":
        raise ValueError("Primary admins can't be demoted here.")
    U = _udb()
    if not U.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone():
        raise ValueError("User not found.")
    if role == "admin":
        U.execute("UPDATE users SET role='admin' WHERE id=?", (uid,))
    else:
        U.execute("UPDATE users SET role='scout', pw_changed_ts=? WHERE id=?", (int(time.time()), uid))
    U.commit()
    _forget_user(uid)
    return _select_user_by_id(uid)


# ---------------- session cookies ----------------
def _sign_payload(payload_b64: str) -> str:
    return hmac.new(_secret_key(), payload_b64.encode("ascii"), hashlib.sha256).hexdigest()


def create_session(user: dict, remember: bool = True) -> tuple[str, int]:
    now = int(time.time())
    ttl = SESSION_TTL_S if remember else SHORT_SESSION_TTL_S
    payload = {"v": 2, "id": int(user["id"]), "u": user["username"], "r": user.get("role") or "scout",
               "iat": now, "exp": now + ttl, "n": secrets.token_urlsafe(6)}
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return f"{b64}.{_sign_payload(b64)}", ttl


MISS = object()  # cached_session(): "need a lookup in the account store"


def _decode_cookie(cookie_val: str | None) -> dict | None:
    if not cookie_val or "." not in cookie_val or len(cookie_val) > 2048:
        return None
    try:
        b64, sig = cookie_val.rsplit(".", 1)
        if not hmac.compare_digest(sig, _sign_payload(b64)):
            return None
        payload = json.loads(base64.urlsafe_b64decode((b64 + "=" * (-len(b64) % 4)).encode("ascii")).decode("utf-8"))
        if payload.get("v") != 2 or int(payload.get("exp") or 0) < int(time.time()):
            return None
        payload["id"] = int(payload["id"])
        return payload
    except Exception:
        return None


def _session_user(payload: dict, row) -> dict | None:
    if not row:
        return None
    info = dict(zip(_USER_COLS, row))
    if info.get("disabled") or int(payload.get("iat") or 0) < int(info.get("pw_changed_ts") or 0):
        return None
    return _public_user(info)


def cached_session(cookie_val: str | None):
    """Answer from memory without touching the network: the user, None (not signed in) or MISS."""
    payload = _decode_cookie(cookie_val)
    if payload is None:
        return None
    hit = _USER_CACHE.get(payload["id"])
    if not hit or hit[0] <= time.monotonic():
        return MISS
    return _session_user(payload, hit[1])


def verify_session_cookie(cookie_val: str | None) -> dict | None:
    if not cookie_val or "." not in cookie_val or len(cookie_val) > 2048:
        return None
    try:
        b64, sig = cookie_val.rsplit(".", 1)
        if not hmac.compare_digest(sig, _sign_payload(b64)):
            return None
        payload = json.loads(base64.urlsafe_b64decode((b64 + "=" * (-len(b64) % 4)).encode("ascii")).decode("utf-8"))
        if payload.get("v") != 2 or int(payload.get("exp") or 0) < int(time.time()):
            return None
        uid = int(payload["id"])
    except Exception:
        return None
    try:
        row = _user_row_cached(uid)
    except Exception as e:
        # Account store unreachable for a moment: the signature is still proof of who this is
        print("account lookup failed, trusting signed cookie:", e)
        return _public_user({"id": uid, "username": payload.get("u") or "", "role": payload.get("r") or "scout"})
    if not row:
        return None
    info = dict(zip(_USER_COLS, row))
    if info.get("disabled") or int(payload.get("iat") or 0) < int(info.get("pw_changed_ts") or 0):
        return None
    return _public_user(info)


def delete_session_cookie(cookie_val: str | None) -> None:
    """Sessions are stateless; signing out clears the cookie in the browser."""
    return None


# ---------------- profile ----------------
def update_profile(user_id: int, display_name: str | None = None, email: str | None = None,
                   scout_name: str | None = None, discord_tag: str | None = None, bio: str | None = None,
                   current_password: str | None = None, new_password: str | None = None) -> dict:
    uid = int(user_id)
    U = _udb()
    row = U.execute("SELECT password_hash FROM users WHERE id=?", (uid,)).fetchone()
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
        bad = _check_password(new_password)
        if bad:
            raise ValueError(bad.replace("Password", "New password"))
        if not current_password or not verify_password(current_password, row[0]):
            raise ValueError("Current password is incorrect.")
        sets += ["password_hash=?", "pw_changed_ts=?"]
        vals += [hash_password(new_password), int(time.time())]
    if sets:
        try:
            U.execute(f"UPDATE users SET {', '.join(sets)} WHERE id=?", (*vals, uid))
            U.commit()
        except sqlite3.IntegrityError:
            raise ValueError("That email is already linked to another account.")
    _forget_user(uid)
    return _select_user_by_id(uid)


# ---------------- personal AI taste ----------------
# "What kind of games I love", written in Settings. The AI scout reads it when it answers that person
# (Discord DMs / #ask-the-bot once linked, WhatsApp via WHATSAPP_USERS).
AI_TASTE_MAX = 1500


def get_ai_taste(user_id: int) -> str:
    return _kv_get(f"ai_taste:{int(user_id)}") or ""


def set_ai_taste(user_id: int, text: str) -> str:
    text = (text or "").strip()[:AI_TASTE_MAX]
    _kv_set(f"ai_taste:{int(user_id)}", text)
    return text


DM_SCRIPT_MAX = 4000


def get_dm_script(user_id: int | None = None, fallback: bool = True) -> str:
    if user_id:
        val = _kv_get(f"dm_script:{int(user_id)}")
        if val and val.strip():
            return val
    if not fallback:
        return ""
    val = _kv_get("dm_script:default")
    return val if (val and val.strip()) else ""


def set_dm_script(user_id: int | None, text: str, set_global: bool = True) -> str:
    text = (text or "").strip()[:DM_SCRIPT_MAX]
    if user_id:
        _kv_set(f"dm_script:{int(user_id)}", text)
    if set_global:
        _kv_set("dm_script:default", text)
    return text


def user_id_by_username(username: str) -> int | None:
    row = _udb().execute("SELECT id FROM users WHERE LOWER(username)=LOWER(?)", ((username or "").strip(),)).fetchone()
    return int(row[0]) if row else None


# ---------------- public home page: games pulled on request ----------------
def showcase_hidden() -> set[int]:
    try:
        return {int(x) for x in json.loads(_kv_get("showcase_hidden") or "[]")}
    except Exception:
        return set()


def showcase_hide(universe_id: int, hide: bool = True) -> set[int]:
    s = showcase_hidden()
    (s.add if hide else s.discard)(int(universe_id))
    _kv_set("showcase_hidden", json.dumps(sorted(s)))
    return s


# ---------------- Discord account link ----------------
# The site shows a short one-time code; you type it into the Dashy Discord server's "Connect account"
# button. Codes and links live in app_kv, so the site (Vercel or PC) and the bot see the same ones.
LINK_CODE_TTL_S = 15 * 60
_CODE_CHARS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"   # no 0/O/1/I/L


def discord_link_code(user_id: int) -> dict:
    code = "".join(secrets.choice(_CODE_CHARS) for _ in range(6))
    exp = int(time.time()) + LINK_CODE_TTL_S
    _kv_set(f"dlink:{code}", json.dumps({"uid": int(user_id), "exp": exp}))
    return {"code": code, "expires": exp}


def redeem_discord_code(code: str, discord_id: int | str, discord_name: str = "") -> dict | None:
    """Link the Discord user to the site account that made this code. One use only. Returns the user."""
    code = re.sub(r"[^A-Za-z0-9]", "", code or "").upper()
    if len(code) != 6:
        return None
    raw = _kv_get(f"dlink:{code}")
    if not raw:
        return None
    _kv_set(f"dlink:{code}", "")          # burn it before anything else
    try:
        d = json.loads(raw)
    except Exception:
        return None
    if int(d.get("exp", 0)) < time.time():
        return None
    user = _select_user_by_id(int(d["uid"]))
    if not user or user.get("disabled"):
        return None
    did = str(int(discord_id))
    old = _kv_get(f"discord_of:{user['id']}")
    if old and old != did:
        _kv_set(f"user_of_discord:{old}", "")   # one Discord per account
    _kv_set(f"discord_of:{user['id']}", json.dumps({"id": did, "name": discord_name, "ts": int(time.time())}))
    _kv_set(f"user_of_discord:{did}", str(user["id"]))
    return user


def discord_link_of(user_id: int) -> dict | None:
    raw = _kv_get(f"discord_of:{int(user_id)}")
    try:
        return json.loads(raw) if raw else None
    except Exception:
        return None


def user_of_discord(discord_id: int | str) -> dict | None:
    raw = _kv_get(f"user_of_discord:{int(discord_id)}")
    if not raw:
        return None
    user = _select_user_by_id(int(raw))
    return user if user and not user.get("disabled") else None


def linked_discord_ids() -> set[str]:
    """Every Discord id linked to an enabled account (one query, for the bot's role sync)."""
    rows = _udb().execute("SELECT key, value FROM app_kv WHERE key LIKE 'user_of_discord:%' AND value != ''").fetchall()
    out = set()
    for key, uid in rows:
        try:
            u = _select_user_by_id(int(uid))
        except Exception:
            continue
        if u and not u.get("disabled"):
            out.add(key.split(":", 1)[1])
    return out


def unlink_discord(user_id: int) -> None:
    link = discord_link_of(user_id)
    if link:
        _kv_set(f"user_of_discord:{link['id']}", "")
    _kv_set(f"discord_of:{int(user_id)}", "")


if __name__ == "__main__":
    import getpass
    import sys
    args = sys.argv[1:]
    where = "Turso (shared by every copy of the site)" if shared_accounts() else "this PC's scout.db only"
    if len(args) == 2 and args[0] == "set-admin":
        pw = getpass.getpass(f"New password for {args[1]}: ")
        if pw != getpass.getpass("Same password again: "):
            sys.exit("Passwords don't match.")
        try:
            u = set_admin_password(args[1], pw)
        except ValueError as e:
            sys.exit(str(e))
        print(f"Admin {u['username']} is ready (stored in {where}).")
    elif len(args) in (2, 3) and args[0] in ("reset-password", "reset-pw", "set-password"):
        target = args[1]
        pw = args[2] if len(args) == 3 else None
        if not pw:
            pw = getpass.getpass(f"New password for {target}: ")
            if pw != getpass.getpass("Same password again: "):
                sys.exit("Passwords don't match.")
        try:
            u = reset_user_password(target, pw)
            print(f"Password reset successfully for @{u['username']} (ID {u['id']}, display: '{u.get('display_name') or u['username']}'). Stored in {where}.")
        except ValueError as e:
            sys.exit(str(e))
    elif len(args) == 2 and args[0] == "invite":
        print("Invite code set:", set_invite_code(args[1]), f"(stored in {where})")
    elif args == ["invite"]:
        print("Current invite code:", get_invite_code() or "(none: sign-up closed)")
    elif args == ["users"]:
        for u in list_users():
            print(f"{u['id']:>6}  {u['username']:<24} {u['role']:<6} {'OFF' if u['disabled'] else ''}")
    elif len(args) == 2 and args[0] in ("showcase-hide", "showcase-show"):
        m = re.search(r"/games/(\d+)", args[1]) or re.search(r"(\d{5,})", args[1])
        if not m:
            sys.exit("Give a Roblox game link, place id or universe id.")
        s = showcase_hide(int(m.group(1)), args[0] == "showcase-hide")
        print(f"{'Hidden from' if args[0] == 'showcase-hide' else 'Back on'} the public home page: {m.group(1)}"
              f" ({len(s)} hidden in total, stored in {where}). Takes up to 10 minutes to disappear everywhere.")
    elif args == ["showcase-hidden"]:
        print(", ".join(map(str, sorted(showcase_hidden()))) or "(none)")
    else:
        print(__doc__)
