"""Contract Management.  OWNER: Person 5."""
import uuid, secrets
from flask import (Blueprint, render_template, request,
                   redirect, url_for, flash, session)
from app.db import query_all, query_one, execute
from app.utils import api_ok, api_error, audit
from app.modules.auth.routes import login_required, role_required

bp = Blueprint("contracts", __name__)

# ── List / Dashboard ──────────────────────────────────────────────────────────

@bp.route("/")
@login_required
def index():
    status = request.args.get("status", "")
    q      = request.args.get("q", "").strip()
    sql    = """SELECT c.*, a.company_name
                FROM contracts c JOIN accounts a ON a.id=c.account_id
                WHERE 1=1"""
    params = []
    if status: sql += " AND c.status=?";           params.append(status)
    if q:      sql += " AND (c.title LIKE ? OR c.contract_number LIKE ? OR a.company_name LIKE ?)"; params += [f"%{q}%"]*3
    sql += " ORDER BY c.expiry_date"
    contracts = query_all(sql, params)

    # Renewal alerts
    renewals = query_all("""
        SELECT c.*, a.company_name,
               CAST(julianday(c.expiry_date)-julianday('now') AS INTEGER) AS days_left
        FROM   contracts c JOIN accounts a ON a.id=c.account_id
        WHERE  c.status='active'
          AND  c.expiry_date <= date('now','+180 days')
          AND  c.expiry_date >= date('now')
        ORDER  BY c.expiry_date""")

    audit("view", "contracts_list")
    return render_template("contracts/index.html", title="Contracts",
                           contracts=contracts, renewals=renewals,
                           status=status, q=q)


# ── Create contract ───────────────────────────────────────────────────────────

@bp.route("/new", methods=["GET","POST"])
@role_required("account_manager","sales_manager","admin")
def new():
    accounts  = query_all("SELECT id, company_name FROM accounts ORDER BY company_name")
    templates = query_all("SELECT * FROM contract_templates WHERE is_active=1")
    opps      = query_all("""SELECT o.id, o.name, a.company_name
                              FROM opportunities o JOIN accounts a ON a.id=o.account_id
                              WHERE o.stage IN ('contract_review','negotiation')
                              ORDER BY a.company_name""")
    if request.method == "POST":
        f         = request.form
        c_id      = str(uuid.uuid4())
        c_num     = f"NX-{uuid.uuid4().hex[:6].upper()}"
        execute("""INSERT INTO contracts
                     (id,account_id,opportunity_id,template_id,contract_number,
                      title,type,status,effective_date,expiry_date,
                      annual_value,currency,auto_renew,owner_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (c_id, f["account_id"],
                 f.get("opportunity_id") or None,
                 f.get("template_id") or None,
                 c_num, f["title"],
                 f.get("type","msa"), "draft",
                 f.get("effective_date") or None,
                 f.get("expiry_date") or None,
                 f.get("annual_value") or None,
                 f.get("currency","USD"),
                 1 if f.get("auto_renew") else 0,
                 session.get("user_id")))
        audit("create","contract",c_id,{"title":f["title"]})
        flash(f"Contract '{f['title']}' created.")
        return redirect(url_for("contracts.detail", contract_id=c_id))
    return render_template("contracts/contract_form.html", title="New Contract",
                           contract=None, accounts=accounts,
                           templates=templates, opps=opps)


# ── Detail ────────────────────────────────────────────────────────────────────

@bp.route("/<contract_id>")
@login_required
def detail(contract_id):
    contract = query_one("""SELECT c.*, a.company_name
                             FROM contracts c JOIN accounts a ON a.id=c.account_id
                             WHERE c.id=?""", (contract_id,))
    if not contract: return "Not found", 404
    signatories = query_all("""SELECT * FROM contract_signatories
                                WHERE contract_id=? ORDER BY sign_order, full_name""",
                            (contract_id,))
    versions    = query_all("""SELECT cv.*, u.full_name AS created_by_name
                                FROM contract_versions cv
                                LEFT JOIN users u ON u.id=cv.created_by
                                WHERE cv.contract_id=?
                                ORDER BY cv.version_no DESC""", (contract_id,))
    contacts    = query_all("""SELECT c.id, c.full_name, c.email, c.job_title
                                FROM contacts c
                                JOIN accounts a ON a.id=c.account_id
                                WHERE a.id=?""", (contract["account_id"],))
    users       = query_all("SELECT id, full_name, email FROM users WHERE is_active=1")
    audit("view","contract",contract_id)
    return render_template("contracts/detail.html", title=contract["title"],
                           contract=contract, signatories=signatories,
                           versions=versions, contacts=contacts, users=users)


# ── Status transitions ────────────────────────────────────────────────────────

@bp.route("/<contract_id>/status", methods=["POST"])
@role_required("account_manager","sales_manager","admin")
def set_status(contract_id):
    new_status = request.form.get("status")
    allowed    = ["draft","in_review","pending_signature","active","terminated"]
    if new_status not in allowed:
        flash("Invalid status."); return redirect(url_for("contracts.detail", contract_id=contract_id))
    execute("UPDATE contracts SET status=?, updated_at=datetime('now') WHERE id=?",
            (new_status, contract_id))
    audit("update","contract",contract_id,{"status":new_status})

    # If going active, schedule renewal alerts
    if new_status == "active":
        _schedule_renewal_alerts(contract_id)

    flash(f"Status updated to {new_status}.")
    return redirect(url_for("contracts.detail", contract_id=contract_id))


# ── E-Signature ───────────────────────────────────────────────────────────────

@bp.route("/<contract_id>/signatories/add", methods=["POST"])
@role_required("account_manager","sales_manager","admin")
def add_signatory(contract_id):
    f          = request.form
    token      = secrets.token_urlsafe(32)
    sig_id     = str(uuid.uuid4())
    execute("""INSERT INTO contract_signatories
                 (id,contract_id,contact_id,user_id,full_name,email,sign_order,sign_token)
               VALUES (?,?,?,?,?,?,?,?)""",
            (sig_id, contract_id,
             f.get("contact_id") or None,
             f.get("user_id") or None,
             f["full_name"], f["email"],
             int(f.get("sign_order", 1)), token))
    audit("create","signatory",sig_id,{"email":f["email"]})
    flash(f"Signatory {f['full_name']} added.")
    return redirect(url_for("contracts.detail", contract_id=contract_id))


@bp.route("/sign/<token>", methods=["GET","POST"])
def sign_page(token):
    """Public signing page — no login required (token is the auth)."""
    sig = query_one("""SELECT s.*, c.title AS contract_title, c.id AS contract_id,
                               a.company_name
                        FROM contract_signatories s
                        JOIN contracts c ON c.id=s.contract_id
                        JOIN accounts  a ON a.id=c.account_id
                        WHERE s.sign_token=?""", (token,))
    if not sig: return "Invalid or expired signing link.", 404
    if sig["status"] != "pending":
        return render_template("contracts/sign_done.html", sig=sig)

    if request.method == "POST":
        signature_data = request.form.get("signature_data","")
        execute("""UPDATE contract_signatories
                   SET status='signed', signed_at=datetime('now'),
                       signature_data=?, sign_token=NULL
                   WHERE id=?""", (signature_data, sig["id"]))
        audit("update","signatory",sig["id"],{"status":"signed"})
        _check_all_signed(sig["contract_id"])
        return render_template("contracts/sign_done.html", sig=sig)

    return render_template("contracts/sign_page.html", sig=sig)


@bp.route("/<contract_id>/signatories/<sig_id>/resend", methods=["POST"])
@role_required("account_manager","sales_manager","admin")
def resend_link(contract_id, sig_id):
    new_token = secrets.token_urlsafe(32)
    execute("UPDATE contract_signatories SET sign_token=? WHERE id=?",
            (new_token, sig_id))
    flash("Signing link regenerated.")
    return redirect(url_for("contracts.detail", contract_id=contract_id))


# ── API ───────────────────────────────────────────────────────────────────────

@bp.route("/api/renewals")
@login_required
def api_renewals():
    return api_ok(query_all("""
        SELECT c.id, c.contract_number, c.title, c.expiry_date, c.annual_value,
               a.company_name,
               CAST(julianday(c.expiry_date)-julianday('now') AS INTEGER) AS days_left
        FROM   contracts c JOIN accounts a ON a.id=c.account_id
        WHERE  c.status='active'
          AND  c.expiry_date <= date('now','+180 days')
          AND  c.expiry_date >= date('now')
        ORDER  BY c.expiry_date"""))


# ── Helpers ───────────────────────────────────────────────────────────────────

def _schedule_renewal_alerts(contract_id):
    contract = query_one("SELECT expiry_date FROM contracts WHERE id=?", (contract_id,))
    if not contract or not contract["expiry_date"]:
        return
    for days in [180, 90, 60, 30]:
        execute("""INSERT OR IGNORE INTO renewal_alerts (id, contract_id, days_before)
                   VALUES (?,?,?)""",
                (str(uuid.uuid4()), contract_id, days))


def _check_all_signed(contract_id):
    pending = query_one("""SELECT COUNT(*) AS n FROM contract_signatories
                            WHERE contract_id=? AND status='pending'""", (contract_id,))
    if pending and pending["n"] == 0:
        execute("""UPDATE contracts SET status='active', updated_at=datetime('now')
                   WHERE id=? AND status='pending_signature'""", (contract_id,))
        _schedule_renewal_alerts(contract_id)
