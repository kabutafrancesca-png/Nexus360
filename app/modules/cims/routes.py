"""CIMS - Customer Information Management System.  OWNER: Person 2."""
import uuid
from flask import Blueprint, render_template, request, redirect, url_for, flash
from app.db import query_all, query_one, execute, transaction, like
from app.utils import api_ok, api_error, audit, diff, parse_json
from app.permissions import capability_required, can, redact
from app.modules.auth.routes import login_required
from app.modules.cims import service

bp = Blueprint("cims", __name__)

ACCOUNT_FIELDS = ["company_name", "vertical_id", "parent_account_id", "tier", "region", "country", "website",
                  "annual_revenue", "contracted_revenue", "status", "owner_id", "data_class"]
DATA_CLASSES = ["public", "internal", "pii", "commercially_sensitive"]
ROLES = ["economic_buyer", "technical_evaluator", "champion", "influencer", "blocker", "user"]


def _clean(f):
    def v(k, default=None):
        x = f.get(k)
        return x if x not in (None, "") else default
    return {
        "company_name": (f.get("company_name") or "").strip(), "vertical_id": v("vertical_id"),
        "parent_account_id": v("parent_account_id"), "tier": v("tier", "standard"), "region": v("region"),
        "country": v("country", "Zambia"), "website": v("website"), "annual_revenue": v("annual_revenue"),
        "contracted_revenue": v("contracted_revenue", 0), "status": v("status", "active"),
        "owner_id": v("owner_id"), "data_class": v("data_class", "internal"),
    }


@bp.route("/")
@login_required
def index():
    q, vertical, tier = request.args.get("q", "").strip(), request.args.get("vertical", ""), request.args.get("tier", "")
    status, region = request.args.get("status", ""), request.args.get("region", "")
    sql = """SELECT a.id, a.company_name, a.tier, a.region, a.status, a.health_score, a.contracted_revenue,
                    a.data_class, v.name AS vertical
             FROM accounts a LEFT JOIN verticals v ON v.id = a.vertical_id WHERE 1=1"""
    params = []
    if q:        sql += " AND LOWER(a.company_name) LIKE ?"; params.append(like(q))
    if vertical: sql += " AND v.name = ?";  params.append(vertical)
    if tier:     sql += " AND a.tier = ?";  params.append(tier)
    if status:   sql += " AND a.status = ?"; params.append(status)
    if region:   sql += " AND a.region = ?"; params.append(region)
    sql += " ORDER BY a.company_name"
    return render_template("cims/index.html", title="Customers (CIMS)", accounts=query_all(sql, params),
                           verticals=query_all("SELECT name FROM verticals ORDER BY name"),
                           regions=[r["region"] for r in query_all(
                               "SELECT DISTINCT region FROM accounts WHERE region IS NOT NULL ORDER BY region")],
                           q=q, vertical=vertical, tier=tier, status=status, region=region)


def _form_lookups(exclude_id=None):
    return dict(
        verticals=query_all("SELECT * FROM verticals ORDER BY name"),
        users=query_all("SELECT id, full_name FROM users WHERE is_active = ? ORDER BY full_name", (True,)),
        parents=(query_all("SELECT id, company_name FROM accounts WHERE id != ? ORDER BY company_name", (exclude_id,))
                 if exclude_id else query_all("SELECT id, company_name FROM accounts ORDER BY company_name")),
        data_classes=DATA_CLASSES)


@bp.route("/accounts/new", methods=["GET", "POST"])
@capability_required("edit_accounts")
def account_new():
    if request.method == "POST":
        d = _clean(request.form)
        if not d["company_name"]:
            flash("Company name is required.")
            return redirect(url_for("cims.account_new"))
        new_id = str(uuid.uuid4())
        cols = ["id"] + ACCOUNT_FIELDS
        with transaction():
            execute(f"INSERT INTO accounts ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                    [new_id] + [d[k] for k in ACCOUNT_FIELDS])
            service.refresh_account(new_id)
            audit("create", "account", new_id, {"company_name": d["company_name"]})
        flash(f"{d['company_name']} created.")
        return redirect(url_for("cims.account_detail", account_id=new_id))
    return render_template("cims/account_form.html", title="New Account", account=None, **_form_lookups())


@bp.route("/accounts/<account_id>")
@login_required
def account_detail(account_id):
    account = query_one("""SELECT a.*, v.name AS vertical_name, p.company_name AS parent_name, u.full_name AS owner_name
                           FROM accounts a LEFT JOIN verticals v ON v.id = a.vertical_id
                           LEFT JOIN accounts p ON p.id = a.parent_account_id
                           LEFT JOIN users u ON u.id = a.owner_id WHERE a.id = ?""", (account_id,))
    if not account:
        return "Account not found", 404
    contacts = query_all("SELECT * FROM contacts WHERE account_id = ? ORDER BY full_name", (account_id,))
    detail = parse_json(account.get("score_detail"), {}) or {}
    audit("view", "account", account_id)
    return render_template(
        "cims/account_detail.html", title=account["company_name"], account=account, contacts=contacts,
        tree=service.contact_tree(contacts), roles=ROLES, health=detail.get("health"),
        strategic=detail.get("strategic"),
        opps=query_all("SELECT * FROM opportunities WHERE account_id = ? ORDER BY maturity_score DESC", (account_id,)),
        contracts=query_all("SELECT * FROM contracts WHERE account_id = ? ORDER BY expiry_date", (account_id,)),
        services=query_all("""SELECT s.*, p.name AS product_name, p.category FROM account_services s
                              JOIN products p ON p.id = s.product_id WHERE s.account_id = ?""", (account_id,)),
        timeline=service.timeline(account_id), actions=service.outstanding_actions(account_id),
        subsidiaries=query_all("SELECT id, company_name, status FROM accounts WHERE parent_account_id = ?", (account_id,)),
        upcoming=query_all("""SELECT id, title, event_date, type FROM engagement_events
                              WHERE account_id = ? AND status = 'scheduled' ORDER BY event_date""", (account_id,)))


@bp.route("/accounts/<account_id>/edit", methods=["GET", "POST"])
@capability_required("edit_accounts")
def account_edit(account_id):
    account = query_one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    if not account:
        return "Account not found", 404
    if request.method == "POST":
        d = _clean(request.form)
        if not d["company_name"]:
            flash("Company name is required.")
            return redirect(url_for("cims.account_edit", account_id=account_id))
        if d["parent_account_id"] == account_id:
            d["parent_account_id"] = None
        if not can("approve_discount"):          # classification & ownership are manager-level
            d["data_class"], d["owner_id"] = account["data_class"], account["owner_id"]
        sets = ",".join(f"{k} = ?" for k in ACCOUNT_FIELDS)
        with transaction():
            execute(f"UPDATE accounts SET {sets}, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    [d[k] for k in ACCOUNT_FIELDS] + [account_id])
            service.refresh_account(account_id)      # status flag + health are system-derived (except churned)
            audit("update", "account", account_id, diff(account, d, ACCOUNT_FIELDS))
        flash("Account updated.")
        return redirect(url_for("cims.account_detail", account_id=account_id))
    return render_template("cims/account_form.html", title="Edit Account", account=account,
                           **_form_lookups(account_id))


@bp.route("/accounts/<account_id>/refresh", methods=["POST"])
@capability_required("edit_accounts")
def account_refresh(account_id):
    res = service.refresh_account(account_id)
    if not res:
        return "Not found", 404
    audit("update", "account", account_id, {"action": "health_recomputed", "health": res["health"], "status": res["status"]})
    flash(f"Health recalculated: {res['health']} ({res['status'].replace('_', ' ')}).")
    return redirect(url_for("cims.account_detail", account_id=account_id))


# ── Contacts ─────────────────────────────────────────────────────────────────

def _contact_vals(f):
    g = lambda k: (f.get(k) or None)
    return [(f.get("full_name") or "").strip(), g("job_title"), g("email"), g("phone"),
            f.get("decision_role") if f.get("decision_role") in ROLES else "user", g("seniority"),
            f.get("sentiment") if f.get("sentiment") in ("positive", "neutral", "negative") else "neutral",
            g("reports_to_id")]


@bp.route("/accounts/<account_id>/contacts/new", methods=["POST"])
@capability_required("edit_accounts")
def contact_create(account_id):
    vals = _contact_vals(request.form)
    if not vals[0]:
        flash("Contact name is required.")
        return redirect(url_for("cims.account_detail", account_id=account_id))
    cid = str(uuid.uuid4())
    execute("""INSERT INTO contacts (id, account_id, full_name, job_title, email, phone, decision_role,
                                     seniority, sentiment, reports_to_id)
               VALUES (?,?,?,?,?,?,?,?,?,?)""", [cid, account_id] + vals)
    audit("create", "contact", cid, {"account_id": account_id, "name": vals[0], "data_class": "pii"})
    flash(f"Contact {vals[0]} added.")
    return redirect(url_for("cims.account_detail", account_id=account_id))


@bp.route("/contacts/<contact_id>/update", methods=["POST"])
@capability_required("edit_accounts")
def contact_update(contact_id):
    c = query_one("SELECT * FROM contacts WHERE id = ?", (contact_id,))
    if not c:
        return "Not found", 404
    vals = _contact_vals(request.form)
    if vals[7] == contact_id:
        vals[7] = None
    cols = ["full_name", "job_title", "email", "phone", "decision_role", "seniority", "sentiment", "reports_to_id"]
    execute(f"UPDATE contacts SET {','.join(k + ' = ?' for k in cols)}, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            vals + [contact_id])
    audit("update", "contact", contact_id, diff(c, dict(zip(cols, vals)), cols))
    flash("Contact updated.")
    return redirect(url_for("cims.account_detail", account_id=c["account_id"]))


@bp.route("/contacts/<contact_id>/delete", methods=["POST"])
@capability_required("edit_accounts")
def contact_delete(contact_id):
    c = query_one("SELECT account_id, full_name FROM contacts WHERE id = ?", (contact_id,))
    if not c:
        return "Not found", 404
    with transaction():
        execute("UPDATE contacts SET reports_to_id = NULL WHERE reports_to_id = ?", (contact_id,))
        execute("DELETE FROM contacts WHERE id = ?", (contact_id,))
        audit("delete", "contact", contact_id, {"name": c["full_name"]})
    flash("Contact removed.")
    return redirect(url_for("cims.account_detail", account_id=c["account_id"]))


# ── API (session-authenticated; the token/API-key REST layer lives in /api/v1) ──

@bp.route("/api/accounts")
@login_required
def api_accounts():
    rows = query_all("""SELECT a.id, a.company_name, a.tier, a.status, a.health_score, a.contracted_revenue,
                               v.name AS vertical FROM accounts a LEFT JOIN verticals v ON v.id = a.vertical_id
                        ORDER BY a.company_name""")
    return api_ok(redact(rows, ["contracted_revenue"]))


@bp.route("/api/accounts", methods=["POST"])
@capability_required("edit_accounts")
def api_create_account():
    data = request.get_json(silent=True) or {}
    if not data.get("company_name"):
        return api_error("company_name is required")
    new_id = str(uuid.uuid4())
    execute("INSERT INTO accounts (id, company_name, vertical_id, tier, region) VALUES (?,?,?,?,?)",
            (new_id, data["company_name"], data.get("vertical_id"), data.get("tier", "standard"), data.get("region")))
    audit("create", "account", new_id, data)
    return api_ok(query_one("SELECT * FROM accounts WHERE id = ?", (new_id,))), 201


@bp.route("/api/accounts/<account_id>/contacts")
@login_required
def api_contacts(account_id):
    rows = query_all("SELECT * FROM contacts WHERE account_id = ? ORDER BY full_name", (account_id,))
    if not can("view_pii"):
        redact(rows, ["email", "phone"], "view_pii")
    return api_ok(rows)
