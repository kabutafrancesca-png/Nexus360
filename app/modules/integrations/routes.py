"""Integrations & API module.  OWNER: Person 5."""
import uuid, hashlib, secrets, json
from flask import (Blueprint, render_template, request,
                   redirect, url_for, flash, session)
from app.db import query_all, query_one, execute
from app.utils import api_ok, api_error, audit
from app.modules.auth.routes import login_required, role_required

bp = Blueprint("integrations", __name__)


# ── Main page ─────────────────────────────────────────────────────────────────

@bp.route("/")
@login_required
def index():
    comms    = query_all("""
        SELECT c.*, a.company_name, u.full_name AS user_name
        FROM   communications c
        LEFT JOIN accounts a ON a.id=c.account_id
        LEFT JOIN users    u ON u.id=c.user_id
        ORDER  BY c.created_at DESC LIMIT 50""")
    configs  = query_all("SELECT * FROM integration_configs ORDER BY name")
    sync_log = query_all("""SELECT * FROM sync_logs
                             ORDER BY created_at DESC LIMIT 30""")
    audit("view", "integrations_dashboard")
    return render_template("integrations/index.html", title="Integrations & API",
                           comms=comms, configs=configs, sync_log=sync_log)


# ── Communications log ────────────────────────────────────────────────────────

@bp.route("/comms/log", methods=["POST"])
@login_required
def log_comm():
    f = request.form
    execute("""INSERT INTO communications
                 (id, channel, direction, account_id, contact_id,
                  opportunity_id, subject, body, user_id, status)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (str(uuid.uuid4()),
             f.get("channel", "email"),
             f.get("direction", "outbound"),
             f.get("account_id") or None,
             f.get("contact_id") or None,
             f.get("opportunity_id") or None,
             f.get("subject"), f.get("body"),
             session.get("user_id"), "sent"))
    audit("create", "communication", None,
          {"channel": f.get("channel"), "account": f.get("account_id")})
    flash("Communication logged.")
    return redirect(url_for("integrations.index"))


# ── Integration configs ───────────────────────────────────────────────────────

@bp.route("/configs/save", methods=["POST"])
@role_required("admin")
def config_save():
    f    = request.form
    name = f.get("name", "").strip()
    if not name:
        flash("Integration name is required.")
        return redirect(url_for("integrations.index"))

    existing = query_one("SELECT id FROM integration_configs WHERE name=?", (name,))
    mapping  = f.get("field_mapping", "{}").strip() or "{}"

    # Validate JSON
    try:
        json.loads(mapping)
    except ValueError:
        flash("Field mapping must be valid JSON.")
        return redirect(url_for("integrations.index"))

    if existing:
        execute("""UPDATE integration_configs
                   SET base_url=?, field_mapping=?, is_enabled=?
                   WHERE name=?""",
                (f.get("base_url"), mapping,
                 1 if f.get("is_enabled") else 0, name))
        flash(f"Integration '{name}' updated.")
    else:
        execute("""INSERT INTO integration_configs (name, base_url, field_mapping, is_enabled)
                   VALUES (?,?,?,?)""",
                (name, f.get("base_url"), mapping,
                 1 if f.get("is_enabled") else 0))
        flash(f"Integration '{name}' created.")

    audit("update", "integration_config", None, {"name": name})
    return redirect(url_for("integrations.index"))


@bp.route("/configs/<int:config_id>/toggle", methods=["POST"])
@role_required("admin")
def config_toggle(config_id):
    cfg = query_one("SELECT * FROM integration_configs WHERE id=?", (config_id,))
    if not cfg:
        flash("Not found.")
        return redirect(url_for("integrations.index"))
    new_state = 0 if cfg["is_enabled"] else 1
    execute("UPDATE integration_configs SET is_enabled=? WHERE id=?",
            (new_state, config_id))
    flash(f"'{cfg['name']}' {'enabled' if new_state else 'disabled'}.")
    return redirect(url_for("integrations.index"))


# ── Sync stub ─────────────────────────────────────────────────────────────────

@bp.route("/sync/<name>", methods=["POST"])
@role_required("admin")
def run_sync(name):
    cfg = query_one("SELECT * FROM integration_configs WHERE name=? AND is_enabled=1",
                    (name,))
    if not cfg:
        flash(f"Integration '{name}' not found or disabled.")
        return redirect(url_for("integrations.index"))

    # Stub — log a simulated sync run
    execute("""INSERT INTO sync_logs (integration, direction, status, message)
               VALUES (?,?,?,?)""",
            (name, "push", "success",
             f"Stub sync to {cfg['base_url'] or name} completed."))
    flash(f"Sync '{name}' triggered (stub).")
    return redirect(url_for("integrations.index"))


# ── API Keys ──────────────────────────────────────────────────────────────────

@bp.route("/api-keys")
@role_required("admin")
def api_keys():
    keys = query_all("SELECT id, name, is_active, created_at FROM api_keys ORDER BY created_at DESC")
    return render_template("integrations/api_keys.html",
                           title="API Keys", keys=keys)


@bp.route("/api-keys/create", methods=["POST"])
@role_required("admin")
def api_key_create():
    name = request.form.get("name", "").strip()
    if not name:
        flash("Key name is required.")
        return redirect(url_for("integrations.api_keys"))

    raw_key  = secrets.token_hex(32)
    key_hash = hashlib.sha256(raw_key.encode()).hexdigest()
    execute("INSERT INTO api_keys (id, name, key_hash) VALUES (?,?,?)",
            (str(uuid.uuid4()), name, key_hash))
    audit("create", "api_key", None, {"name": name})
    flash(f"API key created. Copy it now — it will not be shown again: {raw_key}")
    return redirect(url_for("integrations.api_keys"))


@bp.route("/api-keys/<key_id>/toggle", methods=["POST"])
@role_required("admin")
def api_key_toggle(key_id):
    key = query_one("SELECT * FROM api_keys WHERE id=?", (key_id,))
    if not key:
        flash("Not found.")
        return redirect(url_for("integrations.api_keys"))
    new_state = 0 if key["is_active"] else 1
    execute("UPDATE api_keys SET is_active=? WHERE id=?", (new_state, key_id))
    flash(f"Key '{key['name']}' {'enabled' if new_state else 'revoked'}.")
    return redirect(url_for("integrations.api_keys"))


# ── API endpoints (system-to-system) ─────────────────────────────────────────

def _require_api_key(f):
    """Decorator for /api/v1/* routes — validates Authorization: Bearer <key>."""
    from functools import wraps
    @wraps(f)
    def wrapped(*a, **kw):
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return api_error("Missing API key", 401)
        raw = auth[7:]
        hashed = hashlib.sha256(raw.encode()).hexdigest()
        key = query_one("SELECT id FROM api_keys WHERE key_hash=? AND is_active=1",
                        (hashed,))
        if not key:
            return api_error("Invalid or revoked API key", 401)
        return f(*a, **kw)
    return wrapped


@bp.route("/api/v1/accounts")
@_require_api_key
def apiv1_accounts():
    return api_ok(query_all("""
        SELECT a.id, a.company_name, a.tier, a.status,
               a.contracted_revenue, v.name AS vertical
        FROM   accounts a LEFT JOIN verticals v ON v.id=a.vertical_id
        ORDER  BY a.company_name"""))


@bp.route("/api/v1/opportunities")
@_require_api_key
def apiv1_opportunities():
    return api_ok(query_all("""
        SELECT o.id, o.name, o.stage, o.maturity,
               o.amount, o.weighted_amount, o.win_probability,
               a.company_name
        FROM   opportunities o JOIN accounts a ON a.id=o.account_id
        WHERE  o.stage NOT IN ('closed_won','closed_lost')
        ORDER  BY o.weighted_amount DESC"""))


@bp.route("/api/v1/contracts")
@_require_api_key
def apiv1_contracts():
    return api_ok(query_all("""
        SELECT c.id, c.contract_number, c.title, c.status,
               c.expiry_date, c.annual_value, a.company_name
        FROM   contracts c JOIN accounts a ON a.id=c.account_id
        ORDER  BY c.expiry_date"""))
