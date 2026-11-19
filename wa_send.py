"""Send WhatsApp messages through Meta's official WhatsApp Business Cloud API (no third-party services).

Meta's rule: a business number may send normal text only within 24 hours of the person's last message to
it. Outside that window it must use a pre-approved message template. So:
- you messaged the bot in the last ~23 hours -> a normal message (keeps line breaks, any length);
- otherwise -> the approved template WHATSAPP_TEMPLATE (body "{{1}}"), with the text flattened onto one
  line, because Meta doesn't allow line breaks inside a template variable.

Settings: WHATSAPP_TOKEN (permanent system-user token), WHATSAPP_PHONE_ID (the bot number's Phone number ID),
WHATSAPP_TEMPLATE (default dashy_alert), WHATSAPP_TEMPLATE_LANG (default en).
"""
import os
import re
import time

import aiohttp

import cloud_db
import db

GRAPH = "https://graph.facebook.com/" + os.getenv("WHATSAPP_GRAPH_VERSION", "v24.0")
WINDOW_S = 23 * 3600   # stay safely inside Meta's 24-hour window


def configured() -> bool:
    return bool(os.getenv("WHATSAPP_TOKEN") and os.getenv("WHATSAPP_PHONE_ID"))


def phone(raw: str | None) -> str:
    """'+972 52-388-1487' / '0523881487' -> '972523881487' (WhatsApp's format)."""
    d = re.sub(r"\D", "", raw or "")
    return "972" + d[1:] if d.startswith("0") and len(d) == 10 else d


# ---------------- when did this person last message the bot (shared by every copy of the site) ----------------
def _store():
    t = cloud_db.connect()
    if t:
        t.execute("CREATE TABLE IF NOT EXISTS wa_seen(phone TEXT PRIMARY KEY, ts INTEGER NOT NULL)")
        return t
    db.DB.execute("CREATE TABLE IF NOT EXISTS wa_seen(phone TEXT PRIMARY KEY, ts INTEGER NOT NULL)")
    return db.DB


def mark_seen(to: str) -> None:
    try:
        s = _store()
        s.execute("INSERT INTO wa_seen(phone, ts) VALUES(?, ?) ON CONFLICT(phone) DO UPDATE SET ts = excluded.ts",
                  (phone(to), int(time.time())))
        if s is db.DB:
            db.DB.commit()
    except Exception as e:
        print("wa_send: mark_seen failed:", e)


def in_window(to: str) -> bool:
    try:
        row = _store().execute("SELECT ts FROM wa_seen WHERE phone = ?", (phone(to),)).fetchone()
        return bool(row) and time.time() - row[0] < WINDOW_S
    except Exception:
        return False


# ---------------- sending ----------------
def _flat(text: str, limit: int = 1000) -> str:
    """Template variables can't contain line breaks, tabs or 4+ spaces in a row."""
    t = re.sub(r"\n{2,}", " | ", text.strip())
    t = re.sub(r"\s*\n\s*", " · ", t)
    t = re.sub(r"[\t ]{2,}", " ", t)
    return t if len(t) <= limit else t[:limit - 1] + "…"


async def _post(body: dict) -> tuple[bool, str]:
    url = f"{GRAPH}/{os.getenv('WHATSAPP_PHONE_ID', '').strip()}/messages"
    headers = {"Authorization": f"Bearer {os.getenv('WHATSAPP_TOKEN', '').strip()}"}
    try:
        async with aiohttp.ClientSession() as s:
            async with s.post(url, json=body, headers=headers, timeout=aiohttp.ClientTimeout(total=20)) as r:
                data = await r.json(content_type=None)
                if r.status == 200 and data.get("messages"):
                    return True, ""
                err = (data or {}).get("error") or {}
                return False, f"{err.get('code', r.status)}: {err.get('message', 'failed')}"
    except Exception as e:
        return False, str(e)


async def send(to: str, text: str) -> dict:
    """Send text to a WhatsApp number the official way. Returns {"ok", "via", "error"}."""
    if not configured():
        return {"ok": False, "via": None, "error": "WHATSAPP_TOKEN / WHATSAPP_PHONE_ID not set"}
    to = phone(to)
    if in_window(to):
        parts = [text[i:i + 4000] for i in range(0, len(text), 4000)] or [""]
        for part in parts:
            ok, err = await _post({"messaging_product": "whatsapp", "to": to, "type": "text",
                                   "text": {"body": part, "preview_url": False}})
            if not ok:
                break
        if ok:
            return {"ok": True, "via": "text", "error": ""}
        print("wa_send: normal message refused, trying the template:", err)
    ok, err = await _post({
        "messaging_product": "whatsapp", "to": to, "type": "template",
        "template": {"name": os.getenv("WHATSAPP_TEMPLATE", "dashy_alert"),
                     "language": {"code": os.getenv("WHATSAPP_TEMPLATE_LANG", "en")},
                     "components": [{"type": "body", "parameters": [{"type": "text", "text": _flat(text)}]}]},
    })
    if not ok:
        print("wa_send: template failed:", err)
    return {"ok": ok, "via": "template" if ok else None, "error": err}
