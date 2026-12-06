"""Experiential Journey Tracker business logic.  OWNER: Member 3 (Person 3).

Logging a *completed* qualifying engagement (DC tour, demo, exec briefing …) automatically:
  1. re-grades the linked opportunity via pipeline.service.recalculate_maturity()
  2. creates a follow-up task for the account manager with an SLA deadline
  3. notifies the sales manager(s) (and the assignee) with the new pipeline position
  4. suggests next-best-action steps from the account's engagement pattern + product interest

Future-dated engagements are saved as *scheduled* (calendar pre-population, .ics export) and
the triggers fire when the event is completed with its outcome.
"""
import uuid
from datetime import datetime, timedelta, timezone

from app.db import execute, query_all, query_one, transaction
from app.modules.pipeline import service as pipeline_service
from app.utils import parse_dt, now_iso, in_hours, to_int

ENGAGEMENT_TYPES = ("dc_tour", "solution_demo", "event", "meeting", "call", "email", "executive_briefing")
TASK_STATUSES = ("open", "in_progress", "done", "overdue")

# type -> (default_qualifying, default_maturity_impact, default_sla_hours)
ENGAGEMENT_DEFAULTS = {
    "dc_tour":            (True,  25, 24),
    "executive_briefing": (True,  20, 24),
    "solution_demo":      (True,  18, 48),
    "event":              (True,  10, 72),
    "meeting":            (False,  8, 48),
    "call":               (False,  4, 48),
    "email":              (False,  2, 72),
}
TYPE_LABELS = {
    "dc_tour": "Data Centre Tour", "executive_briefing": "Executive Briefing", "solution_demo": "Solution Demo",
    "event": "Industry Event", "meeting": "Client Meeting", "call": "Discovery Call", "email": "Email Follow-Up",
}


def sync_overdue_tasks() -> int:
    """Mark open / in-progress tasks whose due date has passed as overdue."""
    now = datetime.now(timezone.utc)
    n = 0
    for t in query_all("SELECT id, due_at FROM tasks WHERE status IN ('open','in_progress') AND due_at IS NOT NULL"):
        due = parse_dt(t["due_at"])
        if due and due < now:
            execute("UPDATE tasks SET status = 'overdue' WHERE id = ?", (t["id"],))
            n += 1
    return n


def _event_dt(raw) -> datetime:
    return parse_dt(raw) or datetime.now(timezone.utc)


def _attach_attendees(event_id, account_id, attendee_ids, event_date):
    linked, seen = [], set()
    for cid in attendee_ids or []:
        cid = str(cid).strip()
        if not cid or cid in seen:
            continue
        c = query_one("SELECT id, full_name, job_title, decision_role, seniority FROM contacts WHERE id = ? AND account_id = ?",
                      (cid, account_id))
        if not c:
            continue
        seen.add(cid)
        execute("INSERT INTO engagement_attendees (event_id, contact_id) VALUES (?, ?) ON CONFLICT DO NOTHING",
                (event_id, cid))
        linked.append(c)
    return linked


def _mark_interaction(attendees, event_date):
    for c in attendees:
        execute("UPDATE contacts SET last_interaction_at = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (event_date, c["id"]))


def log_engagement(data: dict, facilitator_id: str | None) -> dict:
    """Register (future date → scheduled) or log (past/now → completed) an engagement."""
    account_id = (data.get("account_id") or "").strip()
    eng_type = (data.get("type") or "").strip()
    if not account_id:
        raise ValueError("account_id is required")
    if eng_type not in ENGAGEMENT_TYPES:
        raise ValueError(f"Invalid engagement type: {eng_type}")
    account = query_one("SELECT id, company_name, owner_id FROM accounts WHERE id = ?", (account_id,))
    if not account:
        raise LookupError("Account not found")

    opportunity_id = (data.get("opportunity_id") or "").strip() or None
    opp = None
    if opportunity_id:
        opp = query_one("SELECT id, account_id, name, owner_id FROM opportunities WHERE id = ?", (opportunity_id,))
        if not opp:
            raise LookupError("Opportunity not found")
        if str(opp["account_id"]) != account_id:
            raise ValueError("Opportunity does not belong to the selected account")

    d_q, d_imp, d_sla = ENGAGEMENT_DEFAULTS[eng_type]
    is_qualifying = bool(data["is_qualifying"]) if "is_qualifying" in data else d_q
    impact = max(0, min(60, to_int(data.get("maturity_impact"), d_imp))) if data.get("maturity_impact") not in (None, "") else d_imp
    sla_hours = max(1, min(720, to_int(data.get("sla_hours"), d_sla))) if data.get("sla_hours") not in (None, "") else d_sla

    when = _event_dt(data.get("event_date"))
    scheduled = when > datetime.now(timezone.utc) + timedelta(minutes=5)
    status = "scheduled" if scheduled else "completed"
    title = (data.get("title") or f"{TYPE_LABELS[eng_type]} — {account['company_name']}").strip()
    tour_type = (data.get("tour_type") or "").strip() or (TYPE_LABELS[eng_type] if is_qualifying else None)
    facilitator = data.get("facilitator_id") or facilitator_id or account.get("owner_id")
    event_id = str(uuid.uuid4())
    event_date = when.strftime("%Y-%m-%d %H:%M:%S")

    with transaction():
        execute(
            """INSERT INTO engagement_events
                 (id, account_id, opportunity_id, type, title, tour_type, event_date, facilitator_id,
                  outcome_notes, follow_up_actions, is_qualifying, maturity_impact, status, completed_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (event_id, account_id, opportunity_id, eng_type, title, tour_type, event_date, facilitator,
             (data.get("outcome_notes") or "").strip() or None, (data.get("follow_up_actions") or "").strip() or None,
             bool(is_qualifying), impact, status, None if scheduled else event_date))
        attendees = _attach_attendees(event_id, account_id, data.get("attendee_ids"), event_date)

        if scheduled:
            # post-event workflow prompt: "log the outcome" task due 24h after the event ends
            due = (when + timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
            execute(
                """INSERT INTO tasks (id, title, description, assigned_to, account_id, opportunity_id, event_id,
                                      due_at, sla_hours, status, kind)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (str(uuid.uuid4()), f"Log outcome: {title}",
                 "Event was scheduled — record attendees, outcome and follow-ups after it takes place.",
                 facilitator, account_id, opportunity_id, event_id, due, 24, "open", "engagement"))
            trigger = {"fired": False, "scheduled": True, "maturity_update": None, "task": None,
                       "notifications_sent": 0, "next_best_action": "Event scheduled — log the outcome once it takes place.",
                       "suggestions": []}
        else:
            _mark_interaction(attendees, event_date)
            trigger = _fire_triggers(event_id, account, opp, title, eng_type, is_qualifying, sla_hours,
                                     attendees, data.get("follow_up_actions"), facilitator)
    return {"event": get_event(event_id), "attendees": attendees, "trigger": trigger}


def complete_engagement(event_id: str, data: dict, user_id: str | None) -> dict:
    """Close out a scheduled engagement: record outcome/attendees and fire qualifying triggers."""
    ev = query_one("SELECT * FROM engagement_events WHERE id = ?", (event_id,))
    if not ev:
        raise LookupError("Event not found")
    if ev["status"] != "scheduled":
        raise ValueError("Only scheduled engagements can be completed")
    account = query_one("SELECT id, company_name, owner_id FROM accounts WHERE id = ?", (ev["account_id"],))
    opp = query_one("SELECT id, account_id, name, owner_id FROM opportunities WHERE id = ?", (ev["opportunity_id"],)) \
        if ev["opportunity_id"] else None
    d_q, _, d_sla = ENGAGEMENT_DEFAULTS[ev["type"]]
    sla = max(1, min(720, to_int(data.get("sla_hours"), d_sla))) if data.get("sla_hours") else d_sla
    done_at = now_iso()
    with transaction():
        execute("""UPDATE engagement_events SET status = 'completed', completed_at = ?, outcome_notes = ?,
                          follow_up_actions = ? WHERE id = ?""",
                (done_at, (data.get("outcome_notes") or ev["outcome_notes"] or "").strip() or None,
                 (data.get("follow_up_actions") or ev["follow_up_actions"] or "").strip() or None, event_id))
        attendees = _attach_attendees(event_id, ev["account_id"], data.get("attendee_ids"), ev["event_date"])
        existing = query_all("""SELECT c.id, c.full_name, c.job_title, c.decision_role, c.seniority FROM engagement_attendees ea
                                JOIN contacts c ON c.id = ea.contact_id WHERE ea.event_id = ?""", (event_id,))
        _mark_interaction(existing, ev["event_date"])
        execute("UPDATE tasks SET status = 'done', completed_at = CURRENT_TIMESTAMP WHERE event_id = ? AND kind = 'engagement' AND status != 'done'",
                (event_id,))
        trigger = _fire_triggers(event_id, account, opp, ev["title"], ev["type"], bool(ev["is_qualifying"]), sla,
                                 existing, data.get("follow_up_actions") or ev["follow_up_actions"], user_id)
    return {"event": get_event(event_id), "attendees": existing, "trigger": trigger}


def cancel_engagement(event_id: str) -> bool:
    ev = query_one("SELECT status FROM engagement_events WHERE id = ?", (event_id,))
    if not ev or ev["status"] != "scheduled":
        return False
    with transaction():
        execute("UPDATE engagement_events SET status = 'cancelled' WHERE id = ?", (event_id,))
        execute("UPDATE tasks SET status = 'done', completed_at = CURRENT_TIMESTAMP WHERE event_id = ? AND status != 'done'",
                (event_id,))
    return True


def _fire_triggers(event_id, account, opp, title, eng_type, is_qualifying, sla_hours, attendees,
                   follow_up_actions, actor_id) -> dict:
    summary = {"fired": False, "scheduled": False, "maturity_update": None, "task": None,
               "notifications_sent": 0, "next_best_action": "Engagement logged in customer timeline.",
               "suggestions": []}
    if not is_qualifying:
        summary["suggestions"] = suggest_next_actions(account["id"], opp["id"] if opp else None)
        return summary
    summary["fired"] = True

    # 1. elevate opportunity maturity
    update = None
    if opp:
        update = pipeline_service.recalculate_maturity(opp["id"], reason=f"{eng_type} logged",
                                                       changed_by=actor_id, touch_activity=True)
        summary["maturity_update"] = update

    # 2. follow-up task with SLA
    assignee = account.get("owner_id") or (opp.get("owner_id") if opp else None) or actor_id
    task_id = str(uuid.uuid4())
    desc = follow_up_actions or (f"Send post-{TYPE_LABELS.get(eng_type, eng_type)} summary & next steps to "
                                 f"{account['company_name']} within {sla_hours}h SLA.")
    execute(
        """INSERT INTO tasks (id, title, description, assigned_to, account_id, opportunity_id, event_id,
                              due_at, sla_hours, status, kind)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (task_id, f"Follow up: {title}", desc, str(assignee) if assignee else None, account["id"],
         opp["id"] if opp else None, event_id, in_hours(sla_hours), sla_hours, "open", "engagement"))
    summary["task"] = pipeline_service.serialize_row(query_one("SELECT * FROM tasks WHERE id = ?", (task_id,)))

    # 3. notify sales manager(s) (+ the assignee)
    managers = query_all("SELECT id FROM users WHERE role = 'sales_manager' AND is_active = ?", (True,)) \
        or query_all("SELECT id FROM users WHERE role = 'admin' AND is_active = ?", (True,))
    recipients = {m["id"] for m in managers}
    if assignee:
        recipients.add(str(assignee))
    label = TYPE_LABELS.get(eng_type, eng_type)
    if update:
        body = (f"{title} completed ({len(attendees)} attendees). Deal '{update['name']}' maturity: "
                f"{update['previous_maturity'].upper()} ({update['previous_score']}) → "
                f"{update['maturity'].upper()} ({update['maturity_score']}), win probability "
                f"{update['win_probability']}%. Follow-up task due in {sla_hours}h.")
        link = f"/pipeline/opportunities/{opp['id']}"
        summary["next_best_action"] = (f"Deal now {update['maturity'].upper()} ({update['win_probability']}% win prob). "
                                       f"Complete the SLA follow-up within {sla_hours}h and advance the proposal.")
    else:
        body = (f"{title} completed for {account['company_name']} ({len(attendees)} attendees). "
                f"Follow-up task created with {sla_hours}h SLA — no opportunity linked.")
        link = f"/journey/events/{event_id}"
        summary["next_best_action"] = f"Link an opportunity and complete the follow-up within {sla_hours}h."
    for uid in recipients:
        execute("INSERT INTO notifications (id, user_id, title, body, link, is_read) VALUES (?,?,?,?,?,?)",
                (str(uuid.uuid4()), uid, f"Qualifying {label}: {account['company_name']}", body, link, False))
    summary["notifications_sent"] = len(recipients)

    # 4. next-best-action suggestions
    summary["suggestions"] = suggest_next_actions(account["id"], opp["id"] if opp else None)
    return summary


# ── Next-best-action engine ───────────────────────────────────────────────────

def suggest_next_actions(account_id: str, opportunity_id: str | None = None, limit: int = 4) -> list[dict]:
    """Recommend next steps from the engagement pattern, buying-committee coverage and product interest."""
    done = query_all("""SELECT id, type, tour_type, title FROM engagement_events
                        WHERE account_id = ? AND status = 'completed' ORDER BY event_date DESC""", (account_id,))
    types = {e["type"] for e in done}
    out = []

    def add(priority, action, why):
        out.append({"priority": priority, "action": action, "why": why})

    opp = query_one("SELECT stage, maturity, name FROM opportunities WHERE id = ?", (opportunity_id,)) if opportunity_id else None
    if "dc_tour" in types and "solution_demo" not in types:
        add(1, "Schedule a solution demo within 14 days", "Client has toured the data centre but has not seen a demo yet — capitalise on peak intent.")
    if "solution_demo" in types and "executive_briefing" not in types:
        add(2, "Arrange an executive briefing with the economic buyer", "Demo completed; no C-suite engagement logged yet.")
    if not types & {"dc_tour", "solution_demo", "executive_briefing"}:
        add(1, "Invite decision-makers to a data centre tour", "No tour, demo or executive briefing on record for this account.")

    engaged_roles = {r["decision_role"] for r in query_all(
        """SELECT DISTINCT c.decision_role FROM engagement_attendees ea
           JOIN engagement_events e ON e.id = ea.event_id JOIN contacts c ON c.id = ea.contact_id
           WHERE e.account_id = ? AND e.status = 'completed'""", (account_id,))}
    present = {r["decision_role"] for r in query_all("SELECT DISTINCT decision_role FROM contacts WHERE account_id = ?", (account_id,))}
    if "economic_buyer" in present and "economic_buyer" not in engaged_roles:
        add(2, "Engage the economic buyer directly", "The budget holder has not attended any engagement.")
    if "economic_buyer" not in present:
        add(3, "Identify and map the economic buyer", "No economic buyer is recorded in the buying committee.")
    blockers = query_all("SELECT full_name FROM contacts WHERE account_id = ? AND decision_role = 'blocker'", (account_id,))
    if blockers:
        add(2, f"Address blocker {blockers[0]['full_name']} with evidence", "A blocker is mapped on this account — resolve objections proactively.")

    # product-interest signals: tour/demo topics + open recommendations
    topics = " ".join(((e["tour_type"] or "") + " " + (e["title"] or "")).lower() for e in done[:5])
    if "dr" in topics.split() or "disaster" in topics:
        add(2, "Follow up with a Disaster Recovery (DRaaS) proposal", "Recent engagement focused on disaster recovery.")
    rec = query_one("""SELECT p.name, r.probability FROM recommendations r JOIN products p ON p.id = r.product_id
                       WHERE r.account_id = ? AND r.status = 'suggested' ORDER BY r.priority_score DESC LIMIT 1""", (account_id,))
    if rec:
        add(3, f"Introduce {rec['name']} (adoption probability {round(rec['probability'])}%)",
            "Highest-ranked cross-sell recommendation for this account.")

    if opp:
        if opp["stage"] in ("proposal", "discovery") and opp["maturity"] in ("bronze", "silver"):
            add(2, "Send the proposal and book a technical evaluation", f"“{opp['name']}” is {opp['maturity']} at {opp['stage']} stage.")
        if opp["stage"] == "contract_review" or opp["maturity"] == "platinum":
            add(1, "Generate the contract and initiate e-signature", "Deal is in contract review / platinum maturity.")
    out.sort(key=lambda x: x["priority"])
    seen, dedup = set(), []
    for s in out:
        if s["action"] not in seen:
            seen.add(s["action"]); dedup.append(s)
    return dedup[:limit]


# ── Queries ───────────────────────────────────────────────────────────────────

def get_event(event_id: str):
    return pipeline_service.serialize_row(query_one(
        """SELECT e.*, a.company_name, o.name AS opportunity_name, u.full_name AS facilitator_name
           FROM engagement_events e JOIN accounts a ON a.id = e.account_id
           LEFT JOIN opportunities o ON o.id = e.opportunity_id LEFT JOIN users u ON u.id = e.facilitator_id
           WHERE e.id = ?""", (event_id,)))


def pending_outcome_logs(limit: int = 20) -> list[dict]:
    """Scheduled events whose date has passed → post-event prompts."""
    return query_all(
        """SELECT e.id, e.title, e.type, e.event_date, a.company_name FROM engagement_events e
           JOIN accounts a ON a.id = e.account_id
           WHERE e.status = 'scheduled' AND e.event_date <= ? ORDER BY e.event_date LIMIT ?""",
        (now_iso(), limit))


def attendance_analytics() -> dict:
    by_type = query_all("""SELECT type, COUNT(*) AS n, SUM(CASE WHEN is_qualifying THEN 1 ELSE 0 END) AS qualifying
                           FROM engagement_events WHERE status = 'completed' GROUP BY type ORDER BY n DESC""")
    by_seniority = query_all("""SELECT COALESCE(c.seniority, 'unknown') AS seniority, COUNT(*) AS n
                                FROM engagement_attendees ea JOIN contacts c ON c.id = ea.contact_id
                                JOIN engagement_events e ON e.id = ea.event_id WHERE e.status = 'completed'
                                GROUP BY COALESCE(c.seniority, 'unknown')""")
    influence = query_one(
        """SELECT COUNT(DISTINCT e.opportunity_id) AS opps FROM engagement_events e
           WHERE e.status = 'completed' AND e.is_qualifying = ? AND e.opportunity_id IS NOT NULL""", (True,)) or {}
    won = query_one(
        """SELECT COUNT(DISTINCT o.id) AS n, COALESCE(SUM(o.amount),0) AS total FROM opportunities o
           JOIN engagement_events e ON e.opportunity_id = o.id AND e.status = 'completed' AND e.is_qualifying = ?
           WHERE o.stage = 'closed_won'""", (True,)) or {}
    return {"by_type": by_type, "by_seniority": by_seniority,
            "influenced_opps": influence.get("opps") or 0,
            "won_after_engagement": won.get("n") or 0, "won_value_after_engagement": won.get("total") or 0}


def ics_for(events: list[dict]) -> str:
    """RFC 5545 calendar file so scheduled tours/demos land in the facilitator's calendar."""
    def esc(s): return str(s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Infratel//Nexus 360//EN", "CALSCALE:GREGORIAN"]
    for e in events:
        start = (parse_dt(e["event_date"]) or datetime.now(timezone.utc))
        end = start + timedelta(hours=2)
        lines += ["BEGIN:VEVENT", f"UID:{e['id']}@nexus360", f"DTSTAMP:{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}",
                  f"DTSTART:{start:%Y%m%dT%H%M%SZ}", f"DTEND:{end:%Y%m%dT%H%M%SZ}",
                  f"SUMMARY:{esc(e.get('title') or e['type'])}",
                  f"DESCRIPTION:{esc('Account: ' + str(e.get('company_name', '')) + chr(10) + (e.get('follow_up_actions') or ''))}",
                  "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"
