"""Studio invite links.

The admin makes a link for a studio (its name and the % the admin earns from that studio's scouts).
Anyone who signs up through /register?studio=<code> belongs to that studio, and the admin can see
the studio's stats. A link can also hand every new member a free plan for some days.

Stored in the account store (auth app_kv): "studio_links" holds the list, "studio_of:<user id>"
each member's studio code.
"""
import json
import secrets
import time

import auth
import billing

_KEY = "studio_links"
_MEMBER = "studio_of:"


def _load() -> list[dict]:
    try:
        v = json.loads(auth._kv_get(_KEY) or "[]")
    except Exception:
        v = []
    return v if isinstance(v, list) else []


def _store(links: list[dict]) -> None:
    auth._kv_set(_KEY, json.dumps(links))


def list_links() -> list[dict]:
    return _load()


def get(code: str) -> dict | None:
    code = (code or "").strip().upper()
    return next((l for l in _load() if l.get("code") == code), None) if code else None


def active(code: str) -> dict | None:
    l = get(code)
    return l if l and l.get("active", True) else None


def _clean(name, pct, plan, plan_days) -> dict:
    name = str(name or "").strip()
    if not 2 <= len(name) <= 60:
        raise ValueError("Studio name: 2-60 characters.")
    try:
        pct = round(float(pct), 2)
    except (TypeError, ValueError):
        raise ValueError("Your % must be a number.")
    if not 0 <= pct <= 100:
        raise ValueError("Your % must be between 0 and 100.")
    plan = (plan or None) if plan not in ("", "none") else None
    if plan and plan not in billing.PLANS:
        raise ValueError("Unknown plan.")
    try:
        days = int(plan_days or 0)
    except (TypeError, ValueError):
        days = 0
    if plan and not 1 <= days <= 365:
        raise ValueError("Free plan length: 1-365 days.")
    return {"name": name, "pct": pct, "plan": plan, "plan_days": days if plan else 0}


def create(name, pct, plan=None, plan_days=0) -> dict:
    links = _load()
    data = _clean(name, pct, plan, plan_days)
    if any(l["name"].lower() == data["name"].lower() for l in links):
        raise ValueError("There's already a link for that studio.")
    taken = {l["code"] for l in links}
    code = ""
    while not code or code in taken:
        code = "".join(secrets.choice(auth._CODE_CHARS) for _ in range(8))
    link = {"code": code, **data, "active": True, "created_ts": int(time.time())}
    links.append(link)
    _store(links)
    return link


def update(code: str, **fields) -> dict:
    links = _load()
    link = next((l for l in links if l.get("code") == (code or "").upper()), None)
    if not link:
        raise ValueError("That studio link doesn't exist.")
    if "active" in fields:
        link["active"] = bool(fields["active"])
    if any(k in fields for k in ("name", "pct", "plan", "plan_days")):
        link.update(_clean(fields.get("name", link["name"]), fields.get("pct", link["pct"]),
                           fields.get("plan", link.get("plan")), fields.get("plan_days", link.get("plan_days"))))
    _store(links)
    return link


def delete(code: str) -> None:
    code = (code or "").upper()
    _store([l for l in _load() if l.get("code") != code])
    for uid, c in members_map().items():
        if c == code:
            auth._udb().execute("DELETE FROM app_kv WHERE key=?", (f"{_MEMBER}{uid}",))


def log_commission(code: str, amount, note: str = "") -> dict:
    """Admin: record a deal a studio paid out on. Your cut is the studio's % of it, fixed when logged."""
    try:
        amount = round(float(amount), 2)
    except (TypeError, ValueError):
        raise ValueError("Deal amount must be a number.")
    if amount <= 0:
        raise ValueError("Deal amount must be more than 0.")
    links = _load()
    link = next((l for l in links if l.get("code") == (code or "").upper()), None)
    if not link:
        raise ValueError("That studio link doesn't exist.")
    log = link.setdefault("log", [])
    entry = {"id": max([e["id"] for e in log] or [0]) + 1, "amount": amount, "pct": link["pct"],
             "cut": round(amount * float(link["pct"]) / 100, 2), "note": str(note or "").strip()[:200],
             "ts": int(time.time())}
    log.append(entry)
    _store(links)
    return entry


def delete_log(code: str, entry_id: int) -> None:
    links = _load()
    link = next((l for l in links if l.get("code") == (code or "").upper()), None)
    if link:
        link["log"] = [e for e in link.get("log", []) if e.get("id") != int(entry_id)]
        _store(links)


def members_map() -> dict[int, str]:
    rows = auth._udb().execute("SELECT key, value FROM app_kv WHERE key LIKE ?", (_MEMBER + "%",)).fetchall()
    out = {}
    for k, v in rows:
        try:
            out[int(str(k)[len(_MEMBER):])] = str(v)
        except ValueError:
            pass
    return out


def studio_of(uid: int) -> dict | None:
    return get(auth._kv_get(f"{_MEMBER}{int(uid)}") or "")


def assign(uid: int, code: str | None) -> None:
    """Admin: put someone in a studio (or take them out with code None)."""
    if not code:
        auth._udb().execute("DELETE FROM app_kv WHERE key=?", (f"{_MEMBER}{int(uid)}",))
        return
    if not get(code):
        raise ValueError("That studio link doesn't exist.")
    auth._kv_set(f"{_MEMBER}{int(uid)}", code.upper())


def join(uid: int, code: str) -> dict | None:
    """A new account made through a studio link: record it, and give the link's free plan."""
    link = active(code)
    if not link:
        return None
    auth._kv_set(f"{_MEMBER}{int(uid)}", link["code"])
    if link.get("plan") and link.get("plan_days"):
        try:
            billing.set_manual(int(uid), link["plan"], int(link["plan_days"]))
        except Exception as e:
            print("studio link: free plan not given:", e)
    return link
