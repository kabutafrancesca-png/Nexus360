"""Intelligent Cross-Sell & Upsell engine.

Service usage analytics  →  signal rules (the proposal's table)  →  probability model  →  ranking.

Probability model (explainable, dependency-free)
  Each rule has an expert prior P0.  The prior is treated as `PRIOR_STRENGTH` pseudo-observations of a
  Beta distribution and is updated with *historical evidence*:
      • similar accounts (same context product as the trigger) that already adopted the target product (+)
      • lost deals for the product and dismissed recommendations of the same rule (−)
  p = (P0·k + similar adopters) / (k + similar adopters + lost deals + dismissals)
  Confidence grows with the amount of evidence.  Every recommendation stores the signals AND the model
  working so account managers can see exactly why a probability was produced.
Ranking = probability × revenue impact (recommendations.priority_score, a generated column).
"""
import json
import math
import uuid

from app.db import execute, query_all, query_one, transaction
from app.settings import get_int
from app.utils import days_until, now_iso, parse_dt, today_iso

PRIOR_STRENGTH = 6.0

P_SCALE = "Infrastructure Scale-Up / Cloud Burst"
P_COMPUTE = "Dedicated Compute Tier"
P_DR = "Disaster Recovery (DRaaS)"
P_SDWAN = "SD-WAN"
P_MULTI = "Multi-site Redundancy"
P_BACKUP = "Managed Backup"

CLOUD_PRODUCTS = {"Cloud Compute", "Managed Backup", P_COMPUTE}

RULES = [
    {"key": "scale_up", "product": P_SCALE, "prior": 0.78, "level": "High", "default_value": 120000,
     "context": "Colocation", "label": "Colocation rack utilisation > 80% → infrastructure scale-up / cloud burst"},
    {"key": "compute_tier", "product": P_COMPUTE, "prior": 0.62, "level": "Medium-High", "default_value": 90000,
     "context": "Cloud Compute", "label": "Cloud compute at consistent peak load → dedicated compute tier"},
    {"key": "sdwan", "product": P_SDWAN, "prior": 0.50, "level": "Medium", "default_value": 60000,
     "context": "Internet Connectivity", "label": "Latency spikes logged → SD-WAN / network optimisation"},
    {"key": "draas", "product": P_DR, "prior": 0.74, "level": "High", "default_value": 95000,
     "context": None, "label": "Cloud service with no DR agreement → Disaster Recovery as a Service"},
    {"key": "multisite", "product": P_MULTI, "prior": 0.50, "level": "Medium", "default_value": 110000,
     "context": "Colocation", "label": "Single-site colocation with multi-region activity → geographic redundancy"},
    {"key": "backup", "product": P_BACKUP, "prior": 0.55, "level": "Medium", "default_value": 40000,
     "context": "Cloud Compute", "label": "Cloud compute without managed backup → Managed Backup"},
]


# ── Usage analytics ──────────────────────────────────────────────────────────

def _readings(account_id, product_name, metric, n=6):
    rows = query_all(
        """SELECT u.value, u.capacity, u.recorded_at FROM usage_metrics u JOIN products p ON p.id = u.product_id
           WHERE u.account_id = ? AND p.name = ? AND u.metric_name = ? ORDER BY u.recorded_at DESC, u.id DESC LIMIT ?""",
        (account_id, product_name, metric, n))
    return list(reversed(rows))          # oldest → newest


def _util(value, capacity, metric):
    if metric.endswith("_pct"):
        return float(value)
    if capacity:
        return float(value) / float(capacity) * 100
    return None


def _slope(values):
    n = len(values)
    if n < 2:
        return 0.0
    xs = range(n)
    mx, my = sum(xs) / n, sum(values) / n
    den = sum((x - mx) ** 2 for x in xs)
    return sum((x - mx) * (y - my) for x, y in zip(xs, values)) / den if den else 0.0


def usage_summary(account_id: str) -> list[dict]:
    """Latest value, utilisation, trend and threshold status for every tracked metric."""
    alert = get_int("capacity_alert_pct", 80)
    combos = query_all(
        """SELECT DISTINCT p.name AS product, u.metric_name FROM usage_metrics u JOIN products p ON p.id = u.product_id
           WHERE u.account_id = ? ORDER BY p.name, u.metric_name""", (account_id,))
    out = []
    for c in combos:
        rs = _readings(account_id, c["product"], c["metric_name"])
        if not rs:
            continue
        vals = [float(r["value"]) for r in rs]
        last = rs[-1]
        util = _util(last["value"], last["capacity"], c["metric_name"])
        slope = _slope(vals)
        status = "ok"
        if util is not None and util >= alert:
            status = "threshold"
        elif util is not None and slope > 0 and util + slope * 3 >= alert:
            status = "approaching"
        out.append({"product": c["product"], "metric": c["metric_name"], "value": vals[-1], "capacity": last["capacity"],
                    "util": round(util, 1) if util is not None else None, "series": vals,
                    "trend": "rising" if slope > 0.5 else "falling" if slope < -0.5 else "flat",
                    "slope": round(slope, 2), "status": status, "recorded_at": last["recorded_at"]})
    return out


def record_usage(account_id, product_id, metric_name, value, capacity=None, recorded_at=None, actor_id=None) -> dict:
    """Ingest one consumption reading; raises a capacity alert to the account manager when thresholds are crossed."""
    if not query_one("SELECT id FROM accounts WHERE id = ?", (account_id,)):
        raise LookupError("Account not found")
    prod = query_one("SELECT id, name FROM products WHERE id = ?", (int(product_id),))
    if not prod:
        raise LookupError("Product not found")
    metric = (metric_name or "").strip()
    if not metric:
        raise ValueError("metric_name is required")
    value = float(value)
    cap = float(capacity) if capacity not in (None, "") else None
    execute("""INSERT INTO usage_metrics (account_id, product_id, metric_name, value, capacity, recorded_at) VALUES (?,?,?,?,?,?)""",
            (account_id, prod["id"], metric, value, cap, recorded_at or now_iso()))
    util = _util(value, cap, metric)
    alerted = False
    if util is not None and util >= get_int("capacity_alert_pct", 80):
        acc = query_one("SELECT company_name, owner_id FROM accounts WHERE id = ?", (account_id,))
        title = f"Capacity alert: {acc['company_name']} — {prod['name']} {metric}"
        if acc["owner_id"] and not query_one("SELECT id FROM notifications WHERE user_id = ? AND title = ? AND created_at >= ?",
                                             (acc["owner_id"], title, today_iso())):
            execute("INSERT INTO notifications (id, user_id, title, body, link, is_read) VALUES (?,?,?,?,?,?)",
                    (str(uuid.uuid4()), acc["owner_id"], title,
                     f"Now at {util:.0f}% — approaching capacity, a prime signal for an expansion conversation.",
                     f"/crosssell/account/{account_id}", False))
            alerted = True
    return {"account_id": account_id, "product": prod["name"], "metric": metric, "value": value, "utilisation": util, "alerted": alerted}


# ── Rule evaluation ───────────────────────────────────────────────────────────

def _signals_for(rule_key, held: set, account_id):
    """Return a list of human-readable signals if the rule fires, else None."""
    if rule_key == "scale_up":
        r = _readings(account_id, "Colocation", "rack_utilization_pct", 1)
        if r and float(r[-1]["value"]) > 80 and "Colocation" in held:
            return [f"Colocation rack utilisation {float(r[-1]['value']):.0f}% (threshold > 80%)"]
    elif rule_key == "compute_tier":
        rs = _readings(account_id, "Cloud Compute", "cpu_peak_pct", 4)
        hot = [r for r in rs if float(r["value"]) >= 85]
        if "Cloud Compute" in held and len(rs) >= 3 and len(hot) >= 3:
            return [f"Cloud CPU peak ≥ 85% in {len(hot)} of last {len(rs)} readings (consistent peak load)"]
    elif rule_key == "sdwan":
        rs = _readings(account_id, "Internet Connectivity", "latency_spikes", 1)
        if "Internet Connectivity" in held and rs and float(rs[-1]["value"]) >= 3:
            return [f"{float(rs[-1]['value']):.0f} latency spikes logged in the latest period"]
    elif rule_key == "draas":
        cloud = [h for h in held if h in CLOUD_PRODUCTS]
        if cloud and P_DR not in held:
            return [f"Uses {', '.join(sorted(cloud))}", "No disaster-recovery agreement"]
    elif rule_key == "multisite":
        rs = _readings(account_id, "Colocation", "regions_active", 1)
        if "Colocation" in held and P_MULTI not in held and rs and float(rs[-1]["value"]) >= 2:
            return ["Single-site colocation", f"Activity detected in {float(rs[-1]['value']):.0f} regions"]
    elif rule_key == "backup":
        if "Cloud Compute" in held and P_BACKUP not in held:
            return ["Has cloud compute", "No managed backup"]
    return None


def _score(rule, product_id, account_id):
    """Beta-posterior probability + confidence + revenue impact from historical conversion evidence.

    positives  = similar accounts (holding the rule's context service) that already adopted the target product
                 (adopters in the same vertical count 1.5x — profile similarity)
    negatives  = lost deals for that product + dismissed recommendations of the same rule
    p = (prior·k + positives) / (k + positives + negatives)
    A brand-new product with no history therefore keeps its expert prior instead of being penalised.
    """
    ctx = rule["context"]
    if ctx:
        cohort = query_all("""SELECT DISTINCT s.account_id FROM account_services s JOIN products p ON p.id = s.product_id
                              WHERE p.name = ? AND s.is_active = ? AND s.account_id != ?""", (ctx, True, account_id))
    else:
        cohort = query_all("""SELECT DISTINCT s.account_id FROM account_services s JOIN products p ON p.id = s.product_id
                              WHERE p.category = 'Cloud' AND s.is_active = ? AND s.account_id != ?""", (True, account_id))
    ids = [c["account_id"] for c in cohort]
    me = query_one("SELECT vertical_id FROM accounts WHERE id = ?", (account_id,)) or {}
    pos, adopters, same_vertical = 0.0, 0, 0
    if ids:
        marks = ",".join("?" * len(ids))
        for r in query_all(f"""SELECT DISTINCT s.account_id, a.vertical_id FROM account_services s JOIN accounts a ON a.id = s.account_id
                               WHERE s.product_id = ? AND s.is_active = ? AND s.account_id IN ({marks})""", [product_id, True] + ids):
            adopters += 1
            w = 1.5 if r["vertical_id"] == me.get("vertical_id") else 1.0
            same_vertical += 1 if w > 1 else 0
            pos += w
    lost = query_one("SELECT COUNT(*) AS n FROM opportunities WHERE product_id = ? AND stage = 'closed_lost'", (product_id,))["n"]
    dismissed = query_one("SELECT COUNT(*) AS n FROM recommendations WHERE rule_key = ? AND product_id = ? AND status = 'dismissed'",
                          (rule["key"], product_id))["n"]
    neg = lost + dismissed
    p0 = rule["prior"]
    p = (p0 * PRIOR_STRENGTH + pos) / (PRIOR_STRENGTH + pos + neg)
    evidence = adopters + neg
    confidence = round(min(95, 25 + 70 * evidence / (evidence + 10)))
    holders = query_one("""SELECT AVG(monthly_value) * 12 AS yearly FROM account_services WHERE product_id = ? AND monthly_value > 0""",
                        (product_id,))
    impact = float(holders["yearly"]) if holders and holders["yearly"] else float(rule["default_value"])
    explain = (f"Model: expert prior {p0:.0%}; evidence {adopters} similar adopter(s)"
               f"{f' ({same_vertical} in same vertical)' if same_vertical else ''}, {lost} lost deal(s), {dismissed} dismissal(s) → {p:.0%}")
    return round(p * 100, 1), confidence, round(impact, 2), explain


def run_rules(account_id: str) -> dict:
    held = {r["name"] for r in query_all(
        """SELECT p.name FROM account_services s JOIN products p ON p.id = s.product_id
           WHERE s.account_id = ? AND s.is_active = ?""", (account_id, True))}
    products = {p["name"]: p["id"] for p in query_all("SELECT id, name FROM products")}
    created = updated = removed = 0
    with transaction():
        for rule in RULES:
            pid = products.get(rule["product"])
            if not pid:
                continue
            signals = None if rule["product"] in held else _signals_for(rule["key"], held, account_id)
            existing = query_one("""SELECT id, status FROM recommendations WHERE account_id = ? AND product_id = ?
                                    AND status IN ('suggested','accepted') ORDER BY created_at DESC LIMIT 1""", (account_id, pid))
            if not signals:
                if existing and existing["status"] == "suggested":
                    execute("DELETE FROM recommendations WHERE id = ?", (existing["id"],))
                    removed += 1
                continue
            prob, conf, impact, why = _score(rule, pid, account_id)
            sigs = json.dumps(signals + [why, f"Signal strength: {rule['level']}"])
            if existing:
                if existing["status"] == "suggested":
                    execute("""UPDATE recommendations SET probability=?, revenue_impact=?, confidence=?, signals=?, rule_key=? WHERE id=?""",
                            (prob, impact, conf, sigs, rule["key"], existing["id"]))
                    updated += 1
                continue
            execute("""INSERT INTO recommendations (id, account_id, product_id, probability, revenue_impact, confidence,
                                                    signals, status, rule_key) VALUES (?,?,?,?,?,?,?,?,?)""",
                    (str(uuid.uuid4()), account_id, pid, prob, impact, conf, sigs, "suggested", rule["key"]))
            created += 1
    return {"created": created, "updated": updated, "removed": removed}


def run_all() -> dict:
    tot = {"created": 0, "updated": 0, "removed": 0, "accounts": 0}
    for a in query_all("SELECT id FROM accounts WHERE status != 'churned'"):
        r = run_rules(a["id"])
        for k in ("created", "updated", "removed"):
            tot[k] += r[k]
        tot["accounts"] += 1
    return tot


# ── ROI tracking ──────────────────────────────────────────────────────────────

def roi_summary() -> dict:
    by_status = {r["status"]: r for r in query_all(
        """SELECT status, COUNT(*) AS n, COALESCE(SUM(priority_score),0) AS expected FROM recommendations GROUP BY status""")}
    won = query_one("""SELECT COUNT(*) AS n, COALESCE(SUM(o.amount),0) AS revenue FROM recommendations r
                       JOIN opportunities o ON o.id = r.opportunity_id WHERE o.stage = 'closed_won'""") or {}
    open_conv = query_one("""SELECT COUNT(*) AS n, COALESCE(SUM(o.amount),0) AS value, COALESCE(SUM(o.weighted_amount),0) AS weighted
                             FROM recommendations r JOIN opportunities o ON o.id = r.opportunity_id
                             WHERE o.stage NOT IN ('closed_won','closed_lost')""") or {}
    acted = sum((by_status.get(s) or {}).get("n", 0) for s in ("converted", "accepted", "dismissed"))
    conv = (by_status.get("converted") or {}).get("n", 0)
    return {"suggested": (by_status.get("suggested") or {}).get("n", 0),
            "suggested_expected": (by_status.get("suggested") or {}).get("expected", 0),
            "accepted": (by_status.get("accepted") or {}).get("n", 0), "dismissed": (by_status.get("dismissed") or {}).get("n", 0),
            "converted": conv, "conversion_rate": round(100.0 * conv / acted, 1) if acted else 0.0,
            "won_deals": won.get("n") or 0, "expansion_revenue": won.get("revenue") or 0,
            "open_deals": open_conv.get("n") or 0, "open_pipeline": open_conv.get("value") or 0,
            "open_weighted": open_conv.get("weighted") or 0}
