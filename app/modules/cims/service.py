"""CIMS business logic: account health score, status flag automation, unified timeline.

Health score (0-100) is transparent — every component is stored in accounts.score_detail so
the Single Customer View can show *why* an account is Active / At Risk / Renewal Due /
Expansion Ready.  Churned is a manual, sticky status and is never overwritten.
"""
import json

from app.db import execute, query_all, query_one
from app.utils import days_until, parse_dt, parse_json, now_iso, today

SENTIMENT_POINTS = {"positive": 1.0, "neutral": 0.5, "negative": 0.0}


def _engagement_component(account_id):
    last = query_one(
        """SELECT MAX(event_date) AS d FROM engagement_events
           WHERE account_id = ? AND status = 'completed'""", (account_id,))
    d = days_until(last["d"]) if last and last["d"] else None
    age = -d if d is not None else None
    if age is None:
        return 0, "No engagement logged yet"
    if age <= 30:
        return 25, f"Engaged {age} day(s) ago"
    if age <= 90:
        return 15, f"Last engagement {age} days ago"
    if age <= 180:
        return 8, f"Last engagement {age} days ago"
    return 2, f"No engagement for {age} days"


def _contract_component(account_id):
    rows = query_all(
        "SELECT expiry_date FROM contracts WHERE account_id = ? AND status = 'active' AND expiry_date IS NOT NULL",
        (account_id,))
    if not rows:
        anyc = query_one("SELECT COUNT(*) AS n FROM contracts WHERE account_id = ?", (account_id,))
        return (10, "No contracts on record") if not anyc["n"] else (0, "No active contract")
    soonest = min(days_until(r["expiry_date"]) for r in rows)
    if soonest <= 30:
        return 6, f"Contract expires in {max(soonest, 0)} day(s)"
    if soonest <= 90:
        return 15, f"Contract renews in {soonest} days"
    return 25, f"Contracts healthy (next expiry in {soonest} days)"


def _relationship_component(account_id):
    contacts = query_all("SELECT sentiment, decision_role FROM contacts WHERE account_id = ?", (account_id,))
    if not contacts:
        return 8, "No buying-committee contacts mapped", False
    avg = sum(SENTIMENT_POINTS.get(c["sentiment"], 0.5) for c in contacts) / len(contacts)
    key_negative = any(c["sentiment"] == "negative" and c["decision_role"] in ("economic_buyer", "champion")
                       for c in contacts)
    pts = round(avg * 20)
    if key_negative:
        pts = max(0, pts - 8)
    return pts, ("Key decision-maker sentiment is negative" if key_negative
                 else f"Committee sentiment {round(avg * 100)}% positive-leaning"), key_negative


def _pipeline_component(account_id):
    opps = query_all(
        "SELECT last_activity_at FROM opportunities WHERE account_id = ? AND stage NOT IN ('closed_won','closed_lost')",
        (account_id,))
    if not opps:
        return 8, "No open opportunities"
    fresh = [o for o in opps if (days_until(o["last_activity_at"]) or 0) >= -30]
    return (15, f"{len(fresh)} active opportunity(ies)") if fresh else (6, "Open opportunities are dormant")


def _followthrough_component(account_id):
    n = query_one(
        """SELECT COUNT(*) AS n FROM tasks
           WHERE account_id = ? AND status = 'overdue'""", (account_id,))["n"]
    if n == 0:
        return 15, "No overdue actions"
    return (9, "1 overdue action") if n == 1 else (3, f"{n} overdue actions")


def compute_health(account_id: str) -> dict:
    parts = []
    for key, label, fn in (("engagement", "Engagement recency", _engagement_component),
                           ("contract", "Contract position", _contract_component),
                           ("pipeline", "Pipeline momentum", _pipeline_component),
                           ("followthrough", "Follow-through", _followthrough_component)):
        pts, why = fn(account_id)
        parts.append({"key": key, "label": label, "points": pts, "why": why})
    rel_pts, rel_why, key_negative = _relationship_component(account_id)
    parts.append({"key": "relationship", "label": "Relationship strength", "points": rel_pts, "why": rel_why})
    return {"score": max(0, min(100, sum(p["points"] for p in parts))), "parts": parts,
            "key_negative": key_negative}


def derive_status(account: dict, health: dict) -> tuple[str, str]:
    """(status, reason) from live signals; 'churned' is manual and sticky."""
    if account["status"] == "churned":
        return "churned", "Marked churned manually"
    aid = account["id"]
    has_services = query_one("SELECT COUNT(*) AS n FROM account_services WHERE account_id = ? AND is_active = ?", (aid, True))["n"]
    if not has_services and float(account.get("contracted_revenue") or 0) <= 0:
        return "active", "Prospect / not yet a customer — nothing to churn"
    if health["score"] < 50 or health["key_negative"]:
        why = ("Key decision-maker sentiment is negative" if health["key_negative"]
               else f"Health score {health['score']} is below 50")
        return "at_risk", why
    nearest = query_all(
        "SELECT expiry_date FROM contracts WHERE account_id = ? AND status = 'active' AND expiry_date IS NOT NULL",
        (aid,))
    if nearest and min(days_until(c["expiry_date"]) for c in nearest) <= 90:
        return "renewal_due", "Contract renews within 90 days"
    hot = query_one(
        """SELECT COUNT(*) AS n FROM recommendations
           WHERE account_id = ? AND status = 'suggested' AND probability >= 65""", (aid,))
    if health["score"] >= 65 and hot and hot["n"]:
        return "expansion_ready", f"{hot['n']} high-probability cross-sell recommendation(s)"
    return "active", "Healthy and engaged"


def refresh_account(account_id: str) -> dict | None:
    acc = query_one("SELECT * FROM accounts WHERE id = ?", (str(account_id),))
    if not acc:
        return None
    health = compute_health(acc["id"])
    status, reason = derive_status(acc, health)
    detail = parse_json(acc.get("score_detail"), {}) or {}
    detail["health"] = {"score": health["score"], "parts": health["parts"], "status_reason": reason,
                        "computed_at": now_iso()}
    execute("UPDATE accounts SET health_score = ?, status = ?, score_detail = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (health["score"], status, json.dumps(detail), acc["id"]))
    return {"id": acc["id"], "health": health["score"], "status": status, "previous_status": acc["status"]}


def refresh_all() -> dict:
    ids = [r["id"] for r in query_all("SELECT id FROM accounts")]
    changed = 0
    for aid in ids:
        res = refresh_account(aid)
        if res and res["status"] != res["previous_status"]:
            changed += 1
    return {"accounts": len(ids), "status_changes": changed}


# ── Unified engagement timeline ───────────────────────────────────────────────

def timeline(account_id: str, limit: int = 40) -> list[dict]:
    items = []
    for e in query_all(
            """SELECT id, type, title, event_date, status, outcome_notes FROM engagement_events
               WHERE account_id = ?""", (account_id,)):
        items.append({"when": e["event_date"], "kind": "event",
                      "title": f"{e['type'].replace('_', ' ').title()}: {e['title'] or ''}".strip(": "),
                      "detail": e["outcome_notes"] or ("Scheduled" if e["status"] == "scheduled" else ""),
                      "link": f"/journey/events/{e['id']}"})
    for c in query_all(
            """SELECT id, channel, direction, subject, created_at FROM communications
               WHERE account_id = ?""", (account_id,)):
        items.append({"when": c["created_at"], "kind": "comm",
                      "title": f"{c['channel'].upper()} {c['direction']}: {c['subject'] or '(no subject)'}",
                      "detail": "", "link": None})
    for k in query_all(
            """SELECT id, title, status, created_at, contract_number FROM contracts WHERE account_id = ?""",
            (account_id,)):
        items.append({"when": k["created_at"], "kind": "contract",
                      "title": f"Contract {k['contract_number'] or ''}: {k['title']} ({k['status'].replace('_', ' ')})",
                      "detail": "", "link": f"/contracts/{k['id']}"})
    for h in query_all(
            """SELECT h.changed_at, h.from_stage, h.to_stage, h.from_maturity, h.to_maturity, h.reason,
                      o.name, o.id AS oid
               FROM opportunity_history h JOIN opportunities o ON o.id = h.opportunity_id
               WHERE o.account_id = ?""", (account_id,)):
        moved = (f"{(h['from_stage'] or 'new').replace('_', ' ')} → {h['to_stage'].replace('_', ' ')}"
                 if h["to_stage"] and h["from_stage"] != h["to_stage"]
                 else f"maturity {h['from_maturity'] or '—'} → {h['to_maturity']}")
        items.append({"when": h["changed_at"], "kind": "opp", "title": f"Opportunity “{h['name']}”: {moved}",
                      "detail": h["reason"] or "", "link": f"/pipeline/opportunities/{h['oid']}"})
    for t in query_all(
            "SELECT title, completed_at FROM tasks WHERE account_id = ? AND status = 'done' AND completed_at IS NOT NULL",
            (account_id,)):
        items.append({"when": t["completed_at"], "kind": "task", "title": f"Action completed: {t['title']}",
                      "detail": "", "link": None})
    items = [i for i in items if i["when"]]
    items.sort(key=lambda i: str(parse_dt(i["when"]) or ""), reverse=True)
    return items[:limit]


def outstanding_actions(account_id: str) -> list[dict]:
    return query_all(
        """SELECT t.id, t.title, t.status, t.due_at, t.sla_hours, u.full_name AS assignee
           FROM tasks t LEFT JOIN users u ON u.id = t.assigned_to
           WHERE t.account_id = ? AND t.status != 'done'
           ORDER BY t.due_at""", (account_id,))


def contact_tree(contacts: list[dict]) -> list[dict]:
    """Nest contacts by reports_to_id → [{...contact, children:[...]}] (cycle-safe)."""
    by_id = {c["id"]: dict(c, children=[]) for c in contacts}
    roots = []
    for c in by_id.values():
        parent = by_id.get(c.get("reports_to_id"))
        if parent and parent["id"] != c["id"]:
            parent["children"].append(c)
        else:
            roots.append(c)
    # break any accidental cycle by promoting unreachable nodes to roots
    seen = set()
    def walk(n):
        seen.add(n["id"])
        for ch in n["children"]:
            walk(ch)
    for r in roots:
        walk(r)
    roots += [n for i, n in by_id.items() if i not in seen]
    return roots
