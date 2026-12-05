"""CIMS - Customer Information Management System.  OWNER: Person 2."""
import uuid
from flask import Blueprint, render_template, request, redirect, url_for, flash
from app.db import query_all, query_one, execute
from app.utils import api_ok, api_error, audit
from app.modules.auth.routes import login_required, role_required

bp = Blueprint("cims", __name__)

# ── Accounts ─────────────────────────────────────────────────────────────────

@bp.route("/")
@login_required
def index():
    q        = request.args.get("q", "").strip()
    vertical = request.args.get("vertical", "")
    tier     = request.args.get("tier", "")
    status   = request.args.get("status", "")
    region   = request.args.get("region", "")

    sql    = """SELECT a.id, a.company_name, a.tier, a.region, a.status,
                       a.health_score, a.contracted_revenue, v.name AS vertical
                FROM accounts a LEFT JOIN verticals v ON v.id = a.vertical_id
                WHERE 1=1"""
    params = []
    if q:        sql += " AND a.company_name LIKE ?"; params.append(f"%{q}%")
    if vertical: sql += " AND v.name = ?";            params.append(vertical)
    if tier:     sql += " AND a.tier = ?";            params.append(tier)
    if status:   sql += " AND a.status = ?";          params.append(status)
    if region:   sql += " AND a.region = ?";          params.append(region)
    sql += " ORDER BY a.company_name"

    accounts  = query_all(sql, params)
    verticals = query_all("SELECT name FROM verticals ORDER BY name")
    return render_template("cims/index.html", title="Customers (CIMS)",
                           accounts=accounts, verticals=verticals,
                           q=q, vertical=vertical, tier=tier,
                           status=status, region=region)


@bp.route("/accounts/new", methods=["GET", "POST"])
@role_required("account_manager", "sales_manager", "admin")
def account_new():
    verticals = query_all("SELECT * FROM verticals ORDER BY name")
    users     = query_all("SELECT id, full_name FROM users WHERE is_active = 1 ORDER BY full_name")
    if request.method == "POST":
        f = request.form
        new_id = str(uuid.uuid4())
        execute("""INSERT INTO accounts
                     (id, company_name, vertical_id, tier, region, country,
                      website, annual_revenue, contracted_revenue, status, owner_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (new_id, f["company_name"], f.get("vertical_id") or None,
                 f.get("tier","standard"), f.get("region"), f.get("country","Zambia"),
                 f.get("website"), f.get("annual_revenue") or None,
                 f.get("contracted_revenue") or 0, f.get("status","active"),
                 f.get("owner_id") or None))
        audit("create", "account", new_id, {"company_name": f["company_name"]})
        flash(f"{f['company_name']} created.")
        return redirect(url_for("cims.account_detail", account_id=new_id))
    return render_template("cims/account_form.html", title="New Account",
                           account=None, verticals=verticals, users=users)


@bp.route("/accounts/<account_id>")
@login_required
def account_detail(account_id):
    account  = query_one("""SELECT a.*, v.name AS vertical_name
                             FROM accounts a LEFT JOIN verticals v ON v.id=a.vertical_id
                             WHERE a.id=?""", (account_id,))
    if not account: return "Account not found", 404
    contacts = query_all("SELECT * FROM contacts WHERE account_id=? ORDER BY full_name", (account_id,))
    opps     = query_all("""SELECT * FROM opportunities WHERE account_id=?
                             ORDER BY maturity_score DESC""", (account_id,))
    contracts= query_all("""SELECT * FROM contracts WHERE account_id=?
                             ORDER BY expiry_date""", (account_id,))
    events   = query_all("""SELECT * FROM engagement_events WHERE account_id=?
                             ORDER BY event_date DESC LIMIT 10""", (account_id,))
    services = query_all("""SELECT s.*, p.name AS product_name, p.category
                             FROM account_services s JOIN products p ON p.id=s.product_id
                             WHERE s.account_id=?""", (account_id,))
    audit("view", "account", account_id)
    return render_template("cims/account_detail.html", title=account["company_name"],
                           account=account, contacts=contacts, opps=opps,
                           contracts=contracts, events=events, services=services)


@bp.route("/accounts/<account_id>/edit", methods=["GET", "POST"])
@role_required("account_manager", "sales_manager", "admin")
def account_edit(account_id):
    account   = query_one("SELECT * FROM accounts WHERE id=?", (account_id,))
    if not account: return "Account not found", 404
    verticals = query_all("SELECT * FROM verticals ORDER BY name")
    users     = query_all("SELECT id, full_name FROM users WHERE is_active=1 ORDER BY full_name")
    if request.method == "POST":
        f = request.form
        execute("""UPDATE accounts SET company_name=?, vertical_id=?, tier=?, region=?,
                      country=?, website=?, annual_revenue=?, contracted_revenue=?,
                      status=?, health_score=?, owner_id=?, updated_at=datetime('now')
                   WHERE id=?""",
                (f["company_name"], f.get("vertical_id") or None,
                 f.get("tier","standard"), f.get("region"), f.get("country","Zambia"),
                 f.get("website"), f.get("annual_revenue") or None,
                 f.get("contracted_revenue") or 0, f.get("status","active"),
                 f.get("health_score", 70), f.get("owner_id") or None, account_id))
        audit("update", "account", account_id, dict(f))
        flash("Account updated.")
        return redirect(url_for("cims.account_detail", account_id=account_id))
    return render_template("cims/account_form.html", title="Edit Account",
                           account=account, verticals=verticals, users=users)


# ── Contacts ─────────────────────────────────────────────────────────────────

@bp.route("/accounts/<account_id>/contacts/new", methods=["POST"])
@role_required("account_manager", "sales_manager", "admin")
def contact_create(account_id):
    f = request.form
    execute("""INSERT INTO contacts
                 (id, account_id, full_name, job_title, email, phone, decision_role, seniority)
               VALUES (?,?,?,?,?,?,?,?)""",
            (str(uuid.uuid4()), account_id, f["full_name"], f.get("job_title"),
             f.get("email"), f.get("phone"),
             f.get("decision_role","user"), f.get("seniority")))
    audit("create", "contact", account_id, {"name": f["full_name"]})
    flash(f"Contact {f['full_name']} added.")
    return redirect(url_for("cims.account_detail", account_id=account_id))


@bp.route("/contacts/<contact_id>/delete", methods=["POST"])
@role_required("account_manager", "sales_manager", "admin")
def contact_delete(contact_id):
    c = query_one("SELECT account_id FROM contacts WHERE id=?", (contact_id,))
    if not c: return "Not found", 404
    execute("DELETE FROM contacts WHERE id=?", (contact_id,))
    audit("delete", "contact", contact_id)
    flash("Contact removed.")
    return redirect(url_for("cims.account_detail", account_id=c["account_id"]))


# ── API ───────────────────────────────────────────────────────────────────────

@bp.route("/api/accounts")
@login_required
def api_accounts():
    return api_ok(query_all("""SELECT a.id, a.company_name, a.tier, a.status,
                                      a.health_score, a.contracted_revenue, v.name AS vertical
                               FROM accounts a LEFT JOIN verticals v ON v.id=a.vertical_id
                               ORDER BY a.company_name"""))


@bp.route("/api/accounts", methods=["POST"])
@role_required("account_manager", "sales_manager", "admin")
def api_create_account():
    data = request.get_json() or {}
    if not data.get("company_name"):
        return api_error("company_name is required")
    new_id = str(uuid.uuid4())
    execute("""INSERT INTO accounts (id, company_name, vertical_id, tier, region)
               VALUES (?,?,?,?,?)""",
            (new_id, data["company_name"], data.get("vertical_id"),
             data.get("tier","standard"), data.get("region")))
    audit("create", "account", new_id, data)
    return api_ok(query_one("SELECT * FROM accounts WHERE id=?", (new_id,))), 201


@bp.route("/api/accounts/<account_id>/contacts")
@login_required
def api_contacts(account_id):
    return api_ok(query_all("SELECT * FROM contacts WHERE account_id=? ORDER BY full_name",
                            (account_id,)))
