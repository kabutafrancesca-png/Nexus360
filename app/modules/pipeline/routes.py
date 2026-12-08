"""CRM & Pipeline module.  OWNER: Person 3 (UI) — logic lives in pipeline/service.py.

HTML routes (server-rendered forms & pages) + the JSON API that powers the
Kanban / Leads / Analytics SPA on the pipeline page.
"""
import uuid
from datetime import datetime, timezone

from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from app.db import query_all, query_one, execute, is_sqlite
from app.utils import api_ok, api_error, audit
from app.permissions import capability_required, can
from app.settings import get_int
from app.modules.auth.routes import login_required, role_required
from app.modules.pipeline import service

bp = Blueprint("pipeline", __name__)

DEFAULT_DORMANT_DAYS = 14


# ── Leads (server pages) ─────────────────────────────────────────────────────

@bp.route("/leads")
@login_required
def leads():
    status = request.args.get("status", "")
    sql = """SELECT l.*, v.name AS vertical_name, u.full_name AS owner_name FROM leads l
             LEFT JOIN verticals v ON v.id = l.vertical_id LEFT JOIN users u ON u.id = l.owner_id WHERE 1=1"""
    params = []
    if status:
        sql += " AND l.status = ?"; params.append(status)
    sql += " ORDER BY l.score DESC, l.created_at DESC"
    return render_template("pipeline/leads.html", title="Leads", leads=query_all(sql, params), status=status,
                           statuses=service.LEAD_STATUSES)


@bp.route("/leads/new", methods=["GET", "POST"])
@capability_required("create_leads")
def lead_new():
    if request.method == "POST":
        try:
            lead = service.create_lead(request.form, session.get("user_id"))
        except ValueError as e:
            flash(f"Could not save lead: {e}")
            return redirect(url_for("pipeline.lead_new"))
        audit("create", "lead", lead["id"], {"company": lead["company_name"], "score": lead["score"]})
        flash(f"Lead '{lead['company_name']}' created (score {lead['score']}).")
        return redirect(url_for("pipeline.leads"))
    return render_template("pipeline/lead_form.html", title="New Lead", lead=None,
                           verticals=query_all("SELECT * FROM verticals ORDER BY name"))


@bp.route("/leads/<lead_id>/status", methods=["POST"])
@capability_required("create_leads")
def lead_status(lead_id):
    st = request.form.get("status")
    if st not in service.LEAD_STATUSES or st == "converted":
        flash("Invalid status.")
    else:
        execute("UPDATE leads SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (st, lead_id))
        audit("update", "lead", lead_id, {"status": st})
    return redirect(url_for("pipeline.leads"))


@bp.route("/leads/<lead_id>/convert", methods=["POST"])
@capability_required("manage_pipeline")
def lead_convert(lead_id):
    try:
        res = service.convert_lead(
            lead_id,
            session.get("user_id"),
            amount=request.form.get("amount") or 0,
            opportunity_name=request.form.get("opportunity_name") or None,
            stage=request.form.get("stage") or "qualification",
        )
    except LookupError:
        return "Not found", 404
    except ValueError as e:
        flash(str(e))
        return redirect(url_for("pipeline.leads"))
    audit("update", "lead", lead_id, {"action": "converted", "account_id": res["account_id"]})
    flash("Lead converted. Account, primary contact and opportunity created.")
    return redirect(url_for("cims.account_detail", account_id=res["account_id"]))


# ── Pipeline SPA page ─────────────────────────────────────────────────────────

@bp.route("/")
@login_required
def index():
    return render_template("pipeline/index.html", title="CRM & Pipeline")


# ── Opportunity pages (server) ────────────────────────────────────────────────

@bp.route("/dormancy/run", methods=["POST"])
@capability_required("manage_pipeline")
def dormancy_run():
    res = service.degrade_dormant_opportunities(changed_by=session.get("user_id"))
    audit("update", "opportunity", None, {"action": "dormancy_run", "degraded": res["degraded"]})
    flash(f"Dormancy check: {res['dormant_found']} dormant (≥{res['threshold_days']}d), {res['degraded']} downgraded.")
    return redirect(url_for("pipeline.index"))


@bp.route("/opportunities/new", methods=["GET", "POST"])
@capability_required("manage_pipeline")
def opp_new():
    if request.method == "POST":
        f = request.form
        try:
            opp = service.create_opportunity(
                f["account_id"], f["name"], amount=f.get("amount") or 0, stage=f.get("stage") or "qualification",
                product_id=f.get("product_id") or None, expected_close=f.get("expected_close") or None,
                owner_id=f.get("owner_id") or session.get("user_id"), changed_by=session.get("user_id"))
        except (ValueError, KeyError) as e:
            flash(f"Could not create opportunity: {e}")
            return redirect(url_for("pipeline.opp_new"))
        audit("create", "opportunity", opp["id"], {"name": opp["name"]})
        flash(f"Opportunity '{opp['name']}' created ({opp['maturity']}, {opp['win_probability']}% win probability).")
        return redirect(url_for("pipeline.opp_detail", opp_id=opp["id"]))
    return render_template("pipeline/opp_form.html", title="New Opportunity", opp=None,
                           accounts=query_all("SELECT id, company_name FROM accounts ORDER BY company_name"),
                           products=query_all("SELECT * FROM products ORDER BY name"),
                           users=query_all("SELECT id, full_name FROM users WHERE is_active = ? ORDER BY full_name", (True,)),
                           preselect=request.args.get("account_id", ""))


@bp.route("/opportunities/<opp_id>")
@login_required
def opp_detail(opp_id):
    opp = query_one("""SELECT o.*, a.company_name, p.name AS product_name FROM opportunities o
                       JOIN accounts a ON a.id = o.account_id LEFT JOIN products p ON p.id = o.product_id
                       WHERE o.id = ?""", (opp_id,))
    if not opp:
        return "Not found", 404
    history = query_all("""SELECT h.*, u.full_name AS changed_by_name FROM opportunity_history h
                           LEFT JOIN users u ON u.id = h.changed_by WHERE h.opportunity_id = ?
                           ORDER BY h.changed_at DESC, h.id DESC""", (opp_id,))
    from app.modules.journey import service as journey
    audit("view", "opportunity", opp_id)
    return render_template(
        "pipeline/opp_detail.html", title=opp["name"], opp=opp, history=history,
        explain=service.explain_opportunity(opp_id), stages=service.OPP_STAGES,
        suggestions=journey.suggest_next_actions(opp["account_id"], opp_id),
        engagements=query_all("""SELECT id, type, title, event_date, status, is_qualifying FROM engagement_events
                                 WHERE opportunity_id = ? ORDER BY event_date DESC""", (opp_id,)),
        contracts=query_all("SELECT id, contract_number, title, status FROM contracts WHERE opportunity_id = ?", (opp_id,)))


@bp.route("/opportunities/<opp_id>/stage", methods=["POST"])
@capability_required("manage_pipeline")
def opp_stage(opp_id):
    body = request.get_json(silent=True) or {}
    new_stage = request.form.get("stage") or body.get("stage")
    if new_stage not in service.OPP_STAGES:
        return api_error("Invalid stage") if request.is_json else (flash("Invalid stage.") or redirect(url_for("pipeline.index")))
    before = query_one("SELECT stage, maturity FROM opportunities WHERE id = ?", (opp_id,))
    if not before:
        return api_error("Not found", 404) if request.is_json else ("Not found", 404)
    res = service.update_opportunity_stage(opp_id, new_stage, changed_by=session.get("user_id"),
                                           lost_reason=request.form.get("lost_reason") or body.get("lost_reason"))
    audit("update", "opportunity", opp_id, {"stage": [before["stage"], new_stage], "maturity": [before["maturity"], res["maturity"]]})
    if request.is_json:
        return api_ok({"stage": new_stage, "maturity": res["maturity"], "win_probability": res["win_probability"]})
    return redirect(request.referrer or url_for("pipeline.index"))


# ═══════════════════════════════════════════════════════════════════════════════
# JSON API (SPA)
# ═══════════════════════════════════════════════════════════════════════════════

def _enrich_opportunity(opp: dict) -> dict:
    row = service.serialize_row(opp)
    days = service.compute_days_inactive(row.get("last_activity_at"))
    is_open = row.get("stage") not in ("closed_won", "closed_lost")
    row["days_since_activity"] = days
    row["is_dormant"] = bool(is_open and days >= get_int("dormant_days", DEFAULT_DORMANT_DAYS))
    return row


def _opp_query():
    return """SELECT o.*, a.company_name, a.tier AS account_tier,
                     p.name AS product_name, u.full_name AS owner_name
              FROM opportunities o
              JOIN accounts a ON a.id = o.account_id
              LEFT JOIN products p ON p.id = o.product_id
              LEFT JOIN users u ON u.id = o.owner_id"""


@bp.route("/api/meta", methods=["GET"])
@login_required
def api_meta():
    return api_ok({
        "accounts": service.serialize_rows(query_all("SELECT id, company_name, tier, status, owner_id FROM accounts ORDER BY company_name")),
        "verticals": service.serialize_rows(query_all("SELECT id, name FROM verticals ORDER BY name")),
        "products": service.serialize_rows(query_all("SELECT id, name, category FROM products ORDER BY name")),
        "users": service.serialize_rows(query_all("SELECT id, full_name, email, role FROM users WHERE is_active = ? ORDER BY full_name", (True,))),
        "stages": list(service.OPP_STAGES),
        "active_stages": list(service.ACTIVE_STAGES),
        "maturities": list(service.MATURITY_TIERS),
        "lead_statuses": list(service.LEAD_STATUSES),
        "lead_sources": list(service.LEAD_SOURCES),
        "dormant_days": get_int("dormant_days", DEFAULT_DORMANT_DAYS),
        "current_user": {"id": session.get("user_id"), "role": session.get("role"),
                         "full_name": session.get("full_name")},
    })


# ── Leads CRUD & conversion ───────────────────────────────────────────────────

_LEAD_SELECT = """SELECT l.*, v.name AS vertical_name, u.full_name AS owner_name,
                         a.company_name AS converted_account_name
                  FROM leads l
                  LEFT JOIN verticals v ON v.id = l.vertical_id
                  LEFT JOIN users u ON u.id = l.owner_id
                  LEFT JOIN accounts a ON a.id = l.converted_account_id"""


@bp.route("/api/leads", methods=["GET"])
@login_required
def api_list_leads():
    status = request.args.get("status", "").strip()
    source = request.args.get("source", "").strip()
    q = request.args.get("q", "").strip()
    if status and status not in service.LEAD_STATUSES:
        return api_error(f"Invalid lead status: {status}")
    clauses, params = [], []
    if status:
        clauses.append("l.status = ?"); params.append(status)
    if source:
        clauses.append("l.source = ?"); params.append(source)
    if q:
        clauses.append("(LOWER(l.company_name) LIKE LOWER(?) OR LOWER(COALESCE(l.contact_name,'')) LIKE LOWER(?) "
                       "OR LOWER(COALESCE(l.contact_email,'')) LIKE LOWER(?))")
        like = f"%{q}%"; params.extend([like, like, like])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = query_all(f"{_LEAD_SELECT} {where} ORDER BY l.score DESC, l.created_at DESC", tuple(params))
    return api_ok(service.serialize_rows(rows))


@bp.route("/api/leads", methods=["POST"])
@login_required
def api_create_lead():
    data = request.get_json(silent=True) or {}
    company_name = (data.get("company_name") or "").strip()
    if not company_name:
        return api_error("company_name is required")
    status = (data.get("status") or "new").strip()
    if status not in service.LEAD_STATUSES:
        return api_error(f"Invalid lead status: {status}")
    try:
        score = int(data.get("score") or 0)
    except (TypeError, ValueError):
        return api_error("score must be an integer")
    score = max(0, min(100, score))
    source = (data.get("source") or "website").strip()
    if source not in service.LEAD_SOURCES:
        return api_error(f"Invalid lead source: {source}")
    lead_id = str(uuid.uuid4())
    execute(
        """INSERT INTO leads (id, company_name, contact_name, contact_email, contact_phone,
                              vertical_id, source, status, score, owner_id, notes)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (lead_id, company_name,
         (data.get("contact_name") or "").strip() or None,
         (data.get("contact_email") or "").strip() or None,
         (data.get("contact_phone") or "").strip() or None,
         int(data["vertical_id"]) if data.get("vertical_id") else None,
         source, status, score,
         data.get("owner_id") or session.get("user_id"),
         (data.get("notes") or "").strip() or None))
    audit("create", "lead", lead_id, {"company_name": company_name, "status": status})
    row = query_one(f"{_LEAD_SELECT} WHERE l.id = ?", (lead_id,))
    return api_ok(service.serialize_row(row)), 201


@bp.route("/api/leads/<lead_id>", methods=["PUT"])
@login_required
def api_update_lead(lead_id):
    lid = str(lead_id)
    existing = query_one("SELECT * FROM leads WHERE id = ?", (lid,))
    if not existing:
        return api_error("Lead not found", 404)
    data = request.get_json(silent=True) or {}
    status = (data.get("status") if "status" in data else existing["status"]).strip()
    if status not in service.LEAD_STATUSES:
        return api_error(f"Invalid lead status: {status}")
    try:
        score = int(data["score"]) if "score" in data and data["score"] is not None else int(existing.get("score") or 0)
    except (TypeError, ValueError):
        return api_error("score must be an integer")
    score = max(0, min(100, score))
    vertical_id = int(data["vertical_id"]) if data.get("vertical_id") else \
        (existing.get("vertical_id") if "vertical_id" not in data else None)
    execute(
        """UPDATE leads SET company_name = ?, contact_name = ?, contact_email = ?, contact_phone = ?,
                            vertical_id = ?, source = ?, status = ?, score = ?, owner_id = ?, notes = ?,
                            updated_at = CURRENT_TIMESTAMP
           WHERE id = ?""",
        ((data.get("company_name") if "company_name" in data else existing["company_name"] or "").strip(),
         data.get("contact_name", existing.get("contact_name")),
         data.get("contact_email", existing.get("contact_email")),
         data.get("contact_phone", existing.get("contact_phone")),
         vertical_id,
         data.get("source", existing.get("source")),
         status, score,
         data.get("owner_id", existing.get("owner_id")),
         data.get("notes", existing.get("notes")), lid))
    audit("update", "lead", lid, {"status": [existing["status"], status]})
    row = query_one(f"{_LEAD_SELECT} WHERE l.id = ?", (lid,))
    return api_ok(service.serialize_row(row))


@bp.route("/api/leads/<lead_id>", methods=["DELETE"])
@role_required("account_manager", "sales_manager")
def api_delete_lead(lead_id):
    lid = str(lead_id)
    existing = query_one("SELECT id, company_name FROM leads WHERE id = ?", (lid,))
    if not existing:
        return api_error("Lead not found", 404)
    execute("DELETE FROM leads WHERE id = ?", (lid,))
    audit("delete", "lead", lid, {"company_name": existing["company_name"]})
    return api_ok({"deleted": lid})


@bp.route("/api/leads/<lead_id>/convert", methods=["POST"])
@login_required
def api_convert_lead(lead_id):
    lid = str(lead_id)
    lead = query_one("SELECT * FROM leads WHERE id = ?", (lid,))
    if not lead:
        return api_error("Lead not found", 404)
    if lead["status"] == "converted":
        return api_error("Lead is already converted")
    data = request.get_json(silent=True) or {}
    existing_account_id = (data.get("existing_account_id") or "").strip() or None
    opp_name = (data.get("opportunity_name") or f"{lead['company_name']} - New Opportunity").strip()
    stage = (data.get("stage") or "qualification").strip()
    if stage not in service.OPP_STAGES:
        return api_error(f"Invalid stage: {stage}")
    try:
        amount = float(data.get("amount") or 0)
    except (TypeError, ValueError):
        return api_error("amount must be numeric")
    if amount < 0:
        return api_error("amount cannot be negative")
    owner_id = data.get("owner_id") or lead.get("owner_id") or session.get("user_id")
    created_account = False

    if existing_account_id:
        acc = query_one("SELECT * FROM accounts WHERE id = ?", (existing_account_id,))
        if not acc:
            return api_error("Selected existing account was not found", 404)
        account_id = str(acc["id"])
    else:
        account_id = str(uuid.uuid4())
        execute(
            """INSERT INTO accounts (id, company_name, vertical_id, tier, region, status, owner_id)
               VALUES (?,?,?,?,?,'active',?)""",
            (account_id, lead["company_name"], lead.get("vertical_id"),
             (data.get("tier") or "standard").strip(), (data.get("region") or "Lusaka").strip(), owner_id))
        created_account = True

    if lead.get("contact_name"):
        execute(
            """INSERT INTO contacts (id, account_id, full_name, email, phone, decision_role)
               VALUES (?,?,?,?,?,'champion')""",
            (str(uuid.uuid4()), account_id, lead["contact_name"],
             lead.get("contact_email"), lead.get("contact_phone")))

    opp = service.create_opportunity(
        account_id, opp_name, amount=amount, stage=stage,
        product_id=data.get("product_id"), lead_id=lid,
        expected_close=data.get("expected_close"), owner_id=owner_id,
        reason="converted from lead", changed_by=session.get("user_id"))
    acc = query_one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    execute("UPDATE leads SET status = 'converted', converted_account_id = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (account_id, lid))
    audit("convert", "lead", lid, {"account_id": account_id, "created_account": created_account,
                                   "opportunity_id": opp["id"]})
    return api_ok({"lead_id": lid, "created_account": created_account,
                   "account": service.serialize_row(acc), "opportunity": service.serialize_row(opp)}), 201


# ── Opportunities & Kanban ────────────────────────────────────────────────────

@bp.route("/api/opportunities", methods=["GET"])
@login_required
def api_list_opportunities():
    stage = request.args.get("stage", "").strip()
    maturity = request.args.get("maturity", "").strip()
    account_id = request.args.get("account_id", "").strip()
    owner_id = request.args.get("owner_id", "").strip()
    q = request.args.get("q", "").strip()
    if stage and stage not in service.OPP_STAGES:
        return api_error(f"Invalid stage: {stage}")
    if maturity and maturity not in service.MATURITY_TIERS:
        return api_error(f"Invalid maturity: {maturity}")
    clauses, params = [], []
    if stage:
        clauses.append("o.stage = ?"); params.append(stage)
    if maturity:
        clauses.append("o.maturity = ?"); params.append(maturity)
    if account_id:
        clauses.append("o.account_id = ?"); params.append(account_id)
    if owner_id:
        clauses.append("o.owner_id = ?"); params.append(owner_id)
    if q:
        clauses.append("(LOWER(o.name) LIKE LOWER(?) OR LOWER(a.company_name) LIKE LOWER(?))")
        like = f"%{q}%"; params.extend([like, like])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = query_all(f"{_opp_query()} {where} ORDER BY o.updated_at DESC, o.created_at DESC", tuple(params))
    return api_ok([_enrich_opportunity(r) for r in rows])


@bp.route("/api/opportunities", methods=["POST"])
@login_required
def api_create_opportunity():
    data = request.get_json(silent=True) or {}
    account_id = (data.get("account_id") or "").strip()
    name = (data.get("name") or "").strip()
    stage = (data.get("stage") or "qualification").strip()
    if not account_id:
        return api_error("account_id is required")
    if not name:
        return api_error("name is required")
    if stage not in service.OPP_STAGES:
        return api_error(f"Invalid stage: {stage}")
    if not query_one("SELECT id FROM accounts WHERE id = ?", (account_id,)):
        return api_error("Account not found", 404)
    try:
        amount = float(data.get("amount") or 0)
    except (TypeError, ValueError):
        return api_error("amount must be numeric")
    if amount < 0:
        return api_error("amount cannot be negative")
    opp = service.create_opportunity(
        account_id, name, amount=amount, stage=stage,
        product_id=data.get("product_id"), lead_id=data.get("lead_id"),
        expected_close=data.get("expected_close"),
        owner_id=data.get("owner_id") or session.get("user_id"),
        reason="created manually", changed_by=session.get("user_id"))
    audit("create", "opportunity", opp["id"], {"name": name, "stage": stage, "amount": amount})
    row = query_one(f"{_opp_query()} WHERE o.id = ?", (opp["id"],))
    return api_ok(_enrich_opportunity(row)), 201


@bp.route("/api/opportunities/<opp_id>", methods=["GET"])
@login_required
def api_get_opportunity(opp_id):
    oid = str(opp_id)
    opp = query_one(f"{_opp_query()} WHERE o.id = ?", (oid,))
    if not opp:
        return api_error("Opportunity not found", 404)
    payload = _enrich_opportunity(opp)
    payload["history"] = service.serialize_rows(query_all(
        """SELECT h.*, u.full_name AS changed_by_name FROM opportunity_history h
           LEFT JOIN users u ON u.id = h.changed_by
           WHERE h.opportunity_id = ? ORDER BY h.changed_at DESC, h.id DESC""", (oid,)))
    payload["engagements"] = service.serialize_rows(query_all(
        """SELECT e.*, u.full_name AS facilitator_name FROM engagement_events e
           LEFT JOIN users u ON u.id = e.facilitator_id
           WHERE e.opportunity_id = ? ORDER BY e.event_date DESC""", (oid,)))
    return api_ok(payload)


@bp.route("/api/opportunities/<opp_id>", methods=["PUT"])
@login_required
def api_update_opportunity(opp_id):
    oid = str(opp_id)
    existing = query_one("SELECT * FROM opportunities WHERE id = ?", (oid,))
    if not existing:
        return api_error("Opportunity not found", 404)
    data = request.get_json(silent=True) or {}
    name = (data.get("name") if "name" in data else existing["name"] or "").strip()
    if not name:
        return api_error("name is required")
    account_id = str(data.get("account_id") or existing["account_id"])
    if not query_one("SELECT id FROM accounts WHERE id = ?", (account_id,)):
        return api_error("Account not found", 404)
    try:
        amount = float(data["amount"]) if "amount" in data and data["amount"] is not None else float(existing["amount"] or 0)
    except (TypeError, ValueError):
        return api_error("amount must be numeric")
    if amount < 0:
        return api_error("amount cannot be negative")
    product_id = (int(data["product_id"]) if data.get("product_id") else
                  (None if "product_id" in data else existing.get("product_id")))
    expected_close = (data.get("expected_close") or None) if "expected_close" in data else existing.get("expected_close")
    execute("""UPDATE opportunities SET name = ?, account_id = ?, product_id = ?, amount = ?,
                                         expected_close = ?, owner_id = ?,
                                         last_activity_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
               WHERE id = ?""",
            (name, account_id, product_id, amount, expected_close,
             data.get("owner_id", existing.get("owner_id")), oid))
    service.recalculate_maturity(oid, reason="opportunity updated",
                                 changed_by=session.get("user_id"), touch_activity=True)
    audit("update", "opportunity", oid, {"name": name, "amount": amount})
    row = query_one(f"{_opp_query()} WHERE o.id = ?", (oid,))
    return api_ok(_enrich_opportunity(row))


@bp.route("/api/opportunities/<opp_id>/stage", methods=["PATCH"])
@login_required
def api_move_stage(opp_id):
    oid = str(opp_id)
    data = request.get_json(silent=True) or {}
    new_stage = (data.get("stage") or "").strip()
    if new_stage not in service.OPP_STAGES:
        return api_error(f"Invalid stage: {new_stage}")
    updated = service.update_opportunity_stage(
        oid, new_stage, changed_by=session.get("user_id"),
        lost_reason=(data.get("lost_reason") or "").strip() or None,
        reason=(data.get("reason") or "kanban move").strip())
    if not updated:
        return api_error("Opportunity not found", 404)
    audit("stage_change", "opportunity", oid,
          {"stage": [updated.get("previous_stage"), new_stage],
           "maturity": [updated.get("previous_maturity"), updated.get("maturity")]})
    row = query_one(f"{_opp_query()} WHERE o.id = ?", (oid,))
    return api_ok(_enrich_opportunity(row))


@bp.route("/api/opportunities/<opp_id>/recalculate", methods=["POST"])
@login_required
def api_recalculate_opportunity(opp_id):
    oid = str(opp_id)
    data = request.get_json(silent=True) or {}
    res = service.recalculate_maturity(
        oid, reason=(data.get("reason") or "manual recalculate").strip(),
        changed_by=session.get("user_id"), touch_activity=True)
    if not res:
        return api_error("Opportunity not found", 404)
    audit("recalculate", "opportunity", oid,
          {"maturity": [res.get("previous_maturity"), res.get("maturity")],
           "score": [res.get("previous_score"), res.get("maturity_score")]})
    return api_ok(res)


@bp.route("/api/opportunities/<opp_id>", methods=["DELETE"])
@role_required("sales_manager")
def api_delete_opportunity(opp_id):
    oid = str(opp_id)
    existing = query_one("SELECT id, name FROM opportunities WHERE id = ?", (oid,))
    if not existing:
        return api_error("Opportunity not found", 404)
    execute("DELETE FROM opportunities WHERE id = ?", (oid,))
    audit("delete", "opportunity", oid, {"name": existing["name"]})
    return api_ok({"deleted": oid})


# ── Analytics & dormancy ───────────────────────────────────────────────────────

@bp.route("/api/analytics", methods=["GET"])
@login_required
def api_analytics():
    opps = query_all(f"""{_opp_query()}""")
    leads = query_all("SELECT id, status FROM leads")
    summary_rows = service.serialize_rows(query_all("SELECT * FROM v_pipeline_summary"))

    open_opps = [o for o in opps if o["stage"] not in ("closed_won", "closed_lost")]
    won_opps = [o for o in opps if o["stage"] == "closed_won"]
    lost_opps = [o for o in opps if o["stage"] == "closed_lost"]

    total_pipeline = round(sum(float(o.get("amount") or 0) for o in open_opps), 2)
    weighted_pipeline = round(sum(float(o.get("weighted_amount") or 0) for o in open_opps), 2)
    won_value = round(sum(float(o.get("amount") or 0) for o in won_opps), 2)
    closed_count = len(won_opps) + len(lost_opps)
    win_rate = round((len(won_opps) / closed_count) * 100.0, 1) if closed_count else 0.0

    now = datetime.now(timezone.utc)
    dormant_days = get_int("dormant_days", DEFAULT_DORMANT_DAYS)
    dormant_opps = []
    for o in open_opps:
        days = service.compute_days_inactive(o.get("last_activity_at"), now=now)
        if days >= dormant_days:
            item = service.serialize_row(o)
            item["days_since_activity"] = days
            dormant_opps.append(item)
    dormant_opps.sort(key=lambda x: x["days_since_activity"], reverse=True)

    stage_map = {s: {"stage": s, "count": 0, "total_amount": 0.0, "weighted_amount": 0.0}
                 for s in service.OPP_STAGES}
    for o in opps:
        s = o["stage"]
        if s in stage_map:
            stage_map[s]["count"] += 1
            stage_map[s]["total_amount"] = round(stage_map[s]["total_amount"] + float(o.get("amount") or 0), 2)
            stage_map[s]["weighted_amount"] = round(stage_map[s]["weighted_amount"] + float(o.get("weighted_amount") or 0), 2)

    maturity_map = {m: {"maturity": m, "deals": 0, "total_amount": 0.0, "weighted_amount": 0.0}
                    for m in service.MATURITY_TIERS}
    for r in summary_rows:
        m = r.get("maturity")
        if m in maturity_map:
            maturity_map[m]["deals"] += int(r.get("deals") or 0)
            maturity_map[m]["total_amount"] = round(maturity_map[m]["total_amount"] + float(r.get("total_amount") or 0), 2)
            maturity_map[m]["weighted_amount"] = round(maturity_map[m]["weighted_amount"] + float(r.get("weighted_amount") or 0), 2)

    lead_count = len(leads)
    converted_leads = sum(1 for l in leads if l["status"] == "converted")
    lead_conversion_rate = round((converted_leads / lead_count) * 100.0, 1) if lead_count else 0.0

    recent_history = service.serialize_rows(query_all(
        """SELECT h.*, o.name AS opportunity_name, a.company_name, u.full_name AS changed_by_name
           FROM opportunity_history h
           JOIN opportunities o ON o.id = h.opportunity_id
           JOIN accounts a ON a.id = o.account_id
           LEFT JOIN users u ON u.id = h.changed_by
           ORDER BY h.changed_at DESC, h.id DESC
           LIMIT 20"""))
    return api_ok({
        "kpis": {"open_count": len(open_opps), "total_pipeline": total_pipeline,
                 "weighted_pipeline": weighted_pipeline, "won_count": len(won_opps),
                 "won_value": won_value, "lost_count": len(lost_opps), "win_rate": win_rate,
                 "dormant_count": len(dormant_opps), "lead_count": lead_count,
                 "converted_lead_count": converted_leads, "lead_conversion_rate": lead_conversion_rate},
        "by_stage": [stage_map[s] for s in service.OPP_STAGES],
        "by_maturity": [maturity_map[m] for m in service.MATURITY_TIERS],
        "dormant_opportunities": dormant_opps,
        "recent_history": recent_history,
    })


@bp.route("/api/dormancy/run", methods=["POST"])
@role_required("account_manager", "sales_manager")
def api_run_dormancy():
    data = request.get_json(silent=True) or {}
    try:
        days = int(data.get("dormant_days") or get_int("dormant_days", DEFAULT_DORMANT_DAYS))
    except (TypeError, ValueError):
        return api_error("dormant_days must be an integer")
    result = service.degrade_dormant_opportunities(dormant_days=days, changed_by=session.get("user_id"))
    audit("dormancy_check", "opportunity", None,
          {"threshold_days": result["threshold_days"], "dormant_found": result["dormant_found"],
           "degraded": result["degraded"]})
    return api_ok(result)
