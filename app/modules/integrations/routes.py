"""Integrations: communication channels, CTI, ERP/eSPF bridges, API keys.  OWNER: Person 5.
REST endpoints for systems live in app/modules/api (/api/v1/*)."""
import hashlib
import json
import secrets
import uuid

from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from app.db import execute, query_all, query_one
from app.modules.auth.routes import login_required, role_required
from app.modules.integrations import service
from app.permissions import capability_required
from app.utils import audit

bp = Blueprint("integrations", __name__)


@bp.route("/")
@login_required
def index():
    audit("view", "integrations_dashboard")
    return render_template(
        "integrations/index.html", title="Integrations & API",
        comms=query_all("""SELECT c.*, a.company_name, u.full_name AS user_name, ct.full_name AS contact_name FROM communications c
                           LEFT JOIN accounts a ON a.id = c.account_id LEFT JOIN users u ON u.id = c.user_id
                           LEFT JOIN contacts ct ON ct.id = c.contact_id ORDER BY c.created_at DESC LIMIT 40"""),
        configs=query_all("SELECT * FROM integration_configs ORDER BY name"),
        sync_log=query_all("SELECT * FROM sync_logs ORDER BY created_at DESC, id DESC LIMIT 25"),
        templates=query_all("SELECT * FROM message_templates ORDER BY channel, name"),
        accounts=query_all("SELECT id, company_name FROM accounts ORDER BY company_name"),
        contacts=query_all("""SELECT c.id, c.full_name, c.email, c.phone, a.company_name FROM contacts c
                              JOIN accounts a ON a.id = c.account_id ORDER BY a.company_name, c.full_name"""))


# ── Compose / send ────────────────────────────────────────────────────────────

@bp.route("/compose/context")
@login_required
def compose_context():
    """Render a template for the chosen contact (AJAX helper for the compose form)."""
    t = query_one("SELECT * FROM message_templates WHERE id = ?", (request.args.get("template_id"),))
    if not t:
        return {"ok": False}, 404
    ctx = service.message_context(request.args.get("contact_id") or None)
    return {"ok": True, "channel": t["channel"], "subject": service.render_message(t["subject"] or "", ctx),
            "body": service.render_message(t["body"], ctx)}


@bp.route("/compose", methods=["POST"])
@capability_required("log_engagement")
def compose():
    f = request.form
    contact = query_one("SELECT * FROM contacts WHERE id = ?", (f.get("contact_id"),))
    if not contact:
        flash("Choose a contact.")
        return redirect(url_for("integrations.index"))
    channel = f.get("channel", "email")
    body = (f.get("body") or "").strip()
    if not body:
        flash("Message body is empty.")
        return redirect(url_for("integrations.index"))
    if channel == "sms":
        if not contact["phone"]:
            flash("This contact has no phone number.")
            return redirect(url_for("integrations.index"))
        status = service.send_sms(contact["phone"], body, contact_id=contact["id"], user_id=session["user_id"])
    else:
        if not contact["email"]:
            flash("This contact has no email address.")
            return redirect(url_for("integrations.index"))
        status = service.send_email(contact["email"], f.get("subject") or "(no subject)", body, contact_id=contact["id"], user_id=session["user_id"])
    audit("create", "communication", None, {"channel": channel, "contact": contact["id"], "status": status})
    flash(f"{channel.upper()} {status}" + (" — no SMTP/SMS gateway configured, recorded in the communications log." if status == "simulated" else "."))
    return redirect(request.referrer or url_for("integrations.index"))


@bp.route("/comms/log", methods=["POST"])
@login_required
def log_comm():
    f = request.form
    if f.get("channel") == "call":
        service.log_call(f.get("account_id") or None, f.get("contact_id") or None, f.get("direction", "outbound"), f.get("body"), session["user_id"])
    else:
        service._record_comm(f.get("channel", "email"), f.get("direction", "outbound"), None, f.get("subject"), f.get("body"), "sent",
                             f.get("account_id") or None, f.get("contact_id") or None, f.get("opportunity_id") or None, session["user_id"])
    audit("create", "communication", None, {"channel": f.get("channel"), "account": f.get("account_id")})
    flash("Communication logged.")
    return redirect(request.referrer or url_for("integrations.index"))


@bp.route("/cti/screenpop")
@login_required
def screenpop():
    """Inbound call screen-pop: /integrations/cti/screenpop?number=+260977123456"""
    c = service.screen_pop(request.args.get("number", ""))
    if not c:
        flash("No contact matches that number.")
        return redirect(url_for("integrations.index"))
    service.log_call(c["account_id"], c["id"], "inbound", "Inbound call (screen-pop)", session["user_id"])
    audit("view", "account", c["account_id"], {"via": "cti_screenpop"})
    flash(f"Incoming call from {c['full_name']} ({c['company_name']}).")
    return redirect(url_for("cims.account_detail", account_id=c["account_id"]))


# ── Message templates ─────────────────────────────────────────────────────────

@bp.route("/templates/save", methods=["POST"])
@capability_required("manage_contracts")
def template_save():
    f = request.form
    name, body = (f.get("name") or "").strip(), (f.get("body") or "").strip()
    if not name or not body:
        flash("Name and body are required.")
    else:
        existing = query_one("SELECT id FROM message_templates WHERE name = ?", (name,))
        if existing:
            execute("UPDATE message_templates SET channel = ?, subject = ?, body = ? WHERE id = ?", (f.get("channel", "email"), f.get("subject"), body, existing["id"]))
        else:
            execute("INSERT INTO message_templates (name, channel, subject, body) VALUES (?,?,?,?)", (name, f.get("channel", "email"), f.get("subject"), body))
        audit("update", "message_template", None, {"name": name})
        flash("Template saved.")
    return redirect(url_for("integrations.index"))


@bp.route("/templates/<int:tid>/delete", methods=["POST"])
@capability_required("manage_contracts")
def template_delete(tid):
    execute("DELETE FROM message_templates WHERE id = ?", (tid,))
    audit("delete", "message_template", tid)
    return redirect(url_for("integrations.index"))


# ── Integration configs ───────────────────────────────────────────────────────

@bp.route("/configs/save", methods=["POST"])
@role_required("admin")
def config_save():
    f = request.form
    name = f.get("name", "").strip()
    if not name:
        flash("Integration name is required.")
        return redirect(url_for("integrations.index"))
    mapping = f.get("field_mapping", "{}").strip() or "{}"
    try:
        json.loads(mapping)
    except ValueError:
        flash("Field mapping must be valid JSON.")
        return redirect(url_for("integrations.index"))
    enabled = bool(f.get("is_enabled"))
    if query_one("SELECT id FROM integration_configs WHERE name = ?", (name,)):
        execute("UPDATE integration_configs SET base_url = ?, field_mapping = ?, is_enabled = ? WHERE name = ?",
                (f.get("base_url") or None, mapping, enabled, name))
        flash(f"Integration '{name}' updated.")
    else:
        execute("INSERT INTO integration_configs (name, base_url, field_mapping, is_enabled) VALUES (?,?,?,?)",
                (name, f.get("base_url") or None, mapping, enabled))
        flash(f"Integration '{name}' created.")
    audit("update", "integration_config", None, {"name": name})
    return redirect(url_for("integrations.index"))


@bp.route("/configs/<int:config_id>/toggle", methods=["POST"])
@role_required("admin")
def config_toggle(config_id):
    cfg = query_one("SELECT * FROM integration_configs WHERE id = ?", (config_id,))
    if not cfg:
        flash("Not found.")
    else:
        execute("UPDATE integration_configs SET is_enabled = ? WHERE id = ?", (not cfg["is_enabled"], config_id))
        audit("update", "integration_config", config_id, {"enabled": not cfg["is_enabled"]})
        flash(f"'{cfg['name']}' {'disabled' if cfg['is_enabled'] else 'enabled'}.")
    return redirect(url_for("integrations.index"))


@bp.route("/sync/<name>", methods=["POST"])
@role_required("admin")
def run_sync(name):
    try:
        counts = service.run_full_sync(name)
    except LookupError as e:
        flash(str(e))
        return redirect(url_for("integrations.index"))
    audit("update", "integration_config", None, {"name": name, "action": "full_sync", **counts})
    flash(f"Sync '{name}': {counts['success']} pushed, {counts['simulated']} simulated (no base URL), {counts['failed']} failed.")
    return redirect(url_for("integrations.index"))


# ── API keys ──────────────────────────────────────────────────────────────────

@bp.route("/api-keys")
@role_required("admin")
def api_keys():
    return render_template("integrations/api_keys.html", title="API Keys",
                           keys=query_all("SELECT id, name, is_active, created_at FROM api_keys ORDER BY created_at DESC"))


@bp.route("/api-keys/create", methods=["POST"])
@role_required("admin")
def api_key_create():
    name = request.form.get("name", "").strip()
    if not name:
        flash("Key name is required.")
        return redirect(url_for("integrations.api_keys"))
    raw_key = secrets.token_hex(32)
    execute("INSERT INTO api_keys (id, name, key_hash) VALUES (?,?,?)", (str(uuid.uuid4()), name, hashlib.sha256(raw_key.encode()).hexdigest()))
    audit("create", "api_key", None, {"name": name})
    flash(f"API key created. Copy it now — it will not be shown again: {raw_key}")
    return redirect(url_for("integrations.api_keys"))


@bp.route("/api-keys/<key_id>/toggle", methods=["POST"])
@role_required("admin")
def api_key_toggle(key_id):
    key = query_one("SELECT * FROM api_keys WHERE id = ?", (key_id,))
    if not key:
        flash("Not found.")
    else:
        execute("UPDATE api_keys SET is_active = ? WHERE id = ?", (not key["is_active"], key_id))
        audit("update", "api_key", key_id, {"active": not key["is_active"]})
        flash(f"Key '{key['name']}' {'revoked' if key['is_active'] else 'enabled'}.")
    return redirect(url_for("integrations.api_keys"))
