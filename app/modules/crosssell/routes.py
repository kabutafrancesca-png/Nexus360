"""Cross-Sell & Upsell Engine.  OWNER: Person 4/5."""
from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from app.db import query_all, query_one, execute
from app.utils import api_ok, api_error, audit
from app.permissions import capability_required, can, redact
from app.modules.auth.routes import login_required
from app.modules.crosssell import engine
from app.modules.pipeline import service as pipeline_service

bp = Blueprint("crosssell", __name__)


@bp.route("/")
@login_required
def index():
    recs = query_all("""SELECT r.*, a.company_name, p.name AS product_name, p.category FROM recommendations r
                        JOIN accounts a ON a.id = r.account_id JOIN products p ON p.id = r.product_id
                        WHERE r.status = 'suggested' ORDER BY r.priority_score DESC""")
    alerts = []
    all_accounts = query_all("SELECT id, company_name FROM accounts WHERE status != 'churned' ORDER BY company_name")
    rec_account_ids = {r["account_id"] for r in recs}
    for a in all_accounts:
        for u in engine.usage_summary(a["id"]):
            if u["status"] in ("threshold", "approaching"):
                alerts.append(dict(u, account_id=a["id"], company_name=a["company_name"]))
    # accounts with no current recommendations (new accounts, no usage data yet)
    no_recs = [a for a in all_accounts if a["id"] not in rec_account_ids]
    audit("view", "crosssell_dashboard")
    return render_template("crosssell/index.html", title="Cross-Sell Engine", recs=recs, roi=engine.roi_summary(),
                           alerts=alerts[:12], rules=engine.RULES, no_recs=no_recs)


@bp.route("/run/<account_id>", methods=["POST"])
@capability_required("run_crosssell")
def run_engine(account_id):
    r = engine.run_rules(account_id)
    from app.modules.cims import service as cims
    cims.refresh_account(account_id)
    flash(f"Engine ran — {r['created']} new, {r['updated']} refreshed, {r['removed']} expired recommendation(s).")
    return redirect(url_for("crosssell.account_view", account_id=account_id))


@bp.route("/run-all", methods=["POST"])
@capability_required("run_crosssell")
def run_all():
    t = engine.run_all()
    flash(f"Engine ran on {t['accounts']} accounts — {t['created']} new, {t['updated']} refreshed, {t['removed']} expired.")
    return redirect(url_for("crosssell.index"))


@bp.route("/account/<account_id>")
@login_required
def account_view(account_id):
    account = query_one("""SELECT a.*, v.name AS vertical_name FROM accounts a LEFT JOIN verticals v ON v.id = a.vertical_id
                           WHERE a.id = ?""", (account_id,))
    if not account:
        return "Not found", 404
    audit("view", "crosssell_account", account_id)
    return render_template(
        "crosssell/account_view.html", title=f"Cross-Sell — {account['company_name']}", account=account,
        usage=engine.usage_summary(account_id),
        recs=query_all("""SELECT r.*, p.name AS product_name, p.category FROM recommendations r JOIN products p ON p.id = r.product_id
                          WHERE r.account_id = ? ORDER BY CASE r.status WHEN 'suggested' THEN 0 WHEN 'accepted' THEN 1 ELSE 2 END,
                          r.priority_score DESC""", (account_id,)),
        services=query_all("""SELECT s.*, p.name AS product_name FROM account_services s JOIN products p ON p.id = s.product_id
                              WHERE s.account_id = ? AND s.is_active = ?""", (account_id, True)),
        products=query_all("SELECT id, name FROM products ORDER BY name"))


@bp.route("/account/<account_id>/usage", methods=["POST"])
@capability_required("record_usage")
def usage_record(account_id):
    f = request.form
    try:
        res = engine.record_usage(account_id, f.get("product_id"), f.get("metric_name"), f.get("value"),
                                  f.get("capacity"), actor_id=session.get("user_id"))
    except (ValueError, LookupError, TypeError) as e:
        flash(f"Could not record usage: {e}")
        return redirect(url_for("crosssell.account_view", account_id=account_id))
    audit("create", "usage_metric", None, {"account_id": account_id, "metric": res["metric"], "value": res["value"]})
    flash("Usage reading recorded." + (" Capacity alert sent to the account manager." if res["alerted"] else ""))
    if can("run_crosssell"):
        engine.run_rules(account_id)
    return redirect(url_for("crosssell.account_view", account_id=account_id))


def _act(rec_id, status):
    rec = query_one("SELECT * FROM recommendations WHERE id = ?", (rec_id,))
    if not rec:
        return None
    execute("UPDATE recommendations SET status = ?, actioned_by = ?, actioned_at = CURRENT_TIMESTAMP WHERE id = ?",
            (status, session.get("user_id"), rec_id))
    audit("update", "recommendation", rec_id, {"status": [rec["status"], status]})
    return rec


@bp.route("/recommendations/<rec_id>/accept", methods=["POST"])
@capability_required("run_crosssell")
def rec_accept(rec_id):
    rec = _act(rec_id, "accepted")
    if not rec:
        return "Not found", 404
    flash("Recommendation accepted.")
    return redirect(url_for("crosssell.account_view", account_id=rec["account_id"]))


@bp.route("/recommendations/<rec_id>/dismiss", methods=["POST"])
@capability_required("run_crosssell")
def rec_dismiss(rec_id):
    rec = _act(rec_id, "dismissed")
    if not rec:
        return "Not found", 404
    flash("Recommendation dismissed — the model will learn from this.")
    return redirect(url_for("crosssell.account_view", account_id=rec["account_id"]))


@bp.route("/recommendations/<rec_id>/convert", methods=["POST"])
@capability_required("run_crosssell")
def rec_convert(rec_id):
    rec = query_one("SELECT * FROM recommendations WHERE id = ?", (rec_id,))
    if not rec:
        return "Not found", 404
    if rec["status"] == "converted":
        flash("Already converted.")
        return redirect(url_for("pipeline.opp_detail", opp_id=rec["opportunity_id"]))
    product = query_one("SELECT name FROM products WHERE id = ?", (rec["product_id"],))
    account = query_one("SELECT company_name FROM accounts WHERE id = ?", (rec["account_id"],))
    opp = pipeline_service.create_opportunity(
        rec["account_id"], f"{account['company_name']} — {product['name']} (cross-sell)", amount=rec["revenue_impact"],
        product_id=rec["product_id"], owner_id=session.get("user_id"), reason="converted from cross-sell recommendation",
        changed_by=session.get("user_id"))
    execute("""UPDATE recommendations SET status = 'converted', opportunity_id = ?, actioned_by = ?, actioned_at = CURRENT_TIMESTAMP
               WHERE id = ?""", (opp["id"], session.get("user_id"), rec_id))
    audit("create", "opportunity", opp["id"], {"source": "crosssell", "rec_id": rec_id})
    flash("Opportunity created from recommendation — its revenue will be tracked as cross-sell ROI.")
    return redirect(url_for("pipeline.opp_detail", opp_id=opp["id"]))


# ── API ───────────────────────────────────────────────────────────────────────

@bp.route("/api/recommendations")
@login_required
def api_recs():
    rows = query_all("""SELECT r.id, r.account_id, r.probability, r.confidence, r.revenue_impact, r.priority_score, r.signals,
                               a.company_name, p.name AS product_name FROM recommendations r
                        JOIN accounts a ON a.id = r.account_id JOIN products p ON p.id = r.product_id
                        WHERE r.status = 'suggested' ORDER BY r.priority_score DESC LIMIT 50""")
    return api_ok(redact(rows, ["revenue_impact", "priority_score"]))


@bp.route("/api/roi")
@login_required
def api_roi():
    return api_ok(redact(engine.roi_summary(), ["expansion_revenue", "open_pipeline", "open_weighted", "suggested_expected"]))
