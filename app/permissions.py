"""Capability-based RBAC layered on the six proposal roles.

Roles:  sales_rep · account_manager · sales_manager · noc_liaison · executive · admin
Use `can("view_pricing")` in code/templates, or @capability_required("manage_contracts").
Field-level control: money()/pii() Jinja globals mask values the role may not see.
"""
from functools import wraps
from flask import g, session, render_template, redirect, url_for, request, jsonify

ALL = {"sales_rep", "account_manager", "sales_manager", "noc_liaison", "executive", "admin"}

CAPS = {
    # field-level access (proposal: pricing / discount approvals visible only to authorised roles)
    "view_pricing":       {"admin", "sales_manager", "account_manager", "executive"},
    "view_pii":           ALL - {"noc_liaison"},
    # CRM writes
    "edit_accounts":      {"admin", "sales_manager", "account_manager"},
    "create_leads":       {"admin", "sales_manager", "account_manager", "sales_rep"},
    "manage_pipeline":    {"admin", "sales_manager", "account_manager"},
    "log_engagement":     {"admin", "sales_manager", "account_manager", "sales_rep"},
    # revenue engines
    "run_crosssell":      {"admin", "sales_manager", "account_manager"},
    "record_usage":       {"admin", "sales_manager", "account_manager", "noc_liaison"},
    "manage_contracts":   {"admin", "sales_manager", "account_manager"},
    "approve_discount":   {"admin", "sales_manager"},
    # governance
    "view_audit":         {"admin", "executive"},
    "manage_integrations": {"admin"},
    "run_jobs":           {"admin"},
    "export_reports":     {"admin", "sales_manager", "executive"},
}


def current_role() -> str:
    """Role of the caller: API (JWT / API-key) callers set g.api_role; browsers use the session."""
    try:
        return getattr(g, "api_role", None) or session.get("role") or ""
    except RuntimeError:        # jobs / CLI / seed run outside a request: trusted system context
        return "admin"


def can(cap: str, role: str = None) -> bool:
    role = role or current_role()
    return role in CAPS.get(cap, set())


def capability_required(cap: str):
    def decorator(view):
        @wraps(view)
        def wrapped(*a, **kw):
            if not session.get("user_id") and not getattr(g, "api_role", None):
                if request.path.startswith("/api/"):
                    return jsonify({"ok": False, "error": "Authentication required"}), 401
                return redirect(url_for("auth.login"))
            if not can(cap):
                if request.path.startswith("/api/") or request.is_json:
                    return jsonify({"ok": False, "error": "Forbidden"}), 403
                return render_template("auth/forbidden.html"), 403
            return view(*a, **kw)
        return wrapped
    return decorator


# ── Field-level masking ───────────────────────────────────────────────────────

LOCK = "🔒 restricted"


def money(value, cap: str = "view_pricing", decimals: int = 0, prefix: str = "K"):
    """Format currency in Zambian Kwacha (K), or a lock label when the role may not see pricing."""
    if not can(cap):
        return LOCK
    if value in (None, ""):
        return "—"
    try:
        return f"{prefix}{float(value):,.{decimals}f}"
    except (TypeError, ValueError):
        return str(value)


def pii(value, cap: str = "view_pii"):
    if not can(cap):
        return "•••• (restricted)"
    return value if value not in (None, "") else "—"


def redact(rows, fields, cap: str = "view_pricing"):
    """Blank pricing fields in API payloads for roles without the capability."""
    if can(cap):
        return rows
    single = isinstance(rows, dict)
    items = [rows] if single else rows
    for r in items:
        for f in fields:
            if f in r:
                r[f] = None
    return rows if not single else items[0]
