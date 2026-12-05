"""CRM & Pipeline module.  OWNER: Person 3."""
import uuid
from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from app.db import query_all, query_one, execute
from app.utils import api_ok, api_error, audit
from app.modules.auth.routes import login_required, role_required
from app.modules.pipeline.service import recalculate_maturity

bp = Blueprint("pipeline", __name__)

# ── Leads ─────────────────────────────────────────────────────────────────────

@bp.route("/leads")
@login_required
def leads():
    status = request.args.get("status", "")
    sql    = """SELECT l.*, v.name AS vertical_name
                FROM leads l LEFT JOIN verticals v ON v.id=l.vertical_id
                WHERE 1=1"""
    params = []
    if status: sql += " AND l.status=?"; params.append(status)
    sql += " ORDER BY l.created_at DESC"
    rows = query_all(sql, params)
    return render_template("pipeline/leads.html", title="Leads", leads=rows, status=status)


@bp.route("/leads/new", methods=["GET","POST"])
@login_required
def lead_new():
    verticals = query_all("SELECT * FROM verticals ORDER BY name")
    if request.method == "POST":
        f = request.form
        new_id = str(uuid.uuid4())
        execute("""INSERT INTO leads
                     (id,company_name,contact_name,contact_email,contact_phone,
                      vertical_id,source,status,notes,owner_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (new_id, f["company_name"], f.get("contact_name"),
                 f.get("contact_email"), f.get("contact_phone"),
                 f.get("vertical_id") or None, f.get("source"),
                 "new", f.get("notes"), session.get("user_id")))
        audit("create","lead",new_id,{"company":f["company_name"]})
        flash(f"Lead '{f['company_name']}' created.")
        return redirect(url_for("pipeline.leads"))
    return render_template("pipeline/lead_form.html", title="New Lead",
                           lead=None, verticals=verticals)


@bp.route("/leads/<lead_id>/convert", methods=["POST"])
@role_required("account_manager","sales_manager","admin")
def lead_convert(lead_id):
    lead = query_one("SELECT * FROM leads WHERE id=?", (lead_id,))
    if not lead: return "Not found", 404
    acc_id = str(uuid.uuid4())
    execute("""INSERT INTO accounts (id,company_name,vertical_id,tier,status,owner_id)
               VALUES (?,?,?,'standard','active',?)""",
            (acc_id, lead["company_name"], lead["vertical_id"], session.get("user_id")))
    opp_id = str(uuid.uuid4())
    execute("""INSERT INTO opportunities
                 (id,account_id,lead_id,name,stage,maturity,maturity_score,
                  win_probability,amount,weighted_amount,owner_id)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (opp_id, acc_id, lead_id,
             f"{lead['company_name']} - New Opportunity",
             "qualification","bronze",10,15.0,0,0,session.get("user_id")))
    execute("UPDATE leads SET status='converted', converted_account_id=? WHERE id=?",
            (acc_id, lead_id))
    audit("update","lead",lead_id,{"action":"converted","account_id":acc_id})
    flash("Lead converted. Account and opportunity created.")
    return redirect(url_for("cims.account_detail", account_id=acc_id))


# ── Pipeline / Opportunities ──────────────────────────────────────────────────

@bp.route("/")
@login_required
def index():
    stages = ["qualification","discovery","proposal","negotiation","contract_review"]
    board  = {}
    for s in stages:
        board[s] = query_all("""SELECT o.*, a.company_name
                                 FROM opportunities o JOIN accounts a ON a.id=o.account_id
                                 WHERE o.stage=?
                                 ORDER BY o.weighted_amount DESC""", (s,))
    totals = {r["stage"]: r for r in query_all("""
        SELECT stage, COUNT(*) AS n,
               COALESCE(SUM(amount),0) AS total,
               COALESCE(SUM(weighted_amount),0) AS weighted
        FROM opportunities
        WHERE stage NOT IN ('closed_won','closed_lost')
        GROUP BY stage""")}
    return render_template("pipeline/index.html", title="Pipeline",
                           board=board, stages=stages, totals=totals)


@bp.route("/opportunities/new", methods=["GET","POST"])
@role_required("account_manager","sales_manager","admin")
def opp_new():
    accounts = query_all("SELECT id, company_name FROM accounts ORDER BY company_name")
    products = query_all("SELECT * FROM products ORDER BY name")
    users    = query_all("SELECT id, full_name FROM users WHERE is_active=1 ORDER BY full_name")
    if request.method == "POST":
        f      = request.form
        opp_id = str(uuid.uuid4())
        amount = float(f.get("amount") or 0)
        prob   = float(f.get("win_probability") or 15)
        execute("""INSERT INTO opportunities
                     (id,account_id,product_id,name,stage,maturity,maturity_score,
                      win_probability,amount,weighted_amount,expected_close,owner_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (opp_id, f["account_id"], f.get("product_id") or None,
                 f["name"], f.get("stage","qualification"),
                 f.get("maturity","bronze"), int(f.get("maturity_score",10)),
                 prob, amount, round(amount*prob/100,2),
                 f.get("expected_close") or None, f.get("owner_id") or session.get("user_id")))
        audit("create","opportunity",opp_id,{"name":f["name"]})
        flash(f"Opportunity '{f['name']}' created.")
        return redirect(url_for("pipeline.opp_detail", opp_id=opp_id))
    return render_template("pipeline/opp_form.html", title="New Opportunity",
                           opp=None, accounts=accounts, products=products, users=users)


@bp.route("/opportunities/<opp_id>")
@login_required
def opp_detail(opp_id):
    opp     = query_one("""SELECT o.*, a.company_name
                            FROM opportunities o JOIN accounts a ON a.id=o.account_id
                            WHERE o.id=?""", (opp_id,))
    if not opp: return "Not found", 404
    history = query_all("""SELECT h.*, u.full_name AS changed_by_name
                            FROM opportunity_history h
                            LEFT JOIN users u ON u.id=h.changed_by
                            WHERE h.opportunity_id=?
                            ORDER BY h.changed_at DESC""", (opp_id,))
    audit("view","opportunity",opp_id)
    return render_template("pipeline/opp_detail.html", title=opp["name"],
                           opp=opp, history=history)


@bp.route("/opportunities/<opp_id>/stage", methods=["POST"])
@login_required
def opp_stage(opp_id):
    new_stage = request.form.get("stage") or request.get_json(silent=True, force=True).get("stage")
    opp = query_one("SELECT stage FROM opportunities WHERE id=?", (opp_id,))
    if not opp: return api_error("Not found"), 404
    execute("""UPDATE opportunities SET stage=?, last_activity_at=datetime('now'),
               updated_at=datetime('now') WHERE id=?""", (new_stage, opp_id))
    execute("""INSERT INTO opportunity_history (opportunity_id,from_stage,to_stage,reason,changed_by)
               VALUES (?,?,?,'stage change',?)""",
            (opp_id, opp["stage"], new_stage, session.get("user_id")))
    audit("update","opportunity",opp_id,{"stage":new_stage})
    if request.is_json:
        return api_ok({"stage": new_stage})
    return redirect(url_for("pipeline.index"))


# ── API ───────────────────────────────────────────────────────────────────────

@bp.route("/api/opportunities")
@login_required
def api_opps():
    return api_ok(query_all("""
        SELECT o.id, o.name, o.stage, o.maturity, o.amount, o.weighted_amount,
               o.win_probability, a.company_name
        FROM opportunities o JOIN accounts a ON a.id=o.account_id
        WHERE o.stage NOT IN ('closed_won','closed_lost')
        ORDER BY o.weighted_amount DESC"""))


@bp.route("/api/opportunities/<opp_id>/recalculate", methods=["POST"])
@login_required
def api_recalculate(opp_id):
    data  = request.get_json(silent=True) or {}
    delta = int(data.get("delta", 0))
    opp   = recalculate_maturity(opp_id, delta=delta,
                                 reason=data.get("reason","manual"),
                                 changed_by=session.get("user_id"))
    return api_ok(opp)
