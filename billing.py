"""Plans on sale: Free and Elite (Scout and Pro are hidden, kept only for people already paying for them), a free trial, and checkout by card (Stripe) or PayPal.

Plan records live in the account store (auth app_kv, key plan:<user id>), so every copy of the site
sees the same plan. No webhooks are needed: after checkout the buyer comes back to /api/billing/*/return,
which reads the subscription from Stripe/PayPal and saves "paid until". When that date passes, the next
request re-reads the subscription and extends it (renewed) or lets it lapse (cancelled or unpaid).

Settings (env):
  STRIPE_SECRET_KEY                      card checkout (sk_live_... or sk_test_...)
  PAYPAL_CLIENT_ID, PAYPAL_SECRET        PayPal checkout; PAYPAL_MODE=sandbox to test (default live)
  PUBLIC_URL                             optional, e.g. https://yoursite.com (else taken from the request)
Admins always have every feature. An admin can also give anyone a plan by hand (Admin -> user).
"""
import base64
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

import auth

TRIAL_DAYS = 7
GRACE_S = 2 * 86400          # renewals can land a little after the period ends
RECHECK_S = 3600             # how often a lapsed paid plan asks Stripe/PayPal again
LAUNCH_TS = 1795651200       # 2026-11-26 00:00 UTC: accounts made before this get the trial from launch
SCOUT_PIPELINE_MAX = 15

PLANS = {
    # Scout and Pro are no longer sold (hidden): existing subscribers keep them until they cancel.
    "scout": {"name": "Scout", "price": 7, "rank": 1, "hidden": True, "tagline": "Everything you need to find and work leads.",
              "features": [
                  "Scout now, Discover and Find games: live public Roblox stats",
                  "Scout any game by link, with Golden Ratio score and owner lookup",
                  "Trust checks on every game (botted players, vote and favorite ratios, update age)",
                  "Pipeline with DM scripts, follow-up reminders and commission terms",
                  f"Up to {SCOUT_PIPELINE_MAX} active games in your pipeline",
                  "Deals and commission log, Problems & fixes guide",
              ]},
    "pro": {"name": "Pro", "price": 13, "rank": 2, "hidden": True, "tagline": "For scouts who work leads every day.",
            "features": [
                "Everything in Scout",
                "AI Picks: games ranked for you, with a next-best pick and training from your ratings",
                "Unlimited active games in your pipeline",
                "Analytics screenshots on pipeline cards, analytics packs and the math check",
                "Saved filters and your own views",
                "Your own DM script and AI taste settings",
            ]},
    "elite": {"name": "Elite", "price": 20, "rank": 3, "tagline": "Everything Dashy can do, unlocked.",
              "features": [
                  "Every game on Scout now, Discover and Find, with live Roblox stats",
                  "AI Picks ranked for you, learning from every game you rate",
                  "Unlimited games in your pipeline, with DM scripts and follow-up reminders",
                  "Trust checks on every game: botted players, vote ratios, update age",
                  "AI reply helper for owner replies and objections",
                  "Discord contact finder and owner lookup",
                  "Analytics screenshots, analytics packs and the math check",
                  "Send full game packs to your own Discord DMs",
                  "Saved filters, your own views, DM script and AI taste",
              ]},
}
RANK = {k: v["rank"] for k, v in PLANS.items()}

# What each feature needs. (method, path) -> plan. Everything else signed-in needs any plan (or the trial).
NEEDS = {
    ("GET", "/api/picks"): "pro", ("GET", "/api/picks/next"): "pro", ("GET", "/api/reasons"): "pro",
    ("POST", "/api/picks/label"): "pro", ("POST", "/api/desk/pics"): "pro",
    ("POST", "/api/analytics/upload"): "pro", ("POST", "/api/analytics/pack"): "pro",
    ("POST", "/api/my_filters"): "pro", ("POST", "/api/views"): "pro",
    ("POST", "/api/auth/dm_script"): "pro", ("POST", "/api/auth/ai_taste"): "pro",
    ("GET", "/api/claude"): "elite", ("POST", "/api/chat/reply"): "elite",
    ("GET", "/api/find_discord"): "elite", ("POST", "/api/find_discord"): "elite",
    ("POST", "/api/discord/send"): "elite",
}
# What people with no plan can still use: a few games on Find (api_games limits them), and the basics
FREE_OK = {("GET", "/api/games"), ("GET", "/api/icons"), ("GET", "/api/status"), ("GET", "/api/views"), ("GET", "/api/scan/deep"),
           ("GET", "/api/settings")}
FREE_GAMES = 5
FREE_REFRESH_S = 6 * 3600   # the free games change every 6 hours

# Signed-in paths that never need a plan (account, billing, the page's own housekeeping)
FREE_PREFIXES = ("/api/auth/", "/api/billing", "/api/track", "/api/public/")

_cache: dict[int, tuple[float, dict]] = {}
_lock = threading.Lock()


# ---------------- plan records ----------------
def _rec(uid: int) -> dict:
    try:
        r = json.loads(auth._kv_get(f"plan:{int(uid)}") or "null")
    except Exception:
        r = None
    return r if isinstance(r, dict) else {}


def _save(uid: int, rec: dict) -> None:
    auth._kv_set(f"plan:{int(uid)}", json.dumps(rec))
    with _lock:
        _cache.pop(int(uid), None)


# An admin can look at the site as a normal account ("View site as" in Settings, web.py sets preview_plan)
PREVIEW = {"free": "Free account", "trial": "Free trial", "elite": "Elite plan"}


def _preview_state(kind: str) -> dict:
    now = int(time.time())
    if kind == "trial":
        return {"plan": "elite", "rank": RANK["elite"], "until": now + TRIAL_DAYS * 86400, "source": "trial", "trial": True, "preview": kind}
    if kind == "elite":
        return {"plan": "elite", "rank": RANK["elite"], "until": now + 30 * 86400, "source": "admin", "preview": kind}
    return {"plan": None, "rank": 0, "until": 0, "source": None, "trial_available": True, "trial_ended": 0, "preview": kind}


def plan_of(user: dict | None, recheck: bool = True) -> dict:
    """{"plan": key or None, "rank": 0-3, "until": ts, "source", "trial", ...} for this person."""
    if not user:
        return {"plan": None, "rank": 0, "until": 0}
    if user.get("preview_plan") in PREVIEW:
        return _preview_state(user["preview_plan"])
    uid = int(user["id"])
    if user.get("role") == "admin":
        return {"plan": "elite", "rank": 99, "until": 0, "source": "admin", "admin": True}
    now = time.time()
    with _lock:
        hit = _cache.get(uid)
    if hit and now - hit[0] < 60:
        return hit[1]
    rec = _rec(uid)
    if recheck and rec.get("plan") in PLANS and rec.get("source") in ("stripe", "paypal") and rec.get("until", 0) < now \
            and not rec.get("ended") and now - rec.get("checked", 0) > RECHECK_S:
        try:
            rec = refresh(uid, rec)
        except Exception as e:
            print("billing: refresh failed:", e)
    out = _state(user, rec, now)
    with _lock:
        _cache[uid] = (now, out)
    return out


def _state(user: dict, rec: dict, now: float) -> dict:
    if user.get("role") == "admin":
        return {"plan": "elite", "rank": 99, "until": 0, "source": "admin", "admin": True}
    out = {"plan": None, "rank": 0, "until": 0, "source": None}
    if rec.get("plan") in PLANS and rec.get("until", 0) > now:
        out = {"plan": rec["plan"], "rank": RANK[rec["plan"]], "until": int(rec["until"]), "source": rec.get("source"),
               "cancelled": bool(rec.get("cancel_at_end") or rec.get("ended")), "sub": bool(rec.get("sub"))}
    else:
        # the trial starts when the person claims it (one per account), not when the account is made
        start = int(rec.get("trial_start") or 0)
        t_end = start + TRIAL_DAYS * 86400
        if start and t_end > now:
            out = {"plan": "elite", "rank": RANK["elite"], "until": t_end, "source": "trial", "trial": True}
        else:
            if rec.get("plan") in PLANS:
                out["expired_plan"] = rec["plan"]
            out["trial_available"] = not start
            out["trial_ended"] = t_end if start else 0
    return out


def auto_trial(user: dict | None) -> dict:
    """plan_of(), but someone who never had the trial gets it started right away (no claim button).
    Admin previews of a free account stay free."""
    p = plan_of(user)
    if not user or user.get("role") == "admin" or p.get("preview") or not p.get("trial_available"):
        return p
    try:
        claim_trial(int(user["id"]))
    except ValueError:
        return p
    return {**plan_of(user), "trial_just_started": True}


def claim_trial(uid: int) -> dict:
    rec = _rec(uid)
    if rec.get("trial_start"):
        raise ValueError("You've already used your free trial.")
    if rec.get("plan") in PLANS and rec.get("until", 0) > time.time():
        raise ValueError("You already have a plan.")
    rec["trial_start"] = int(time.time())
    _save(uid, rec)
    return rec


def plans_for(users: list[dict]) -> dict[int, dict]:
    """Everyone's plan in one read (admin lists). Doesn't ask PayPal about lapsed plans."""
    recs = {}
    for k, v in auth._udb().execute("SELECT key, value FROM app_kv WHERE key LIKE 'plan:%'").fetchall():
        try:
            recs[int(str(k)[5:])] = json.loads(v) or {}
        except Exception:
            pass
    now = time.time()
    return {int(u["id"]): _state(u, recs.get(int(u["id"])) or {}, now) for u in users}


def has_live_sub(uid: int) -> bool:
    rec = _rec(uid)
    return bool(rec.get("sub") and not rec.get("ended") and rec.get("until", 0) > time.time())


def needed_for(method: str, path: str) -> str | None:
    if path.startswith(FREE_PREFIXES) or (method, path) in FREE_OK:
        return None
    return NEEDS.get((method, path), "scout")


def public_plans() -> dict:
    return {"plans": {k: v for k, v in PLANS.items() if not v.get("hidden")}, "trial_days": TRIAL_DAYS, "free_games": FREE_GAMES, "free_refresh_h": FREE_REFRESH_S // 3600, "scout_pipeline_max": SCOUT_PIPELINE_MAX,
            "card": False, "paypal": bool(_paypal_creds())}   # PayPal only for now


def set_manual(uid: int, plan: str | None, days: int) -> dict:
    """Admin: give a plan for N days (plan None / days 0 removes it)."""
    rec = _rec(uid)
    if not plan or days <= 0:
        rec = {k: v for k, v in rec.items() if k in ("customer", "trial_start")}
    else:
        if plan not in PLANS:
            raise ValueError("Unknown plan")
        rec.update({"plan": plan, "until": int(time.time() + days * 86400), "source": "admin", "ended": True})
    _save(uid, rec)
    return rec


# ---------------- HTTP helpers ----------------
def _http(method, url, data=None, headers=None, form=False, timeout=20):
    body = None
    h = dict(headers or {})
    if data is not None:
        if form:
            body = urllib.parse.urlencode(data, doseq=True).encode()
            h["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            body = json.dumps(data).encode()
            h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode() or "{}"
            return json.loads(raw)
    except urllib.error.HTTPError as e:
        txt = e.read().decode(errors="replace")[:400]
        try:
            j = json.loads(txt)
            msg = (j.get("error") or {}).get("message") if isinstance(j.get("error"), dict) else (j.get("message") or j.get("error_description") or txt)
        except Exception:
            msg = txt
        raise RuntimeError(f"{e.code}: {msg}") from None


# ---------------- Stripe (card) ----------------
def _stripe_key():
    return (os.getenv("STRIPE_SECRET_KEY") or "").strip()


def _stripe(method, path, data=None):
    return _http(method, "https://api.stripe.com/v1" + path, data,
                 {"Authorization": "Bearer " + _stripe_key()}, form=True)


def stripe_checkout(user: dict, plan: str, base: str) -> str:
    p = PLANS[plan]
    uid = int(user["id"])
    data = {
        "mode": "subscription",
        "client_reference_id": str(uid),
        "success_url": base + "/api/billing/stripe/return?session_id={CHECKOUT_SESSION_ID}",
        "cancel_url": base + "/#plans",
        "line_items[0][quantity]": "1",
        "line_items[0][price_data][currency]": "usd",
        "line_items[0][price_data][unit_amount]": str(p["price"] * 100),
        "line_items[0][price_data][recurring][interval]": "month",
        "line_items[0][price_data][product_data][name]": f"Dashy {p['name']}",
        "metadata[uid]": str(uid), "metadata[plan]": plan,
        "subscription_data[metadata][uid]": str(uid), "subscription_data[metadata][plan]": plan,
        "allow_promotion_codes": "true",
    }
    cust = _rec(uid).get("customer")
    if cust:
        data["customer"] = cust
    elif user.get("email"):
        data["customer_email"] = user["email"]
    return _stripe("POST", "/checkout/sessions", data)["url"]


def _stripe_period_end(sub: dict) -> int:
    end = sub.get("current_period_end")
    if not end:
        items = (sub.get("items") or {}).get("data") or []
        end = max((i.get("current_period_end") or 0) for i in items) if items else 0
    return int(end or 0)


def _plan_from_amount(cents) -> str | None:
    for k, p in PLANS.items():
        if int(cents or 0) == p["price"] * 100:
            return k
    return None


def stripe_return(user: dict, session_id: str) -> dict:
    s = _stripe("GET", f"/checkout/sessions/{urllib.parse.quote(session_id)}?expand[]=subscription")
    uid = int(user["id"])
    if str(s.get("client_reference_id")) != str(uid):
        raise ValueError("That checkout belongs to another account.")
    sub = s.get("subscription") or {}
    if s.get("status") != "complete" or not sub:
        raise ValueError("The payment hasn't gone through yet.")
    plan = (s.get("metadata") or {}).get("plan")
    return _apply_new(uid, "stripe", sub["id"], plan, _stripe_period_end(sub), customer=s.get("customer"))


def _stripe_refresh(rec: dict) -> dict:
    sub = _stripe("GET", f"/subscriptions/{rec['sub']}")
    st = sub.get("status")
    if st in ("active", "trialing", "past_due"):
        rec["until"] = max(rec.get("until", 0), _stripe_period_end(sub) + GRACE_S) if st != "past_due" else rec.get("until", 0)
        items = (sub.get("items") or {}).get("data") or []
        p = _plan_from_amount(((items[0].get("price") or {}).get("unit_amount")) if items else 0)
        if p:
            rec["plan"] = p
        rec["cancel_at_end"] = bool(sub.get("cancel_at_period_end"))
    else:
        rec["ended"] = True
    return rec


# ---------------- PayPal ----------------
def _paypal_creds():
    cid, sec = (os.getenv("PAYPAL_CLIENT_ID") or "").strip(), (os.getenv("PAYPAL_SECRET") or "").strip()
    return (cid, sec) if cid and sec else None


def _pp_base():
    return "https://api-m.sandbox.paypal.com" if (os.getenv("PAYPAL_MODE") or "").lower() == "sandbox" else "https://api-m.paypal.com"


_pp_tok = {"t": "", "exp": 0.0}


def _pp(method, path, data=None):
    if time.time() > _pp_tok["exp"]:
        cid, sec = _paypal_creds()
        req = urllib.request.Request(_pp_base() + "/v1/oauth2/token", data=b"grant_type=client_credentials", method="POST",
                                     headers={"Authorization": "Basic " + base64.b64encode(f"{cid}:{sec}".encode()).decode(),
                                              "Content-Type": "application/x-www-form-urlencoded"})
        with urllib.request.urlopen(req, timeout=20) as r:
            j = json.loads(r.read().decode())
        _pp_tok.update(t=j["access_token"], exp=time.time() + int(j.get("expires_in", 3000)) - 120)
    return _http(method, _pp_base() + path, data, {"Authorization": "Bearer " + _pp_tok["t"], "Prefer": "return=representation"})


def _pp_plan_id(plan: str) -> str:
    """PayPal needs a product and a billing plan per price; made once, then remembered."""
    key = f"paypal_plans:{_pp_base()}"
    try:
        ids = json.loads(auth._kv_get(key) or "{}")
    except Exception:
        ids = {}
    tag = f"{plan}:{PLANS[plan]['price']}"
    if ids.get(tag):
        return ids[tag]
    if not ids.get("_product"):
        ids["_product"] = _pp("POST", "/v1/catalogs/products", {"name": "Dashy", "type": "SERVICE", "category": "SOFTWARE",
                                                                  "description": "Roblox game scouting app"})["id"]
    p = PLANS[plan]
    ids[tag] = _pp("POST", "/v1/billing/plans", {
        "product_id": ids["_product"], "name": f"Dashy {p['name']} (monthly)", "status": "ACTIVE",
        "billing_cycles": [{"frequency": {"interval_unit": "MONTH", "interval_count": 1}, "tenure_type": "REGULAR",
                            "sequence": 1, "total_cycles": 0,
                            "pricing_scheme": {"fixed_price": {"value": str(p["price"]), "currency_code": "USD"}}}],
        "payment_preferences": {"auto_bill_outstanding": True, "payment_failure_threshold": 1},
    })["id"]
    auth._kv_set(key, json.dumps(ids))
    return ids[tag]


def paypal_checkout(user: dict, plan: str, base: str) -> str:
    sub = _pp("POST", "/v1/billing/subscriptions", {
        "plan_id": _pp_plan_id(plan),
        "custom_id": f"{int(user['id'])}:{plan}",
        "application_context": {"brand_name": "Dashy", "user_action": "SUBSCRIBE_NOW", "shipping_preference": "NO_SHIPPING",
                                "return_url": base + "/api/billing/paypal/return", "cancel_url": base + "/#plans"},
    })
    for l in sub.get("links", []):
        if l.get("rel") == "approve":
            return l["href"]
    raise RuntimeError("PayPal didn't return a checkout link.")


def _pp_time(s) -> int:
    try:
        return int(datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp())
    except Exception:
        return 0


def paypal_return(user: dict, sub_id: str) -> dict:
    uid = int(user["id"])
    sub = None
    for _ in range(4):   # right after approval it can still say APPROVAL_PENDING/APPROVED for a moment
        sub = _pp("GET", f"/v1/billing/subscriptions/{urllib.parse.quote(sub_id)}")
        if sub.get("status") == "ACTIVE":
            break
        time.sleep(1.5)
    owner, _, plan = str(sub.get("custom_id") or "").partition(":")
    if owner != str(uid):
        raise ValueError("That subscription belongs to another account.")
    if sub.get("status") not in ("ACTIVE", "APPROVED"):
        raise ValueError(f"PayPal says the subscription is {sub.get('status', 'not active')}.")
    end = _pp_time((sub.get("billing_info") or {}).get("next_billing_time")) or int(time.time() + 31 * 86400)
    return _apply_new(uid, "paypal", sub["id"], plan, end)


def _pp_refresh(rec: dict) -> dict:
    sub = _pp("GET", f"/v1/billing/subscriptions/{rec['sub']}")
    if sub.get("status") == "ACTIVE":
        nxt = _pp_time((sub.get("billing_info") or {}).get("next_billing_time"))
        if nxt:
            rec["until"] = max(rec.get("until", 0), nxt + GRACE_S)
    else:
        rec["ended"] = True
    return rec


# ---------------- shared ----------------
def _apply_new(uid: int, source: str, sub_id: str, plan: str, period_end: int, customer: str | None = None) -> dict:
    if plan not in PLANS:
        raise ValueError("Unknown plan on that checkout.")
    old = _rec(uid)
    if old.get("sub") and old.get("sub") != sub_id and not old.get("ended"):
        try:   # switched plan: stop the old subscription so they aren't billed twice
            _cancel_sub(old, now=True)
        except Exception as e:
            print("billing: couldn't cancel old subscription:", e)
    rec = {"plan": plan, "source": source, "sub": sub_id, "until": int(max(period_end, time.time() + 86400) + GRACE_S),
           "checked": time.time(), "started": int(time.time())}
    if customer or old.get("customer"):
        rec["customer"] = customer or old.get("customer")
    if old.get("trial_start"):
        rec["trial_start"] = old["trial_start"]
    _save(uid, rec)
    return rec


def refresh(uid: int, rec: dict | None = None) -> dict:
    rec = dict(rec or _rec(uid))
    if not rec.get("sub"):
        return rec
    rec = _stripe_refresh(rec) if rec.get("source") == "stripe" else _pp_refresh(rec)
    rec["checked"] = time.time()
    _save(uid, rec)
    return rec


def _cancel_sub(rec: dict, now: bool = False) -> None:
    if rec.get("source") == "stripe":
        if now:
            _stripe("DELETE", f"/subscriptions/{rec['sub']}")
        else:
            _stripe("POST", f"/subscriptions/{rec['sub']}", {"cancel_at_period_end": "true"})
    elif rec.get("source") == "paypal":
        _pp("POST", f"/v1/billing/subscriptions/{rec['sub']}/cancel", {"reason": "Cancelled in Dashy"})


def cancel(uid: int) -> dict:
    """Stop renewing. The plan stays until the end of the paid month."""
    rec = _rec(uid)
    if not rec.get("sub") or rec.get("ended") or rec.get("cancel_at_end"):
        raise ValueError("There's no active subscription to cancel.")
    _cancel_sub(rec)
    rec["cancel_at_end"] = True
    if rec.get("source") == "paypal":
        rec["ended"] = True   # PayPal stops at once; the paid days we already have still count
    _save(uid, rec)
    return rec


def resume(uid: int) -> dict:
    """Stripe only: undo a cancel before the month ends."""
    rec = _rec(uid)
    if rec.get("source") != "stripe" or not rec.get("cancel_at_end") or rec.get("ended"):
        raise ValueError("Nothing to resume. Pick a plan to subscribe again.")
    _stripe("POST", f"/subscriptions/{rec['sub']}", {"cancel_at_period_end": "false"})
    rec["cancel_at_end"] = False
    _save(uid, rec)
    return rec


def pipeline_active(uid: int) -> int:
    import db
    try:
        return int(db.DB.execute(
            "SELECT COUNT(*) FROM outreach o LEFT JOIN leads l ON l.universe_id=o.universe_id "
            "WHERE o.contacted_by=? AND COALESCE(l.status,'contacted') IN ('contacted','replied','interested')",
            (int(uid),)).fetchone()[0])
    except Exception:
        return 0
