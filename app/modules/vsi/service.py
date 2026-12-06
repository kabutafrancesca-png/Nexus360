"""Vertical Sales Indexing (VSI) & ABM engine.

* strategic_score  — algorithmic top-account ranking: contracted revenue (40) + growth trajectory (20)
                     + multi-product adoption (20) + engagement depth (20)
* sector_metrics   — per-vertical Revenue / Pipeline Velocity / Churn Risk / Expansion Potential heatmap
                     with growing / stable / declining revenue trend from periodic snapshots
* white space      — auto-detected uncovered subsidiaries and products + manual tracking
* buying committee — relationship-graph data with engagement history and coverage gaps
"""
import json
import uuid
from datetime import timedelta

from app.db import execute, query_all, query_one
from app.utils import days_ago_iso, days_until, now_iso, parse_dt, parse_json, today, today_iso

W_REVENUE, W_GROWTH, W_ADOPTION, W_ENGAGE = 40, 20, 20, 20

ROLE_OBJECTIVES = {
    "economic_buyer":      ("Economic Buyer", "Budget authority and final signatory", "Demonstrate ROI and strategic alignment"),
    "technical_evaluator": ("Technical Evaluator", "IT Director or CTO assessing solution fit", "Provide architecture and compliance proof points"),
    "champion":            ("Champion", "Internal advocate for Infratel's solution", "Equip with business case materials"),
    "influencer":          ("Influencer", "Operational stakeholders shaping requirements", "Address operational and integration concerns"),
    "blocker":             ("Blocker", "Identified risks or objecting parties", "Proactively resolve objections with evidence"),
    "user":                ("End User", "Day-to-day service user", "Keep informed and gather usage feedback"),
}
CORE_ROLES = ["economic_buyer", "technical_evaluator", "champion", "influencer", "blocker"]


# ── Strategic account scoring ────────────────────────────────────────────────

def compute_strategic_scores() -> int:
    accounts = query_all("SELECT id, contracted_revenue, score_detail FROM accounts WHERE status != 'churned'")
    if not accounts:
        return 0
    max_arr = max(float(a["contracted_revenue"] or 0) for a in accounts) or 1.0
    n_products = (query_one("SELECT COUNT(*) AS n FROM products") or {}).get("n") or 1
    since_12m, since_6m = days_ago_iso(365), days_ago_iso(180)
    for a in accounts:
        arr = float(a["contracted_revenue"] or 0)
        won = query_one("SELECT COALESCE(SUM(amount),0) AS v FROM opportunities WHERE account_id = ? AND stage = 'closed_won' AND closed_at >= ?",
                        (a["id"], since_12m))["v"]
        pipe = query_one("SELECT COALESCE(SUM(weighted_amount),0) AS v FROM opportunities WHERE account_id = ? AND stage NOT IN ('closed_won','closed_lost')",
                         (a["id"],))["v"]
        services = query_one("SELECT COUNT(*) AS n FROM account_services WHERE account_id = ? AND is_active = ?", (a["id"], True))["n"]
        events = query_one("SELECT COUNT(*) AS n FROM engagement_events WHERE account_id = ? AND status = 'completed' AND event_date >= ?",
                           (a["id"], since_6m))["n"]
        roles = query_one("SELECT COUNT(DISTINCT decision_role) AS n FROM contacts WHERE account_id = ?", (a["id"],))["n"]

        rev_pts = W_REVENUE * min(1.0, arr / max_arr)
        growth_pts = W_GROWTH * min(1.0, (float(won) + float(pipe)) / max(arr, 1.0))
        adopt_pts = W_ADOPTION * min(1.0, services / n_products)
        engage_pts = W_ENGAGE * (0.5 * min(1.0, events / 5.0) + 0.5 * min(1.0, roles / 5.0))
        total = round(rev_pts + growth_pts + adopt_pts + engage_pts, 1)
        detail = parse_json(a["score_detail"], {}) or {}
        detail["strategic"] = {"score": total, "parts": [
            {"label": "Contracted revenue", "points": round(rev_pts, 1), "max": W_REVENUE},
            {"label": "Growth trajectory (won 12m + weighted pipeline vs ARR)", "points": round(growth_pts, 1), "max": W_GROWTH},
            {"label": f"Multi-product adoption ({services}/{n_products} products)", "points": round(adopt_pts, 1), "max": W_ADOPTION},
            {"label": f"Engagement depth ({events} engagements/6m, {roles} committee roles)", "points": round(engage_pts, 1), "max": W_ENGAGE}]}
        execute("UPDATE accounts SET strategic_score = ?, score_detail = ? WHERE id = ?", (total, json.dumps(detail), a["id"]))
    return len(accounts)


# ── Sector heatmap ───────────────────────────────────────────────────────────

def _norm(values):
    mx = max(values) if values else 0
    return [(v / mx if mx else 0.0) for v in values]


def sector_metrics() -> list[dict]:
    verticals = query_all("SELECT id, name FROM verticals ORDER BY name")
    total_rev = float((query_one("SELECT COALESCE(SUM(contracted_revenue),0) AS v FROM accounts WHERE status != 'churned'") or {}).get("v") or 0) or 1.0
    wl = query_one("SELECT SUM(CASE WHEN stage='closed_won' THEN 1 ELSE 0 END) AS w, COUNT(*) AS n FROM opportunities WHERE stage IN ('closed_won','closed_lost')") or {}
    win_rate = (wl.get("w") or 0) / wl["n"] if wl.get("n") else 0.25
    rows = []
    for v in verticals:
        vid = v["id"]
        a = query_one("""SELECT COUNT(*) AS n, COALESCE(SUM(contracted_revenue),0) AS rev, COALESCE(AVG(health_score),70) AS health,
                                SUM(CASE WHEN status = 'at_risk' THEN 1 ELSE 0 END) AS risk,
                                SUM(CASE WHEN status = 'renewal_due' THEN 1 ELSE 0 END) AS due
                         FROM accounts WHERE vertical_id = ? AND status != 'churned'""", (vid,))
        o = query_one("""SELECT COUNT(*) AS n, COALESCE(AVG(o.amount),0) AS avg_amt, COALESCE(SUM(o.weighted_amount),0) AS weighted
                         FROM opportunities o JOIN accounts a ON a.id = o.account_id
                         WHERE a.vertical_id = ? AND o.stage NOT IN ('closed_won','closed_lost')""", (vid,))
        cyc_rows = query_all("""SELECT o.created_at, o.closed_at FROM opportunities o JOIN accounts a ON a.id = o.account_id
                                WHERE a.vertical_id = ? AND o.stage = 'closed_won' AND o.closed_at IS NOT NULL""", (vid,))
        cycles = [(parse_dt(r["closed_at"]) - parse_dt(r["created_at"])).days for r in cyc_rows if parse_dt(r["closed_at"]) and parse_dt(r["created_at"])]
        cycle = max(7, sum(cycles) / len(cycles)) if cycles else 90.0
        velocity = (o["n"] * win_rate * float(o["avg_amt"])) / cycle            # $ of pipeline value moving per day
        n = a["n"] or 0
        risk_pct = ((a["risk"] or 0) + 0.5 * (a["due"] or 0)) / n * 100 if n else 0.0
        churn = round(0.6 * risk_pct + 0.4 * (100 - float(a["health"])), 1) if n else 0.0
        rec = query_one("""SELECT COALESCE(SUM(r.probability * r.revenue_impact / 100.0),0) AS v FROM recommendations r
                           JOIN accounts a ON a.id = r.account_id WHERE a.vertical_id = ? AND r.status = 'suggested'""", (vid,))["v"]
        ws = query_one("""SELECT COALESCE(SUM(w.est_value),0) AS v FROM white_space w JOIN accounts a ON a.id = w.account_id
                          WHERE a.vertical_id = ? AND w.status = 'open'""", (vid,))["v"]
        expansion = float(rec) + float(ws)
        prev = query_one("""SELECT revenue FROM sector_snapshots WHERE vertical_id = ? AND snapshot_date <= ?
                            ORDER BY snapshot_date DESC LIMIT 1""", (vid, (today() - timedelta(days=20)).isoformat()))
        trend, delta = "n/a", None
        if prev and float(prev["revenue"] or 0) > 0:
            delta = (float(a["rev"]) - float(prev["revenue"])) / float(prev["revenue"]) * 100
            trend = "growing" if delta > 2 else "declining" if delta < -2 else "stable"
        rows.append({"id": vid, "vertical": v["name"], "accounts": n, "revenue": float(a["rev"]),
                     "share": round(float(a["rev"]) / total_rev * 100, 1), "open_deals": o["n"],
                     "pipeline": float(o["weighted"]), "velocity": round(velocity, 2), "cycle_days": round(cycle),
                     "churn_risk": churn, "expansion": round(expansion, 2), "trend": trend,
                     "trend_delta": round(delta, 1) if delta is not None else None, "health": round(float(a["health"]))})
    # 0..1 "goodness" for each heat dimension (higher = greener)
    for key, rev_key in (("revenue", "revenue"), ("velocity", "velocity"), ("expansion", "expansion")):
        for r, nv in zip(rows, _norm([r[rev_key] for r in rows])):
            r[f"heat_{key}"] = round(nv, 3)
    for r in rows:
        r["heat_churn"] = round(1 - min(1.0, r["churn_risk"] / 100.0), 3)
    rows.sort(key=lambda r: r["revenue"], reverse=True)
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    return rows


def take_snapshot() -> int:
    """Persist today's sector metrics (upsert) so growing / stable / declining can be derived."""
    n = 0
    for r in sector_metrics():
        existing = query_one("SELECT id FROM sector_snapshots WHERE vertical_id = ? AND snapshot_date = ?", (r["id"], today_iso()))
        vals = (r["revenue"], r["pipeline"], r["velocity"], r["churn_risk"], r["expansion"])
        if existing:
            execute("""UPDATE sector_snapshots SET revenue=?, pipeline_value=?, pipeline_velocity=?, churn_risk=?,
                       expansion_potential=? WHERE id = ?""", vals + (existing["id"],))
        else:
            execute("""INSERT INTO sector_snapshots (vertical_id, snapshot_date, revenue, pipeline_value, pipeline_velocity,
                       churn_risk, expansion_potential) VALUES (?,?,?,?,?,?,?)""", (r["id"], today_iso()) + vals)
        n += 1
    return n


def top_accounts(limit: int = 20) -> list[dict]:
    return query_all("""SELECT a.id, a.company_name, a.tier, a.status, a.health_score, a.contracted_revenue,
                               a.strategic_score, a.region, v.name AS vertical,
                               (SELECT COUNT(*) FROM opportunities o WHERE o.account_id = a.id
                                AND o.stage NOT IN ('closed_won','closed_lost')) AS open_opps
                        FROM accounts a LEFT JOIN verticals v ON v.id = a.vertical_id
                        WHERE a.status != 'churned' ORDER BY a.strategic_score DESC, a.contracted_revenue DESC LIMIT ?""", (limit,))


# ── ABM account map ──────────────────────────────────────────────────────────

def account_group(account_id: str) -> dict:
    """Org structure: root account + subsidiaries, with Infratel penetration depth."""
    acc = query_one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    root = acc
    seen = set()
    while root and root.get("parent_account_id") and root["id"] not in seen:     # climb to the group parent
        seen.add(root["id"])
        root = query_one("SELECT * FROM accounts WHERE id = ?", (root["parent_account_id"],)) or root
        if root["id"] in seen:
            break
    members = [root] + query_all("SELECT * FROM accounts WHERE parent_account_id = ? ORDER BY company_name", (root["id"],))
    n_products = (query_one("SELECT COUNT(*) AS n FROM products") or {}).get("n") or 1
    for m in members:
        m["services"] = query_all("""SELECT p.name FROM account_services s JOIN products p ON p.id = s.product_id
                                     WHERE s.account_id = ? AND s.is_active = ?""", (m["id"], True))
        m["product_penetration"] = round(len(m["services"]) / n_products * 100)
        m["is_customer"] = bool(m["services"]) or float(m["contracted_revenue"] or 0) > 0
    served = sum(1 for m in members if m["is_customer"])
    regions = {}
    for m in members:
        regions.setdefault(m.get("region") or "Unspecified", []).append(m["company_name"])
    return {"root": root, "members": members, "entities_total": len(members), "entities_served": served,
            "entity_penetration": round(served / len(members) * 100) if members else 0, "regions": regions,
            "group_arr": sum(float(m["contracted_revenue"] or 0) for m in members)}


def detect_white_space(account_id: str) -> list[dict]:
    """Suggest uncovered divisions/subsidiaries and products peers already buy."""
    grp = account_group(account_id)
    existing = {w["description"] for w in query_all("SELECT description FROM white_space WHERE account_id = ?", (account_id,))}
    out = []
    for m in grp["members"]:
        if m["id"] != account_id and not m["is_customer"] and m["status"] != "churned":
            d = f"Subsidiary “{m['company_name']}” ({m.get('region') or 'no region'}) has no Infratel services"
            if d not in existing:
                out.append({"description": d, "est_value": round(float(grp["root"]["contracted_revenue"] or 0) * 0.25, 2)})
    held = {r["id"] for r in query_all("SELECT p.id FROM account_services s JOIN products p ON p.id = s.product_id WHERE s.account_id = ? AND s.is_active = ?", (account_id, True))}
    acc = query_one("SELECT vertical_id FROM accounts WHERE id = ?", (account_id,))
    peers = query_all("""SELECT p.id, p.name, COUNT(*) AS n, AVG(s.monthly_value) * 12 AS yearly FROM account_services s
                         JOIN products p ON p.id = s.product_id JOIN accounts a ON a.id = s.account_id
                         WHERE a.vertical_id = ? AND a.id != ? AND s.is_active = ? GROUP BY p.id, p.name ORDER BY n DESC""",
                      (acc["vertical_id"] if acc else None, account_id, True))
    for p in peers:
        if p["id"] not in held and len(out) < 6:
            d = f"No {p['name']} — {p['n']} peer account(s) in this vertical already use it"
            if d not in existing:
                out.append({"description": d, "est_value": round(float(p["yearly"] or 0), 2)})
    return out


def committee_graph(account_id: str) -> dict:
    contacts = query_all("SELECT * FROM contacts WHERE account_id = ? ORDER BY full_name", (account_id,))
    nodes = []
    for c in contacts:
        evs = query_all("""SELECT e.id, e.title, e.type, e.event_date FROM engagement_attendees ea
                           JOIN engagement_events e ON e.id = ea.event_id
                           WHERE ea.contact_id = ? AND e.status = 'completed' ORDER BY e.event_date DESC LIMIT 5""", (c["id"],))
        role = ROLE_OBJECTIVES.get(c["decision_role"], ROLE_OBJECTIVES["user"])
        nodes.append({"id": c["id"], "name": c["full_name"], "title": c["job_title"], "email": c["email"], "phone": c["phone"],
                      "role": c["decision_role"], "role_label": role[0], "role_desc": role[1], "objective": role[2],
                      "sentiment": c["sentiment"], "seniority": c["seniority"], "reports_to": c["reports_to_id"],
                      "last_interaction": c["last_interaction_at"], "events": evs})
    present = {n["role"] for n in nodes}
    gaps = [ROLE_OBJECTIVES[r][0] for r in CORE_ROLES if r not in present and r != "blocker"]
    engaged = {r["decision_role"] for r in query_all("""SELECT DISTINCT c.decision_role FROM engagement_attendees ea
        JOIN engagement_events e ON e.id = ea.event_id JOIN contacts c ON c.id = ea.contact_id
        WHERE e.account_id = ? AND e.status = 'completed'""", (account_id,))}
    unengaged = [ROLE_OBJECTIVES[r][0] for r in ("economic_buyer", "technical_evaluator", "champion") if r in present and r not in engaged]
    return {"nodes": nodes, "coverage_gaps": gaps, "unengaged_key_roles": unengaged}
