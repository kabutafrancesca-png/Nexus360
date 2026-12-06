"""VSI & ABM Engine.  OWNER: Person 4."""
import uuid
from flask import Blueprint, render_template, request, redirect, url_for, flash
from app.db import query_all, query_one, execute
from app.utils import api_ok, audit, parse_json
from app.permissions import capability_required, can, redact
from app.modules.auth.routes import login_required
from app.modules.vsi import service

bp = Blueprint("vsi", __name__)


@bp.route("/")
@login_required
def index():
    sectors = service.sector_metrics()
    audit("view", "vsi_dashboard")
    return render_template("vsi/index.html", title="VSI & ABM", sectors=sectors, top_accs=service.top_accounts(20))


@bp.route("/recalculate", methods=["POST"])
@capability_required("edit_accounts")
def recalculate():
    n = service.compute_strategic_scores()
    service.take_snapshot()
    audit("update", "account", None, {"action": "strategic_scores_recomputed", "accounts": n})
    flash(f"Strategic scores recalculated for {n} accounts and sector snapshot saved.")
    return redirect(url_for("vsi.index"))


@bp.route("/account/<account_id>")
@login_required
def account_map(account_id):
    account = query_one("""SELECT a.*, v.name AS vertical_name FROM accounts a LEFT JOIN verticals v ON v.id = a.vertical_id
                           WHERE a.id = ?""", (account_id,))
    if not account:
        return "Not found", 404
    graph = service.committee_graph(account_id)
    if not can("view_pii"):
        for n in graph["nodes"]:
            n["email"] = n["phone"] = None
    audit("view", "account_map", account_id)
    return render_template(
        "vsi/account_map.html", title=f"ABM — {account['company_name']}", account=account, graph=graph,
        group=service.account_group(account_id), objectives=service.ROLE_OBJECTIVES,
        strategic=(parse_json(account.get("score_detail"), {}) or {}).get("strategic"),
        white_space=query_all("SELECT * FROM white_space WHERE account_id = ? ORDER BY status, est_value DESC", (account_id,)),
        suggestions=service.detect_white_space(account_id),
        opps=query_all("""SELECT o.*, p.name AS product_name FROM opportunities o LEFT JOIN products p ON p.id = o.product_id
                          WHERE o.account_id = ? AND o.stage NOT IN ('closed_won','closed_lost')""", (account_id,)))


@bp.route("/account/<account_id>/white-space", methods=["POST"])
@capability_required("edit_accounts")
def white_space_add(account_id):
    desc = (request.form.get("description") or "").strip()
    if not desc:
        flash("Description is required.")
        return redirect(url_for("vsi.account_map", account_id=account_id))
    wid = str(uuid.uuid4())
    execute("INSERT INTO white_space (id, account_id, description, est_value, status) VALUES (?,?,?,?,?)",
            (wid, account_id, desc, request.form.get("est_value") or None, "open"))
    audit("create", "white_space", wid, {"account_id": account_id, "description": desc})
    flash("White-space opportunity recorded.")
    return redirect(url_for("vsi.account_map", account_id=account_id))


@bp.route("/white-space/<wid>/status", methods=["POST"])
@capability_required("edit_accounts")
def white_space_status(wid):
    w = query_one("SELECT account_id FROM white_space WHERE id = ?", (wid,))
    if not w:
        return "Not found", 404
    st = "closed" if request.form.get("status") == "closed" else "open"
    execute("UPDATE white_space SET status = ? WHERE id = ?", (st, wid))
    audit("update", "white_space", wid, {"status": st})
    return redirect(url_for("vsi.account_map", account_id=w["account_id"]))


# ── API ───────────────────────────────────────────────────────────────────────

@bp.route("/api/vertical-revenue")
@login_required
def api_vertical_revenue():
    rows = service.sector_metrics()
    return api_ok(redact(rows, ["revenue", "pipeline", "expansion"]))


@bp.route("/api/sector-heatmap")
@login_required
def api_heatmap():
    return api_ok(service.sector_metrics())


@bp.route("/api/top-accounts")
@login_required
def api_top_accounts():
    return api_ok(redact(service.top_accounts(), ["contracted_revenue"]))


@bp.route("/api/committee/<account_id>")
@login_required
def api_committee(account_id):
    return api_ok(service.committee_graph(account_id))
