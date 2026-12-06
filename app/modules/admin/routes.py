"""Governance: audit trail viewer, data retention, settings & scheduled jobs."""
import csv
import io
import json
from flask import Blueprint, Response, flash, redirect, render_template, request, url_for
from app import jobs
from app.db import execute, query_all, query_one
from app.modules.auth.routes import role_required
from app.permissions import capability_required
from app.settings import DEFAULTS, get_setting, set_setting
from app.utils import audit, parse_json, to_int

bp = Blueprint("admin", __name__)
PAGE = 50

SETTING_META = {
    "dormant_days": ("Dormancy threshold (days)", "Open deals with no activity for this long are automatically downgraded in maturity."),
    "dormant_step": ("Dormancy penalty (points per period)", "Maturity points removed for each full dormant period (max 40)."),
    "signature_valid_days": ("E-signature link validity (days)", "Signing links expire after this many days."),
    "capacity_alert_pct": ("Capacity alert threshold (%)", "Usage at or above this triggers an account-manager alert."),
    "jobs_interval_min": ("Auto-run interval (minutes)", "How often scheduled jobs run opportunistically while the app is in use."),
    "auto_jobs": ("Auto-run jobs (1 = on, 0 = off)", "Turn off if you schedule `flask --app run jobs-run` with cron instead."),
}


def _filters():
    a = request.args
    where, p = ["1=1"], []
    if a.get("user"):        where.append("u.full_name LIKE ?"); p.append(f"%{a['user']}%")
    if a.get("action"):      where.append("l.action = ?"); p.append(a["action"])
    if a.get("entity_type"): where.append("l.entity_type = ?"); p.append(a["entity_type"])
    if a.get("entity_id"):   where.append("l.entity_id = ?"); p.append(a["entity_id"])
    if a.get("from"):        where.append("l.created_at >= ?"); p.append(a["from"])
    if a.get("to"):          where.append("l.created_at <= ?"); p.append(a["to"] + " 23:59:59")
    return " AND ".join(where), p


@bp.route("/audit")
@capability_required("view_audit")
def audit_log():
    where, p = _filters()
    base = f"FROM audit_logs l LEFT JOIN users u ON u.id = l.user_id WHERE {where}"
    if request.args.get("format") == "csv":
        rows = query_all(f"SELECT l.id, l.created_at, u.full_name AS user, u.email, l.action, l.entity_type, l.entity_id, l.changes, l.ip_address {base} ORDER BY l.id DESC LIMIT 5000", p)
        buf = io.StringIO(); w = csv.writer(buf)
        w.writerow(["id", "timestamp", "user", "email", "action", "entity_type", "entity_id", "changes", "ip"])
        for r in rows:
            w.writerow([r["id"], r["created_at"], r["user"] or "system", r["email"] or "", r["action"], r["entity_type"], r["entity_id"] or "",
                        r["changes"] if isinstance(r["changes"], str) else json.dumps(r["changes"]), r["ip_address"] or ""])
        audit("view", "audit_log", None, {"export": "csv", "rows": len(rows)})
        return Response(buf.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=nexus360-audit.csv"})
    page = to_int(request.args.get("page"), 1, 1)
    total = query_one(f"SELECT COUNT(*) AS n {base}", p)["n"]
    rows = query_all(f"""SELECT l.*, u.full_name AS user_name, u.role AS user_role {base} ORDER BY l.id DESC LIMIT ? OFFSET ?""", p + [PAGE, (page - 1) * PAGE])
    for r in rows:
        r["delta"] = parse_json(r["changes"], {})
    q = {k: v for k, v in request.args.items() if k != "page"}
    return render_template("admin/audit.html", title="Audit Log", rows=rows, total=total, page=page, pages=max(1, -(-total // PAGE)), q=q,
                           actions=[r["action"] for r in query_all("SELECT DISTINCT action FROM audit_logs ORDER BY action")],
                           entities=[r["entity_type"] for r in query_all("SELECT DISTINCT entity_type FROM audit_logs ORDER BY entity_type")])


@bp.route("/retention", methods=["GET", "POST"])
@role_required("admin")
def retention():
    if request.method == "POST":
        for p in query_all("SELECT * FROM retention_policies"):
            days = to_int(request.form.get(f"days_{p['id']}"), p["retain_days"], 30, 3650)
            enabled = bool(request.form.get(f"enabled_{p['id']}"))
            if days != p["retain_days"] or enabled != bool(p["is_enabled"]):
                execute("UPDATE retention_policies SET retain_days = ?, is_enabled = ? WHERE id = ?", (days, enabled, p["id"]))
                audit("update", "retention_policy", p["id"], {"entity": p["entity_type"], "retain_days": [p["retain_days"], days], "enabled": [bool(p["is_enabled"]), enabled]})
        flash("Retention policies saved.")
        return redirect(url_for("admin.retention"))
    return render_template("admin/retention.html", title="Data Retention", policies=query_all("SELECT * FROM retention_policies ORDER BY entity_type"))


@bp.route("/settings", methods=["GET", "POST"])
@role_required("admin")
def settings():
    if request.method == "POST":
        changed = {}
        for k in DEFAULTS:
            if k in request.form:
                v = str(to_int(request.form[k], int(DEFAULTS[k]), 0, 100000))
                if v != get_setting(k):
                    changed[k] = [get_setting(k), v]
                    set_setting(k, v)
        audit("update", "settings", None, changed)
        flash("Settings saved." if changed else "No changes.")
        return redirect(url_for("admin.settings"))
    last = parse_json(get_setting("jobs_last_result", ""), None)
    return render_template("admin/settings.html", title="Settings & Jobs", meta=SETTING_META,
                           values={k: get_setting(k) for k in DEFAULTS}, last=last, last_run=get_setting("jobs_last_run", "never"))


@bp.route("/jobs/run", methods=["POST"])
@role_required("admin")
def run_jobs():
    res = jobs.run_all(trigger="manual")
    errs = [k for k, v in res.items() if isinstance(v, dict) and "error" in v]
    flash("Scheduled jobs completed." + (f" Errors in: {', '.join(errs)}" if errs else ""))
    return redirect(url_for("admin.settings"))
