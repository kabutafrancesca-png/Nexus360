"""Executive dashboard analytics: KPIs, funnel, maturity mix, forecast vs delivered variance."""
from datetime import date, timedelta

from app.db import query_all, query_one
from app.settings import get_setting, set_setting
from app.utils import days_from_today, parse_json, today


def _month_key(d: date) -> str:
    return d.strftime("%Y-%m")


def _add_months(d: date, n: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    return date(y, m + 1, 1)


def kpis() -> dict:
    one = lambda sql, p=(): (query_one(sql, p) or {})
    arr = one("SELECT COALESCE(SUM(contracted_revenue),0) AS v, COUNT(*) AS n FROM accounts WHERE status != 'churned'")
    pipe = one("""SELECT COALESCE(SUM(amount),0) AS total, COALESCE(SUM(weighted_amount),0) AS weighted, COUNT(*) AS n
                  FROM opportunities WHERE stage NOT IN ('closed_won','closed_lost')""")
    wl = one("SELECT SUM(CASE WHEN stage='closed_won' THEN 1 ELSE 0 END) AS w, COUNT(*) AS n FROM opportunities WHERE stage IN ('closed_won','closed_lost')")
    risk = one("SELECT COUNT(*) AS n FROM accounts WHERE status = 'at_risk'")
    ren = one("SELECT COUNT(*) AS n, COALESCE(SUM(annual_value),0) AS v FROM contracts WHERE status = 'active' AND expiry_date <= ? AND expiry_date >= ?",
              (days_from_today(90), days_from_today(0)))
    rec = one("SELECT COALESCE(SUM(priority_score),0) AS v, COUNT(*) AS n FROM recommendations WHERE status = 'suggested'")
    od = one("SELECT COUNT(*) AS n FROM tasks WHERE status = 'overdue'")
    return {"arr": arr["v"], "accounts": arr["n"], "pipeline_total": pipe["total"], "pipeline_weighted": pipe["weighted"],
            "open_deals": pipe["n"], "win_rate": round(100.0 * (wl.get("w") or 0) / wl["n"], 1) if wl.get("n") else 0.0,
            "at_risk": risk["n"], "renewals_90": ren["n"], "renewals_90_value": ren["v"],
            "crosssell_expected": rec["v"], "crosssell_open": rec["n"], "overdue_tasks": od["n"]}


def funnel() -> list[dict]:
    order = ["qualification", "discovery", "proposal", "negotiation", "contract_review"]
    rows = {r["stage"]: r for r in query_all("""SELECT stage, COUNT(*) AS deals, COALESCE(SUM(amount),0) AS amount,
                COALESCE(SUM(weighted_amount),0) AS weighted FROM opportunities
                WHERE stage NOT IN ('closed_won','closed_lost') GROUP BY stage""")}
    return [{"stage": s, "deals": rows.get(s, {}).get("deals", 0), "amount": rows.get(s, {}).get("amount", 0),
             "weighted": rows.get(s, {}).get("weighted", 0)} for s in order]


def maturity_mix() -> list[dict]:
    rows = {r["maturity"]: r for r in query_all("""SELECT maturity, COUNT(*) AS deals, COALESCE(SUM(amount),0) AS amount,
                COALESCE(SUM(weighted_amount),0) AS weighted FROM opportunities
                WHERE stage NOT IN ('closed_won','closed_lost') GROUP BY maturity""")}
    return [{"maturity": t, "deals": rows.get(t, {}).get("deals", 0), "amount": rows.get(t, {}).get("amount", 0),
             "weighted": rows.get(t, {}).get("weighted", 0)} for t in ("bronze", "silver", "gold", "platinum")]


def _forecast_for(month_start: date) -> float:
    nxt = _add_months(month_start, 1)
    r = query_one("""SELECT COALESCE(SUM(weighted_amount),0) AS v FROM opportunities
                     WHERE stage NOT IN ('closed_won','closed_lost') AND expected_close >= ? AND expected_close < ?""",
                  (month_start.isoformat(), nxt.isoformat()))
    return float(r["v"])


def snapshot_forecast() -> int:
    """Freeze the weighted forecast for the current + next 5 months (past months are never rewritten)."""
    start = today().replace(day=1)
    n = 0
    for i in range(6):
        m = _add_months(start, i)
        set_setting(f"forecast:{_month_key(m)}", round(_forecast_for(m), 2))
        n += 1
    return n


def forecast_variance(back: int = 5, ahead: int = 3) -> list[dict]:
    """Per month: frozen forecast vs delivered (closed-won) revenue, plus variance for elapsed months."""
    start = today().replace(day=1)
    out = []
    for i in range(-back, ahead + 1):
        m = _add_months(start, i)
        nxt = _add_months(m, 1)
        key = f"forecast:{_month_key(m)}"
        stored = get_setting(key, None)
        forecast = float(stored) if stored not in (None, "") else (_forecast_for(m) if i >= 0 else None)
        if i >= 0 and i <= 5:
            forecast = _forecast_for(m) if i == 0 or stored in (None, "") else forecast   # live for the current month
        delivered = float(query_one("""SELECT COALESCE(SUM(amount),0) AS v FROM opportunities WHERE stage = 'closed_won'
                                       AND closed_at >= ? AND closed_at < ?""", (m.isoformat(), nxt.isoformat()))["v"])
        elapsed = i < 0
        out.append({"month": m.strftime("%b %Y"), "forecast": forecast, "delivered": delivered if i <= 0 else None,
                    "variance": round(delivered - forecast, 2) if elapsed and forecast is not None else None,
                    "variance_pct": round((delivered - forecast) / forecast * 100, 1) if elapsed and forecast else None,
                    "current": i == 0, "future": i > 0})
    return out


def exec_summary() -> dict:
    k = kpis()
    top = query_all("""SELECT a.company_name, a.strategic_score, a.contracted_revenue FROM accounts a WHERE a.status != 'churned'
                       ORDER BY a.strategic_score DESC LIMIT 5""")
    recs = query_all("""SELECT a.company_name, p.name AS product, r.probability, r.priority_score FROM recommendations r
                        JOIN accounts a ON a.id = r.account_id JOIN products p ON p.id = r.product_id WHERE r.status = 'suggested'
                        ORDER BY r.priority_score DESC LIMIT 5""")
    return {"kpis": k, "funnel": funnel(), "maturity": maturity_mix(), "top_accounts": top, "recommendations": recs,
            "forecast": forecast_variance()}
