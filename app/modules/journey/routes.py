"""Experiential Journey Tracker.  OWNER: Person 3."""
import uuid
from flask import Blueprint, render_template, request, redirect, url_for, flash, session, Response
from app.db import query_all, query_one, execute
from app.utils import api_ok, api_error, audit, in_hours, now_iso, utcnow
from app.permissions import capability_required, can, redact
from app.modules.auth.routes import login_required
from app.modules.journey import service

bp = Blueprint("journey", __name__)


@bp.route("/")
@login_required
def index():
    return render_template("journey/index.html", title="Experiential Journey Tracker")


@bp.route("/new", methods=["GET", "POST"])
@capability_required("log_engagement")
def event_new():
    if request.method == "POST":
        f = request.form
        data = {k: f.get(k) for k in ("account_id", "opportunity_id", "type", "title", "tour_type", "event_date",
                                      "outcome_notes", "follow_up_actions", "sla_hours", "facilitator_id",
                                      "maturity_impact")}
        data["attendee_ids"] = f.getlist("attendee_ids")
        if f.get("is_qualifying_set"):                  # checkbox present only when the form rendered it
            data["is_qualifying"] = bool(f.get("is_qualifying"))
        try:
            res = service.log_engagement(data, session.get("user_id"))
        except (ValueError, LookupError) as e:
            flash(f"Could not log engagement: {e}")
            return redirect(url_for("journey.event_new", account_id=f.get("account_id", "")))
        audit("create", "engagement_event", res["event"]["id"],
              {"account_id": data["account_id"], "type": data["type"], "status": res["event"]["status"]})
        t = res["trigger"]
        if t.get("scheduled"):
            flash("Engagement scheduled — an outcome-logging prompt was created. Add it to your calendar with the .ics link.")
        elif t["fired"]:
            flash(f"Qualifying engagement logged. {t['next_best_action']}")
        else:
            flash("Engagement logged.")
        return redirect(url_for("journey.event_detail", event_id=res["event"]["id"]))

    account_id = request.args.get("account_id", "")
    opps, contacts = [], []
    if account_id:
        opps = query_all("SELECT id, name, maturity FROM opportunities WHERE account_id = ? AND stage NOT IN ('closed_won','closed_lost')", (account_id,))
        contacts = query_all("SELECT id, full_name, job_title FROM contacts WHERE account_id = ?", (account_id,))
    return render_template("journey/event_form.html", title="Log Engagement",
                           accounts=query_all("SELECT id, company_name FROM accounts ORDER BY company_name"),
                           opps=opps, contacts=contacts, selected_account=account_id,
                           users=query_all("SELECT id, full_name FROM users WHERE is_active = ? ORDER BY full_name", (True,)),
                           defaults=service.ENGAGEMENT_DEFAULTS, labels=service.TYPE_LABELS,
                           now=utcnow().strftime("%Y-%m-%dT%H:%M"))


@bp.route("/events/<event_id>")
@login_required
def event_detail(event_id):
    event = service.get_event(event_id)
    if not event:
        return "Not found", 404
    attendees = query_all("""SELECT c.full_name, c.job_title, c.decision_role, c.seniority FROM engagement_attendees ea
                             JOIN contacts c ON c.id = ea.contact_id WHERE ea.event_id = ?""", (event_id,))
    tasks = query_all("SELECT * FROM tasks WHERE event_id = ? ORDER BY due_at", (event_id,))
    history = query_all("""SELECT h.*, u.full_name AS who FROM opportunity_history h LEFT JOIN users u ON u.id = h.changed_by
                           WHERE h.opportunity_id = ? ORDER BY h.changed_at DESC LIMIT 5""",
                        (event["opportunity_id"],)) if event["opportunity_id"] else []
    audit("view", "engagement_event", event_id)
    return render_template("journey/event_detail.html", title="Engagement", event=event, attendees=attendees,
                           tasks=tasks, history=history,
                           suggestions=service.suggest_next_actions(event["account_id"], event["opportunity_id"]),
                           contacts=query_all("SELECT id, full_name, job_title FROM contacts WHERE account_id = ?", (event["account_id"],)))


@bp.route("/events/<event_id>/complete", methods=["POST"])
@capability_required("log_engagement")
def event_complete(event_id):
    f = request.form
    try:
        res = service.complete_engagement(event_id, {
            "outcome_notes": f.get("outcome_notes"), "follow_up_actions": f.get("follow_up_actions"),
            "attendee_ids": f.getlist("attendee_ids"), "sla_hours": f.get("sla_hours")}, session.get("user_id"))
    except (ValueError, LookupError) as e:
        flash(f"Could not complete: {e}")
        return redirect(url_for("journey.event_detail", event_id=event_id))
    audit("update", "engagement_event", event_id, {"status": ["scheduled", "completed"]})
    flash(res["trigger"]["next_best_action"] if res["trigger"]["fired"] else "Engagement completed.")
    return redirect(url_for("journey.event_detail", event_id=event_id))


@bp.route("/events/<event_id>/cancel", methods=["POST"])
@capability_required("log_engagement")
def event_cancel(event_id):
    ok = service.cancel_engagement(event_id)
    if ok:
        audit("update", "engagement_event", event_id, {"status": ["scheduled", "cancelled"]})
    flash("Engagement cancelled." if ok else "Only scheduled engagements can be cancelled.")
    return redirect(url_for("journey.event_detail", event_id=event_id))


@bp.route("/events/<event_id>.ics")
@login_required
def event_ics(event_id):
    ev = service.get_event(event_id)
    if not ev:
        return "Not found", 404
    return Response(service.ics_for([ev]), mimetype="text/calendar",
                    headers={"Content-Disposition": f"attachment; filename=engagement-{event_id[:8]}.ics"})


@bp.route("/calendar.ics")
@login_required
def calendar_ics():
    rows = query_all("""SELECT e.*, a.company_name FROM engagement_events e JOIN accounts a ON a.id = e.account_id
                        WHERE e.status = 'scheduled' ORDER BY e.event_date""")
    return Response(service.ics_for(rows), mimetype="text/calendar",
                    headers={"Content-Disposition": "attachment; filename=nexus360-engagements.ics"})


@bp.route("/account/<account_id>")
@login_required
def account_history(account_id):
    account = query_one("SELECT id, company_name FROM accounts WHERE id = ?", (account_id,))
    if not account:
        return "Not found", 404
    events = query_all("""SELECT e.*, o.name AS opp_name FROM engagement_events e
                          LEFT JOIN opportunities o ON o.id = e.opportunity_id
                          WHERE e.account_id = ? ORDER BY e.event_date DESC""", (account_id,))
    return render_template("journey/account_history.html", title=f"Engagements — {account['company_name']}",
                           account=account, events=events, suggestions=service.suggest_next_actions(account_id))


# ── Tasks ─────────────────────────────────────────────────────────────────────

@bp.route("/tasks")
@login_required
def tasks():
    service.sync_overdue_tasks()
    scope = request.args.get("scope", "mine")
    sql = """SELECT t.*, a.company_name, u.full_name AS assignee_name FROM tasks t
             LEFT JOIN accounts a ON a.id = t.account_id LEFT JOIN users u ON u.id = t.assigned_to
             WHERE t.status != 'done'"""
    params = []
    if scope == "mine":
        sql += " AND t.assigned_to = ?"; params.append(session["user_id"])
    sql += " ORDER BY t.due_at"
    return render_template("journey/tasks.html", title="Tasks", tasks=query_all(sql, params), scope=scope,
                           accounts=query_all("SELECT id, company_name FROM accounts ORDER BY company_name"))


@bp.route("/tasks/new", methods=["POST"])
@login_required
def task_new():
    f = request.form
    if not (f.get("title") or "").strip():
        flash("Task title is required.")
        return redirect(url_for("journey.tasks"))
    hours = int(f.get("sla_hours") or 48)
    tid = str(uuid.uuid4())
    execute("""INSERT INTO tasks (id, title, description, assigned_to, account_id, due_at, sla_hours, status, kind)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (tid, f["title"].strip(), f.get("description"), session["user_id"], f.get("account_id") or None,
             in_hours(hours), hours, "open", "manual"))
    audit("create", "task", tid, {"title": f["title"]})
    flash("Task created.")
    return redirect(url_for("journey.tasks"))


@bp.route("/tasks/<task_id>/complete", methods=["POST"])
@login_required
def task_complete(task_id):
    execute("UPDATE tasks SET status = 'done', completed_at = CURRENT_TIMESTAMP WHERE id = ?", (task_id,))
    audit("update", "task", task_id, {"status": "done"})
    return redirect(request.referrer or url_for("journey.tasks"))


# ── Notifications ─────────────────────────────────────────────────────────────

@bp.route("/notifications")
@login_required
def notifications():
    rows = query_all("SELECT * FROM notifications WHERE user_id = ? ORDER BY created_at DESC LIMIT 100", (session["user_id"],))
    return render_template("journey/notifications.html", title="Notifications", items=rows)


@bp.route("/notifications/<nid>/read", methods=["POST"])
@login_required
def notification_read(nid):
    execute("UPDATE notifications SET is_read = ? WHERE id = ? AND user_id = ?", (True, nid, session["user_id"]))
    link = request.form.get("next")
    return redirect(link if link and link.startswith("/") else url_for("journey.notifications"))


@bp.route("/notifications/read-all", methods=["POST"])
@login_required
def notifications_read_all():
    execute("UPDATE notifications SET is_read = ? WHERE user_id = ?", (True, session["user_id"]))
    return redirect(url_for("journey.notifications"))


# ── API ───────────────────────────────────────────────────────────────────────

@bp.route("/api/account/<account_id>/contacts")
@login_required
def api_contacts(account_id):
    return api_ok(query_all("SELECT id, full_name, job_title, decision_role FROM contacts WHERE account_id = ?", (account_id,)))


@bp.route("/api/account/<account_id>/opportunities")
@login_required
def api_opps(account_id):
    return api_ok(query_all("""SELECT id, name, maturity FROM opportunities
                               WHERE account_id = ? AND stage NOT IN ('closed_won','closed_lost')""", (account_id,)))


# ═══════════════════════════════════════════════════════════════════════════════
# JSON API (SPA)
# ═══════════════════════════════════════════════════════════════════════════════

from app.modules.pipeline import service as pipeline_service  # noqa: E402


@bp.route("/api/meta", methods=["GET"])
@login_required
def api_meta():
    accounts = pipeline_service.serialize_rows(
        query_all("SELECT id, company_name, tier, status, owner_id FROM accounts ORDER BY company_name"))
    users = pipeline_service.serialize_rows(
        query_all("SELECT id, full_name, email, role FROM users WHERE is_active = ? ORDER BY full_name", (True,)))
    defaults = {k: {"qualifying": v[0], "impact": v[1], "sla_hours": v[2], "label": service.TYPE_LABELS[k]}
                for k, v in service.ENGAGEMENT_DEFAULTS.items()}
    return api_ok({
        "accounts": accounts, "users": users,
        "engagement_types": list(service.ENGAGEMENT_TYPES),
        "engagement_defaults": defaults,
        "task_statuses": list(service.TASK_STATUSES),
        "current_user": {"id": session.get("user_id"), "role": session.get("role"),
                         "full_name": session.get("full_name")},
    })


@bp.route("/api/accounts/<account_id>/context", methods=["GET"])
@login_required
def api_account_context(account_id):
    aid = str(account_id)
    account = query_one("SELECT id, company_name, tier, status FROM accounts WHERE id = ?", (aid,))
    if not account:
        return api_error("Account not found", 404)
    contacts = pipeline_service.serialize_rows(query_all(
        """SELECT id, full_name, job_title, email, decision_role, sentiment
           FROM contacts WHERE account_id = ? ORDER BY full_name""", (aid,)))
    opportunities = pipeline_service.serialize_rows(query_all(
        """SELECT id, name, stage, maturity, maturity_score, win_probability, amount
           FROM opportunities WHERE account_id = ? AND stage NOT IN ('closed_won', 'closed_lost')
           ORDER BY updated_at DESC""", (aid,)))
    return api_ok({"account": pipeline_service.serialize_row(account),
                   "contacts": contacts, "opportunities": opportunities})


# ── Engagement events ─────────────────────────────────────────────────────────

@bp.route("/api/engagements", methods=["GET"])
@login_required
def api_list_engagements():
    account_id = request.args.get("account_id", "").strip()
    eng_type = request.args.get("type", "").strip()
    qualifying_only = request.args.get("qualifying_only", "").strip() in ("1", "true", "yes")
    if eng_type and eng_type not in service.ENGAGEMENT_TYPES:
        return api_error(f"Invalid engagement type: {eng_type}")
    clauses, params = [], []
    if account_id:
        clauses.append("e.account_id = ?"); params.append(account_id)
    if eng_type:
        clauses.append("e.type = ?"); params.append(eng_type)
    if qualifying_only:
        clauses.append("e.is_qualifying = ?"); params.append(True)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    events = pipeline_service.serialize_rows(query_all(
        f"""SELECT e.*, a.company_name, o.name AS opportunity_name,
                   o.maturity AS opportunity_maturity, u.full_name AS facilitator_name
            FROM engagement_events e
            JOIN accounts a ON a.id = e.account_id
            LEFT JOIN opportunities o ON o.id = e.opportunity_id
            LEFT JOIN users u ON u.id = e.facilitator_id
            {where}
            ORDER BY e.event_date DESC, e.created_at DESC""", tuple(params)))
    if events:
        attendee_rows = pipeline_service.serialize_rows(query_all(
            """SELECT ea.event_id, c.id, c.full_name, c.job_title, c.decision_role
               FROM engagement_attendees ea JOIN contacts c ON c.id = ea.contact_id"""))
        by_event = {}
        for row in attendee_rows:
            eid = row.pop("event_id")
            by_event.setdefault(eid, []).append(row)
        for ev in events:
            ev["attendees"] = by_event.get(ev["id"], [])
    return api_ok(events)


@bp.route("/api/engagements", methods=["POST"])
@login_required
def api_create_engagement():
    data = request.get_json(silent=True) or {}
    try:
        result = service.log_engagement(data, facilitator_id=session.get("user_id"))
    except ValueError as exc:
        return api_error(str(exc), 400)
    except LookupError as exc:
        return api_error(str(exc), 404)
    audit("create", "engagement_event", result["event"]["id"],
          {"account_id": result["event"]["account_id"],
           "opportunity_id": result["event"].get("opportunity_id"),
           "type": result["event"]["type"],
           "is_qualifying": bool(result["event"].get("is_qualifying")),
           "attendees": len(result["attendees"]),
           "trigger_fired": result["trigger"]["fired"]})
    return api_ok(result), 201


# ── Tasks (SLA follow-ups) ────────────────────────────────────────────────────

_TASK_SELECT = """SELECT t.*, a.company_name, o.name AS opportunity_name, u.full_name AS assignee_name
                  FROM tasks t
                  LEFT JOIN accounts a ON a.id = t.account_id
                  LEFT JOIN opportunities o ON o.id = t.opportunity_id
                  LEFT JOIN users u ON u.id = t.assigned_to"""


@bp.route("/api/tasks", methods=["GET"])
@login_required
def api_list_tasks():
    service.sync_overdue_tasks()
    status = request.args.get("status", "").strip()
    account_id = request.args.get("account_id", "").strip()
    mine = request.args.get("mine", "").strip() in ("1", "true", "yes")
    if status and status not in service.TASK_STATUSES:
        return api_error(f"Invalid task status: {status}")
    clauses, params = [], []
    if status:
        clauses.append("t.status = ?"); params.append(status)
    if account_id:
        clauses.append("t.account_id = ?"); params.append(account_id)
    if mine and session.get("user_id"):
        clauses.append("t.assigned_to = ?"); params.append(session.get("user_id"))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = query_all(
        f"""{_TASK_SELECT} {where}
            ORDER BY CASE t.status WHEN 'overdue' THEN 0 WHEN 'open' THEN 1 WHEN 'in_progress' THEN 2 ELSE 3 END,
                     t.due_at ASC""", tuple(params))
    return api_ok(pipeline_service.serialize_rows(rows))


@bp.route("/api/tasks", methods=["POST"])
@login_required
def api_create_task():
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "").strip()
    if not title:
        return api_error("title is required")
    try:
        sla_hours = int(data.get("sla_hours") or 48)
    except (TypeError, ValueError):
        return api_error("sla_hours must be an integer")
    sla_hours = max(1, min(720, sla_hours))
    due_at = data.get("due_at")
    if due_at:
        parsed = pipeline_service.parse_dt(due_at)
        due_iso = parsed.isoformat(timespec="seconds") if parsed else None
    else:
        due_iso = (_dt.now(_tz.utc) + _td(hours=sla_hours)).isoformat(timespec="seconds")
    task_id = str(uuid.uuid4())
    execute("""INSERT INTO tasks (id, title, description, assigned_to, account_id, opportunity_id, due_at, sla_hours, status)
               VALUES (?,?,?,?,?,?,?,?,'open')""",
            (task_id, title, (data.get("description") or "").strip() or None,
             data.get("assigned_to") or session.get("user_id"),
             (data.get("account_id") or "").strip() or None,
             (data.get("opportunity_id") or "").strip() or None, due_iso, sla_hours))
    row = query_one(f"{_TASK_SELECT} WHERE t.id = ?", (task_id,))
    audit("create", "task", task_id, {"title": title, "sla_hours": sla_hours})
    return api_ok(pipeline_service.serialize_row(row)), 201


@bp.route("/api/tasks/<task_id>", methods=["PATCH"])
@login_required
def api_update_task(task_id):
    tid = str(task_id)
    existing = query_one("SELECT * FROM tasks WHERE id = ?", (tid,))
    if not existing:
        return api_error("Task not found", 404)
    data = request.get_json(silent=True) or {}
    new_status = (data.get("status") or "").strip()
    if new_status not in service.TASK_STATUSES:
        return api_error(f"Invalid task status: {new_status}")
    from datetime import datetime as _dt, timezone as _tz
    completed_at = _dt.now(_tz.utc).isoformat(timespec="seconds") if new_status == "done" else None
    execute("UPDATE tasks SET status = ?, completed_at = ? WHERE id = ?", (new_status, completed_at, tid))
    audit("update", "task", tid, {"status": [existing["status"], new_status]})
    row = query_one(f"{_TASK_SELECT} WHERE t.id = ?", (tid,))
    return api_ok(pipeline_service.serialize_row(row))


# ── Notifications ─────────────────────────────────────────────────────────────

@bp.route("/api/notifications", methods=["GET"])
@login_required
def api_list_notifications():
    uid, role = session.get("user_id"), session.get("role")
    scope = request.args.get("scope", "").strip()
    if scope == "all" and role in ("admin", "sales_manager"):
        rows = query_all("""SELECT n.*, u.full_name AS recipient_name FROM notifications n
                            LEFT JOIN users u ON u.id = n.user_id
                            ORDER BY n.created_at DESC LIMIT 50""")
    else:
        rows = query_all("""SELECT n.*, u.full_name AS recipient_name FROM notifications n
                            LEFT JOIN users u ON u.id = n.user_id
                            WHERE n.user_id = ?
                            ORDER BY n.created_at DESC LIMIT 50""", (uid,))
    rows = pipeline_service.serialize_rows(rows)
    return api_ok({"items": rows, "unread_count": sum(1 for r in rows if not r.get("is_read"))})


@bp.route("/api/notifications/<notif_id>/read", methods=["PATCH"])
@login_required
def api_mark_notification_read(notif_id):
    nid = str(notif_id)
    existing = query_one("SELECT id, user_id FROM notifications WHERE id = ?", (nid,))
    if not existing:
        return api_error("Notification not found", 404)
    if str(existing["user_id"]) != str(session.get("user_id")) and session.get("role") != "admin":
        return api_error("Forbidden", 403)
    execute("UPDATE notifications SET is_read = ? WHERE id = ?", (True, nid))
    return api_ok({"id": nid, "is_read": True})


@bp.route("/api/notifications/read-all", methods=["POST"])
@login_required
def api_mark_all_notifications_read():
    execute("UPDATE notifications SET is_read = ? WHERE user_id = ? AND NOT is_read",
            (True, session.get("user_id")))
    return api_ok({"marked_read": True})


# ── Analytics ─────────────────────────────────────────────────────────────────

@bp.route("/api/analytics", methods=["GET"])
@login_required
def api_analytics():
    service.sync_overdue_tasks()
    events = query_all("""SELECT e.id, e.account_id, e.type, e.is_qualifying, e.maturity_impact, a.company_name
                           FROM engagement_events e JOIN accounts a ON a.id = e.account_id""")
    attendees = query_all("""SELECT ea.event_id, c.id AS contact_id, c.decision_role
                             FROM engagement_attendees ea JOIN contacts c ON c.id = ea.contact_id""")
    tasks = query_all("SELECT id, status FROM tasks")

    type_counts = {t: 0 for t in service.ENGAGEMENT_TYPES}
    account_stats = {}
    qualifying_count = 0
    for ev in events:
        if ev["type"] in type_counts:
            type_counts[ev["type"]] += 1
        if ev.get("is_qualifying"):
            qualifying_count += 1
        entry = account_stats.setdefault(str(ev["account_id"]),
                                         {"account_id": str(ev["account_id"]), "company_name": ev["company_name"],
                                          "events": 0, "qualifying_events": 0, "attendees": 0})
        entry["events"] += 1
        if ev.get("is_qualifying"):
            entry["qualifying_events"] += 1

    ev_to_acc = {str(ev["id"]): str(ev["account_id"]) for ev in events}
    role_counts, unique_contacts = {}, set()
    for att in attendees:
        unique_contacts.add(str(att["contact_id"]))
        role = att.get("decision_role") or "user"
        role_counts[role] = role_counts.get(role, 0) + 1
        aid = ev_to_acc.get(str(att["event_id"]))
        if aid and aid in account_stats:
            account_stats[aid]["attendees"] += 1

    task_counts = {s: 0 for s in service.TASK_STATUSES}
    for t in tasks:
        if t["status"] in task_counts:
            task_counts[t["status"]] += 1

    top_accounts = sorted(account_stats.values(),
                          key=lambda x: (x["qualifying_events"], x["events"], x["attendees"]), reverse=True)[:10]
    return api_ok({
        "kpis": {"total_engagements": len(events), "qualifying_engagements": qualifying_count,
                 "total_attendees": len(attendees), "unique_contacts_engaged": len(unique_contacts),
                 "open_tasks": task_counts["open"] + task_counts["in_progress"],
                 "overdue_tasks": task_counts["overdue"], "completed_tasks": task_counts["done"]},
        "by_type": [{"type": t, "label": service.TYPE_LABELS[t], "count": type_counts[t]}
                    for t in service.ENGAGEMENT_TYPES],
        "by_decision_role": [{"role": r, "count": c} for r, c in
                              sorted(role_counts.items(), key=lambda x: x[1], reverse=True)],
        "task_breakdown": task_counts,
        "top_accounts": top_accounts,
    })
