"""Integration layer: email / SMS / CTI channels, ERP + eSPF bridges, event-driven sync.

Every outbound channel degrades gracefully: when SMTP / SMS gateway / ERP / eSPF endpoints are not
configured the action is recorded as *simulated* (visible in the communications and sync logs) so the
platform demos end-to-end without external systems, and switches to live calls the moment the
configuration is supplied (see .env.example).
"""
import json
import re
import smtplib
import uuid
from email.message import EmailMessage
from urllib import request as urlrequest
from urllib.error import URLError

from flask import current_app, session

from app.db import execute, query_all, query_one
from app.utils import parse_json

DEFAULT_MAPPINGS = {
    "erp": {"contract": {"customer_name": "company_name", "contract_ref": "contract_number", "title": "title",
                         "annual_value": "annual_value", "currency": "currency", "start_date": "effective_date",
                         "end_date": "expiry_date", "billing_trigger": "status", "nexus_id": "id"}},
    "espf": {"opportunity": {"account": "company_name", "deal_name": "name", "stage": "stage", "maturity": "maturity",
                             "amount": "amount", "win_probability": "win_probability", "nexus_id": "id"},
             "account": {"name": "company_name", "tier": "tier", "status": "status", "health": "health_score", "nexus_id": "id"}},
}
EVENT_TARGETS = {"contract": "erp", "opportunity": "espf", "account": "espf"}


def _log(integration, direction, entity_type, entity_id, status, message):
    execute("""INSERT INTO sync_logs (integration, direction, entity_type, entity_id, status, message)
               VALUES (?,?,?,?,?,?)""", (integration, direction, entity_type, str(entity_id) if entity_id else None, status, message[:500]))


def _uid():
    try:
        return session.get("user_id")
    except RuntimeError:
        return None


# ── Channels ──────────────────────────────────────────────────────────────────

def _record_comm(channel, direction, to, subject, body, status, account_id, contact_id, opportunity_id=None, user_id=None):
    if contact_id and not account_id:
        c = query_one("SELECT account_id FROM contacts WHERE id = ?", (contact_id,))
        account_id = c["account_id"] if c else None
    execute("""INSERT INTO communications (id, channel, direction, account_id, contact_id, opportunity_id, subject, body, user_id, status)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (str(uuid.uuid4()), channel, direction, account_id, contact_id, opportunity_id,
             subject or (f"To {to}" if to else None), body, user_id or _uid(), status))


def send_email(to, subject, body, account_id=None, contact_id=None, opportunity_id=None, user_id=None, log=True) -> str:
    """Send an email via SMTP (supports Gmail App Passwords).

    Gmail setup:
      SMTP_HOST=smtp.gmail.com
      SMTP_PORT=587          → STARTTLS  (recommended)
      SMTP_PORT=465          → implicit SSL
      SMTP_USER=you@gmail.com
      SMTP_PASSWORD=xxxx xxxx xxxx xxxx   (16-char App Password)
      SMTP_FROM=you@gmail.com
    """
    cfg = current_app.config
    status = "simulated"
    if cfg.get("SMTP_HOST"):
        try:
            msg = EmailMessage()
            msg["From"]    = cfg.get("SMTP_FROM") or cfg.get("SMTP_USER", "")
            msg["To"]      = to
            msg["Subject"] = subject
            msg.set_content(body)
            port = int(cfg.get("SMTP_PORT") or 587)
            if port == 465:
                # Implicit TLS (SSL) — Gmail alternate port
                import ssl as _ssl
                ctx = _ssl.create_default_context()
                with smtplib.SMTP_SSL(cfg["SMTP_HOST"], port, context=ctx, timeout=15) as s:
                    if cfg.get("SMTP_USER"):
                        s.login(cfg["SMTP_USER"], cfg.get("SMTP_PASSWORD") or "")
                    s.send_message(msg)
            else:
                # STARTTLS — Gmail port 587 (default)
                with smtplib.SMTP(cfg["SMTP_HOST"], port, timeout=15) as s:
                    s.ehlo()
                    s.starttls()
                    s.ehlo()
                    if cfg.get("SMTP_USER"):
                        s.login(cfg["SMTP_USER"], cfg.get("SMTP_PASSWORD") or "")
                    s.send_message(msg)
            status = "sent"
        except Exception as e:
            status = "failed"
            _log("email", "push", "communication", None, "failed", f"SMTP error: {e}")
    if log:
        _record_comm("email", "outbound", to, subject, body, status, account_id, contact_id, opportunity_id, user_id)
    return status


def send_sms(to, text, account_id=None, contact_id=None, user_id=None, log=True) -> str:
    cfg = current_app.config
    status = "simulated"
    if cfg.get("SMS_GATEWAY_URL"):
        try:
            payload = json.dumps({"to": to, "message": text}).encode()
            req = urlrequest.Request(cfg["SMS_GATEWAY_URL"], data=payload, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Authorization": f"Bearer {cfg.get('SMS_GATEWAY_TOKEN') or ''}"})
            urlrequest.urlopen(req, timeout=8).read()
            status = "sent"
        except (URLError, OSError, ValueError) as e:
            status = "failed"
            _log("sms", "push", "communication", None, "failed", f"SMS gateway error: {e}")
    if log:
        _record_comm("sms", "outbound", to, "SMS", text, status, account_id, contact_id, None, user_id)
    return status


def log_call(account_id, contact_id, direction, notes, user_id=None, opportunity_id=None):
    _record_comm("call", direction, None, f"{direction.title()} call", notes, "completed", account_id, contact_id, opportunity_id, user_id)


def render_message(text: str, ctx: dict) -> str:
    return re.sub(r"\{\{\s*(\w+)\s*\}\}", lambda m: str(ctx.get(m.group(1), "")), text or "")


def message_context(contact_id=None, account_id=None, user_id=None) -> dict:
    ct = query_one("SELECT full_name, account_id FROM contacts WHERE id = ?", (contact_id,)) if contact_id else None
    acc = query_one("SELECT company_name FROM accounts WHERE id = ?", (account_id or (ct or {}).get("account_id"),))
    me = query_one("SELECT full_name FROM users WHERE id = ?", (user_id or _uid(),))
    nxt = query_one("""SELECT contract_number, expiry_date FROM contracts WHERE account_id = ? AND status = 'active'
                       ORDER BY expiry_date LIMIT 1""", (account_id or (ct or {}).get("account_id"),))
    return {"contact_name": (ct or {}).get("full_name", "there"), "company_name": (acc or {}).get("company_name", ""),
            "sender_name": (me or {}).get("full_name", "Infratel"), "contract_number": (nxt or {}).get("contract_number", ""),
            "expiry_date": (nxt or {}).get("expiry_date", "")}


# ── CTI ───────────────────────────────────────────────────────────────────────

def _digits(s):
    return re.sub(r"\D", "", s or "")


def screen_pop(number: str):
    """Inbound call → the full account record of the calling client (matches on the last 9 digits)."""
    d = _digits(number)[-9:]
    if len(d) < 6:
        return None
    for c in query_all("SELECT c.*, a.company_name FROM contacts c JOIN accounts a ON a.id = c.account_id WHERE c.phone IS NOT NULL"):
        if _digits(c["phone"]).endswith(d):
            return c
    return None


# ── ERP / eSPF event-driven sync ──────────────────────────────────────────────

def get_config(name):
    cfg = query_one("SELECT * FROM integration_configs WHERE name = ?", (name,))
    if cfg:
        cfg["mapping"] = parse_json(cfg["field_mapping"], {}) or {}
    return cfg


def _load_entity(entity_type, entity_id):
    if entity_type == "contract":
        return query_one("""SELECT c.*, a.company_name FROM contracts c JOIN accounts a ON a.id = c.account_id WHERE c.id = ?""", (entity_id,))
    if entity_type == "opportunity":
        return query_one("""SELECT o.*, a.company_name FROM opportunities o JOIN accounts a ON a.id = o.account_id WHERE o.id = ?""", (entity_id,))
    if entity_type == "account":
        return query_one("SELECT * FROM accounts WHERE id = ?", (entity_id,))
    return None


def apply_mapping(entity: dict, mapping: dict) -> dict:
    """mapping = {target_field: source_field}; unmapped source fields are not exported."""
    return {tgt: entity.get(src) for tgt, src in mapping.items()}


def _mapping_for(cfg, entity_type):
    m = cfg["mapping"]
    if entity_type in m and isinstance(m[entity_type], dict):      # {"contract": {...}}
        return m[entity_type]
    if m and all(isinstance(v, str) for v in m.values()):          # flat mapping
        return m
    return DEFAULT_MAPPINGS.get(cfg["name"], {}).get(entity_type, {})


def _push(cfg, entity_type, payload):
    token = current_app.config.get("ERP_API_TOKEN" if cfg["name"] == "erp" else "ESPF_API_TOKEN") or ""
    req = urlrequest.Request(f"{cfg['base_url'].rstrip('/')}/{entity_type}s", data=json.dumps(payload, default=str).encode(),
                             method="POST", headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    with urlrequest.urlopen(req, timeout=8) as r:
        return json.loads(r.read() or b"{}")


def dispatch(event: str, entity_type: str, entity_id: str) -> str | None:
    """Push an entity change to the owning external system (ERP for contracts, eSPF for deals/accounts)."""
    name = EVENT_TARGETS.get(entity_type)
    cfg = get_config(name) if name else None
    if not cfg or not cfg["is_enabled"]:
        return None
    entity = _load_entity(entity_type, entity_id)
    if not entity:
        return None
    payload = apply_mapping(entity, _mapping_for(cfg, entity_type))
    payload["event"] = event
    if cfg["base_url"] and cfg["base_url"].startswith("http"):
        try:
            resp = _push(cfg, entity_type, payload)
            if entity_type == "contract" and resp.get("reference"):
                execute("UPDATE contracts SET erp_ref = ? WHERE id = ?", (str(resp["reference"]), entity_id))
            _log(name, "push", entity_type, entity_id, "success", f"{event} → {cfg['base_url']} ({len(payload)} fields)")
            return "success"
        except Exception as e:
            _log(name, "push", entity_type, entity_id, "failed", f"{event}: {e}")
            return "failed"
    _log(name, "push", entity_type, entity_id, "simulated", f"{event}: payload built ({len(payload)} mapped fields); no base_url configured")
    return "simulated"


def run_full_sync(name: str) -> dict:
    cfg = get_config(name)
    if not cfg or not cfg["is_enabled"]:
        raise LookupError("Integration not found or disabled")
    plan = {"erp": [("contract", "SELECT id FROM contracts WHERE status = 'active'")],
            "espf": [("opportunity", "SELECT id FROM opportunities WHERE stage NOT IN ('closed_won','closed_lost')"),
                     ("account", "SELECT id FROM accounts WHERE status != 'churned'")]}.get(name, [])
    counts = {"success": 0, "simulated": 0, "failed": 0}
    for et, sql in plan:
        for r in query_all(sql):
            res = dispatch("full_sync", et, r["id"])
            if res:
                counts[res] += 1
    _log(name, "push", None, None, "failed" if counts["failed"] else ("simulated" if counts["simulated"] and not counts["success"] else "success"),
         f"Full sync: {counts}")
    return counts


# ── Inbound (called by the API layer) ────────────────────────────────────────

def ingest_billing(contract_id: str, data: dict) -> dict:
    c = query_one("SELECT id FROM contracts WHERE id = ?", (contract_id,))
    if not c:
        raise LookupError("Contract not found")
    ref = (data.get("erp_ref") or "").strip()
    if ref:
        execute("UPDATE contracts SET erp_ref = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (ref, contract_id))
    _log("erp", "pull", "contract", contract_id, "success", f"Billing update received: {json.dumps(data, default=str)[:200]}")
    return {"contract_id": contract_id, "erp_ref": ref or None}


def upsert_espf_opportunity(data: dict, user_id=None) -> dict:
    """Inbound eSPF deal → Nexus opportunity (matched on nexus_id, else created on the named account)."""
    from app.modules.pipeline import service as pipe
    if data.get("nexus_id") and query_one("SELECT id FROM opportunities WHERE id = ?", (data["nexus_id"],)):
        opp = pipe.update_opportunity_stage(data["nexus_id"], data["stage"], changed_by=user_id, reason="eSPF sync") \
            if data.get("stage") in pipe.OPP_STAGES else pipe.recalculate_maturity(data["nexus_id"], "eSPF sync")
        _log("espf", "pull", "opportunity", data["nexus_id"], "success", "Opportunity updated from eSPF")
        return {"id": data["nexus_id"], "created": False}
    acc = query_one("SELECT id FROM accounts WHERE LOWER(company_name) = ?", ((data.get("account") or "").lower(),))
    if not acc:
        raise LookupError("Unknown account — create it in CIMS first")
    opp = pipe.create_opportunity(acc["id"], data.get("deal_name") or "eSPF deal", amount=data.get("amount") or 0,
                                  stage=data.get("stage") if data.get("stage") in pipe.OPP_STAGES else "qualification",
                                  reason="created from eSPF", changed_by=user_id)
    _log("espf", "pull", "opportunity", opp["id"], "success", "Opportunity created from eSPF")
    return {"id": opp["id"], "created": True}
