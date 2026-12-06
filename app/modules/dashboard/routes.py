"""Executive dashboard & reporting.  OWNER: Person 1 (lead)."""
import csv
import io
from flask import Blueprint, Response, render_template
from app.db import query_all
from app.modules.auth.routes import login_required
from app.modules.dashboard import service
from app.pdf import render_pdf
from app.permissions import capability_required, can, redact
from app.utils import api_ok, audit, days_from_today, today_iso

bp = Blueprint("dashboard", __name__)


@bp.route("/")
@login_required
def index():
    renewals = query_all("""SELECT c.id, c.contract_number, c.title, c.expiry_date, c.annual_value, a.company_name FROM contracts c
                            JOIN accounts a ON a.id = c.account_id WHERE c.status = 'active' AND c.expiry_date <= ? AND c.expiry_date >= ?
                            ORDER BY c.expiry_date LIMIT 8""", (days_from_today(90), today_iso()))
    tasks = query_all("""SELECT t.title, t.due_at, t.status, a.company_name FROM tasks t LEFT JOIN accounts a ON a.id = t.account_id
                         WHERE t.status IN ('overdue','open','in_progress') ORDER BY CASE t.status WHEN 'overdue' THEN 0 ELSE 1 END, t.due_at LIMIT 6""")
    at_risk = query_all("SELECT id, company_name, health_score FROM accounts WHERE status = 'at_risk' ORDER BY health_score LIMIT 6")
    return render_template("dashboard/index.html", title="Dashboard", k=service.kpis(), funnel=service.funnel(),
                           maturity=service.maturity_mix(), variance=service.forecast_variance(),
                           renewals=renewals, tasks=tasks, at_risk=at_risk)


@bp.route("/api/kpis")
@login_required
def api_kpis():
    return api_ok(redact(service.kpis(), ["arr", "renewals_90_value", "crosssell_expected"]))


@bp.route("/api/pipeline-funnel")
@login_required
def api_funnel():
    return api_ok(service.funnel())


@bp.route("/api/maturity-dist")
@login_required
def api_maturity():
    return api_ok(service.maturity_mix())


@bp.route("/api/forecast-variance")
@login_required
def api_variance():
    return api_ok(service.forecast_variance())


# ── Exports ───────────────────────────────────────────────────────────────────

REPORTS = {
    "pipeline": ("""SELECT a.company_name AS account, o.name AS opportunity, o.stage, o.maturity, o.maturity_score, o.win_probability,
                           o.amount, o.weighted_amount, o.expected_close, u.full_name AS owner FROM opportunities o
                    JOIN accounts a ON a.id = o.account_id LEFT JOIN users u ON u.id = o.owner_id ORDER BY o.weighted_amount DESC""", ("amount", "weighted_amount")),
    "accounts": ("""SELECT a.company_name AS account, v.name AS vertical, a.tier, a.region, a.status, a.health_score, a.strategic_score,
                           a.contracted_revenue FROM accounts a LEFT JOIN verticals v ON v.id = a.vertical_id ORDER BY a.company_name""", ("contracted_revenue",)),
    "renewals": ("""SELECT c.contract_number, a.company_name AS account, c.title, c.status, c.effective_date, c.expiry_date, c.annual_value
                    FROM contracts c JOIN accounts a ON a.id = c.account_id WHERE c.expiry_date IS NOT NULL ORDER BY c.expiry_date""", ("annual_value",)),
    "crosssell": ("""SELECT a.company_name AS account, p.name AS product, r.probability, r.confidence, r.revenue_impact, r.priority_score, r.status
                     FROM recommendations r JOIN accounts a ON a.id = r.account_id JOIN products p ON p.id = r.product_id
                     ORDER BY r.priority_score DESC""", ("revenue_impact", "priority_score")),
}


@bp.route("/export/<name>.csv")
@capability_required("export_reports")
def export_csv(name):
    if name not in REPORTS:
        return "Unknown report", 404
    sql, money_cols = REPORTS[name]
    rows = query_all(sql)
    redact(rows, list(money_cols))
    buf = io.StringIO()
    if rows:
        w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    audit("view", "report", None, {"export": name, "rows": len(rows)})
    return Response(buf.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment; filename=nexus360-{name}-{today_iso()}.csv"})


@bp.route("/export/summary.pdf")
@capability_required("export_reports")
def export_pdf():
    s = service.exec_summary()
    k = s["kpis"]
    blocks = [("meta", f"Generated {today_iso()} · Infratel Nexus 360 · Commercial Intelligence"),
              ("h1", "Headline KPIs"),
              ("li", f"Annual contracted revenue: ${k['arr']:,.0f} across {k['accounts']} accounts"),
              ("li", f"Open pipeline: ${k['pipeline_total']:,.0f} ({k['open_deals']} deals) — weighted ${k['pipeline_weighted']:,.0f}"),
              ("li", f"Win rate: {k['win_rate']}% · Accounts at risk: {k['at_risk']} · Renewals due in 90 days: {k['renewals_90']} (${k['renewals_90_value']:,.0f})"),
              ("li", f"Cross-sell: {k['crosssell_open']} open recommendations, expected value ${k['crosssell_expected']:,.0f}"),
              ("h1", "Pipeline by stage")]
    blocks += [("li", f"{f['stage'].replace('_', ' ').title()}: {f['deals']} deals · ${f['amount']:,.0f} · weighted ${f['weighted']:,.0f}") for f in s["funnel"]]
    blocks.append(("h1", "Opportunity maturity"))
    blocks += [("li", f"{m['maturity'].title()}: {m['deals']} deals · weighted ${m['weighted']:,.0f}") for m in s["maturity"]]
    blocks.append(("h1", "Forecast vs delivered"))
    for v in s["forecast"]:
        if v["forecast"] is not None:
            var = f" · variance ${v['variance']:,.0f} ({v['variance_pct']}%)" if v["variance"] is not None else ""
            blocks.append(("li", f"{v['month']}: forecast ${v['forecast']:,.0f}" + (f" · delivered ${v['delivered']:,.0f}" if v["delivered"] is not None else "") + var))
    blocks.append(("h1", "Top strategic accounts"))
    blocks += [("li", f"{a['company_name']} — strategic score {a['strategic_score']:.0f}") for a in s["top_accounts"]]
    blocks.append(("h1", "Highest-priority cross-sell recommendations"))
    blocks += [("li", f"{r['company_name']}: {r['product']} ({r['probability']:.0f}% probability)") for r in s["recommendations"]]
    if not can("view_pricing"):
        blocks = [b for b in blocks if "K " not in b[1]] + [("p", "Currency figures omitted for your role.")]
    audit("view", "report", None, {"export": "summary.pdf"})
    return Response(render_pdf("Executive Commercial Summary", blocks), mimetype="application/pdf",
                    headers={"Content-Disposition": f"inline; filename=nexus360-summary-{today_iso()}.pdf"})
