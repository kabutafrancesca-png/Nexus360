"""Cross-Sell & Upsell Engine.  OWNER: Person 4."""
import uuid, json
from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from app.db import query_all, query_one, execute
from app.utils import api_ok, api_error, audit
from app.modules.auth.routes import login_required, role_required

bp = Blueprint("crosssell", __name__)

# ── Main page ─────────────────────────────────────────────────────────────────

@bp.route("/")
@login_required
def index():
    recs = query_all("""
        SELECT r.*, a.company_name, p.name AS product_name, p.category
        FROM   recommendations r
        JOIN   accounts  a ON a.id = r.account_id
        JOIN   products  p ON p.id = r.product_id
        WHERE  r.status = 'suggested'
        ORDER  BY r.priority_score DESC""")
    audit("view", "crosssell_dashboard")
    return render_template("crosssell/index.html", title="Cross-Sell Engine", recs=recs)


# ── Run rule engine for one account ──────────────────────────────────────────

@bp.route("/run/<account_id>", methods=["POST"])
@role_required("account_manager", "sales_manager", "admin")
def run_engine(account_id):
    generated = _run_rules(account_id)
    flash(f"Engine ran — {generated} new recommendation(s) generated.")
    return redirect(url_for("crosssell.account_view", account_id=account_id))


@bp.route("/run-all", methods=["POST"])
@role_required("sales_manager", "admin")
def run_all():
    accounts = query_all("SELECT id FROM accounts WHERE status != 'churned'")
    total = sum(_run_rules(a["id"]) for a in accounts)
    flash(f"Engine ran on {len(accounts)} accounts — {total} new recommendation(s).")
    return redirect(url_for("crosssell.index"))


# ── Account usage & recommendations ──────────────────────────────────────────

@bp.route("/account/<account_id>")
@login_required
def account_view(account_id):
    account = query_one("""SELECT a.*, v.name AS vertical_name
                            FROM accounts a LEFT JOIN verticals v ON v.id=a.vertical_id
                            WHERE a.id=?""", (account_id,))
    if not account: return "Not found", 404

    usage = query_all("""
        SELECT u.*, p.name AS product_name, p.category
        FROM   usage_metrics u JOIN products p ON p.id=u.product_id
        WHERE  u.account_id=?
        ORDER  BY u.recorded_at DESC""", (account_id,))

    recs = query_all("""
        SELECT r.*, p.name AS product_name, p.category
        FROM   recommendations r JOIN products p ON p.id=r.product_id
        WHERE  r.account_id=?
        ORDER  BY r.status, r.priority_score DESC""", (account_id,))

    services = query_all("""
        SELECT s.*, p.name AS product_name
        FROM   account_services s JOIN products p ON p.id=s.product_id
        WHERE  s.account_id=? AND s.is_active=1""", (account_id,))

    audit("view", "crosssell_account", account_id)
    return render_template("crosssell/account_view.html",
                           title=f"Cross-Sell — {account['company_name']}",
                           account=account, usage=usage, recs=recs, services=services)


# ── Accept / Dismiss / Convert ────────────────────────────────────────────────

@bp.route("/recommendations/<rec_id>/accept", methods=["POST"])
@login_required
def rec_accept(rec_id):
    rec = query_one("SELECT * FROM recommendations WHERE id=?", (rec_id,))
    if not rec: return "Not found", 404
    execute("""UPDATE recommendations SET status='accepted',
               actioned_by=?, actioned_at=datetime('now') WHERE id=?""",
            (session.get("user_id"), rec_id))
    audit("update", "recommendation", rec_id, {"status": "accepted"})
    flash("Recommendation accepted.")
    return redirect(url_for("crosssell.account_view", account_id=rec["account_id"]))


@bp.route("/recommendations/<rec_id>/dismiss", methods=["POST"])
@login_required
def rec_dismiss(rec_id):
    rec = query_one("SELECT * FROM recommendations WHERE id=?", (rec_id,))
    if not rec: return "Not found", 404
    execute("""UPDATE recommendations SET status='dismissed',
               actioned_by=?, actioned_at=datetime('now') WHERE id=?""",
            (session.get("user_id"), rec_id))
    audit("update", "recommendation", rec_id, {"status": "dismissed"})
    flash("Recommendation dismissed.")
    return redirect(url_for("crosssell.account_view", account_id=rec["account_id"]))


@bp.route("/recommendations/<rec_id>/convert", methods=["POST"])
@role_required("account_manager", "sales_manager", "admin")
def rec_convert(rec_id):
    rec = query_one("SELECT * FROM recommendations WHERE id=?", (rec_id,))
    if not rec: return "Not found", 404

    # Create a new opportunity from the recommendation
    from app.modules.pipeline.service import recalculate_maturity
    product = query_one("SELECT name FROM products WHERE id=?", (rec["product_id"],))
    account = query_one("SELECT company_name FROM accounts WHERE id=?", (rec["account_id"],))
    opp_id  = str(uuid.uuid4())
    amount  = float(rec["revenue_impact"] or 0)
    prob    = float(rec["probability"] or 15)

    execute("""INSERT INTO opportunities
                 (id, account_id, product_id, name, stage, maturity,
                  maturity_score, win_probability, amount, weighted_amount, owner_id)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (opp_id, rec["account_id"], rec["product_id"],
             f"{account['company_name']} — {product['name']} (cross-sell)",
             "qualification", "bronze", 10, prob,
             amount, round(amount * prob / 100, 2),
             session.get("user_id")))

    execute("""UPDATE recommendations SET status='converted',
               actioned_by=?, actioned_at=datetime('now') WHERE id=?""",
            (session.get("user_id"), rec_id))

    audit("create", "opportunity", opp_id, {"source": "crosssell", "rec_id": rec_id})
    flash(f"Opportunity created from recommendation.")
    return redirect(url_for("pipeline.opp_detail", opp_id=opp_id))


# ── API ───────────────────────────────────────────────────────────────────────

@bp.route("/api/recommendations")
@login_required
def api_recs():
    return api_ok(query_all("""
        SELECT r.*, a.company_name, p.name AS product_name
        FROM   recommendations r
        JOIN   accounts a ON a.id=r.account_id
        JOIN   products p ON p.id=r.product_id
        WHERE  r.status='suggested'
        ORDER  BY r.priority_score DESC LIMIT 50"""))


# ── Rule engine ───────────────────────────────────────────────────────────────

def _run_rules(account_id: str) -> int:
    """Apply cross-sell rules to one account. Returns count of new recommendations."""
    services  = {s["product_name"] for s in
                 query_all("""SELECT p.name AS product_name
                               FROM account_services s JOIN products p ON p.id=s.product_id
                               WHERE s.account_id=? AND s.is_active=1""", (account_id,))}
    usage_map = {f"{u['product_name']}::{u['metric_name']}": u["value"]
                 for u in query_all("""
                    SELECT p.name AS product_name, u.metric_name, u.value
                    FROM   usage_metrics u JOIN products p ON p.id=u.product_id
                    WHERE  u.account_id=?
                    ORDER  BY u.recorded_at DESC""", (account_id,))}
    products  = {p["name"]: p["id"] for p in query_all("SELECT id, name FROM products")}

    rules = [
        # (condition_fn, product_to_recommend, probability, revenue_impact, signals)
        (
            lambda: usage_map.get("Colocation::rack_utilization_pct", 0) > 80
                    and "Cloud Compute" not in services,
            "Cloud Compute", 75, 120000,
            ["Rack utilisation >80%", "No cloud compute contract"]
        ),
        (
            lambda: "Colocation" in services
                    and "Disaster Recovery (DRaaS)" not in services,
            "Disaster Recovery (DRaaS)", 68, 95000,
            ["Has colocation", "No DR product"]
        ),
        (
            lambda: "Internet Connectivity" in services
                    and "SD-WAN" not in services
                    and usage_map.get("Internet Connectivity::bandwidth_mbps", 0) > 500,
            "SD-WAN", 55, 60000,
            ["High bandwidth usage (>500 Mbps)", "No SD-WAN"]
        ),
        (
            lambda: "Cloud Compute" in services
                    and "Managed Backup" not in services,
            "Managed Backup", 60, 40000,
            ["Has cloud compute", "No managed backup"]
        ),
    ]

    generated = 0
    for condition, product_name, prob, rev, signals in rules:
        if product_name not in products:
            continue
        try:
            if not condition():
                continue
        except Exception:
            continue

        # Skip if already recommended (suggested or accepted)
        existing = query_one("""SELECT id FROM recommendations
                                 WHERE account_id=? AND product_id=?
                                   AND status IN ('suggested','accepted')""",
                             (account_id, products[product_name]))
        if existing:
            continue

        execute("""INSERT INTO recommendations
                     (id, account_id, product_id, probability, revenue_impact,
                      priority_score, signals, status)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (str(uuid.uuid4()), account_id, products[product_name],
                 prob, rev, round(prob * rev / 100, 2),
                 json.dumps(signals), "suggested"))
        generated += 1

    return generated
