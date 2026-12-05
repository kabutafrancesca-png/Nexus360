"""Experiential Journey Tracker.  OWNER: Person 3."""
import uuid
from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from app.db import query_all, query_one, execute
from app.utils import api_ok, api_error, audit
from app.modules.auth.routes import login_required, role_required

bp = Blueprint("journey", __name__)


# ── Engagement list ───────────────────────────────────────────────────────────

@bp.route("/")
@login_required
def index():
    events = query_all("""
        SELECT e.*, a.company_name,
               o.name AS opp_name, o.maturity AS opp_maturity
        FROM   engagement_events e
        JOIN   accounts a ON a.id = e.account_id
        LEFT JOIN opportunities o ON o.id = e.opportunity_id
        ORDER  BY e.event_date DESC""")
    return render_template("journey/index.html", title="Journey Tracker", events=events)


# ── Log new engagement ────────────────────────────────────────────────────────

@bp.route("/new", methods=["GET", "POST"])
@login_required
def event_new():
    accounts = query_all("SELECT id, company_name FROM accounts ORDER BY company_name")
    if request.method == "POST":
        f = request.form
        account_id     = f["account_id"]
        opportunity_id = f.get("opportunity_id") or None
        is_qualifying  = 1 if f.get("is_qualifying") else 0
        impact         = int(f.get("maturity_impact") or 0)
        event_id       = str(uuid.uuid4())

        execute("""INSERT INTO engagement_events
                     (id, account_id, opportunity_id, type, title, tour_type,
                      event_date, facilitator_id, outcome_notes,
                      follow_up_actions, is_qualifying, maturity_impact)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (event_id, account_id, opportunity_id,
                 f.get("type","meeting"), f.get("title"),
                 f.get("tour_type"), f["event_date"],
                 session.get("user_id"), f.get("outcome_notes"),
                 f.get("follow_up_actions"), is_qualifying, impact))

        # Add attendees (comma-separated contact IDs from multi-select)
        for cid in request.form.getlist("attendee_ids"):
            execute("INSERT OR IGNORE INTO engagement_attendees (event_id, contact_id) VALUES (?,?)",
                    (event_id, cid))

        audit("create", "engagement_event", event_id,
              {"account_id": account_id, "type": f.get("type")})

        # ── Qualifying trigger ────────────────────────────────────────────────
        if is_qualifying and opportunity_id:
            _trigger_maturity_bump(event_id, opportunity_id, impact)

        flash("Engagement logged.")
        return redirect(url_for("journey.event_detail", event_id=event_id))

    # Pre-load contacts for selected account (populated via JS on change)
    account_id = request.args.get("account_id", "")
    opps = []
    contacts = []
    if account_id:
        opps     = query_all("""SELECT id, name FROM opportunities
                                 WHERE account_id=?
                                   AND stage NOT IN ('closed_won','closed_lost')""",
                             (account_id,))
        contacts = query_all("SELECT id, full_name, job_title FROM contacts WHERE account_id=?",
                             (account_id,))

    return render_template("journey/event_form.html", title="Log Engagement",
                           accounts=accounts, opps=opps,
                           contacts=contacts, selected_account=account_id)


# ── Event detail ─────────────────────────────────────────────────────────────

@bp.route("/events/<event_id>")
@login_required
def event_detail(event_id):
    event = query_one("""
        SELECT e.*, a.company_name, o.name AS opp_name, o.maturity AS opp_maturity
        FROM   engagement_events e
        JOIN   accounts a ON a.id = e.account_id
        LEFT JOIN opportunities o ON o.id = e.opportunity_id
        WHERE  e.id = ?""", (event_id,))
    if not event: return "Not found", 404

    attendees = query_all("""
        SELECT c.full_name, c.job_title, c.decision_role
        FROM   engagement_attendees ea
        JOIN   contacts c ON c.id = ea.contact_id
        WHERE  ea.event_id = ?""", (event_id,))

    tasks = query_all("""SELECT * FROM tasks WHERE event_id=? ORDER BY due_at""",
                      (event_id,))
    audit("view", "engagement_event", event_id)
    return render_template("journey/event_detail.html", title="Engagement",
                           event=event, attendees=attendees, tasks=tasks)


# ── Account engagement history ────────────────────────────────────────────────

@bp.route("/account/<account_id>")
@login_required
def account_history(account_id):
    account = query_one("SELECT id, company_name FROM accounts WHERE id=?", (account_id,))
    if not account: return "Not found", 404
    events = query_all("""
        SELECT e.*, o.name AS opp_name
        FROM   engagement_events e
        LEFT JOIN opportunities o ON o.id = e.opportunity_id
        WHERE  e.account_id = ?
        ORDER  BY e.event_date DESC""", (account_id,))
    return render_template("journey/account_history.html",
                           title=f"Engagements — {account['company_name']}",
                           account=account, events=events)


# ── Tasks ─────────────────────────────────────────────────────────────────────

@bp.route("/tasks")
@login_required
def tasks():
    rows = query_all("""
        SELECT t.*, a.company_name, u.full_name AS assignee_name
        FROM   tasks t
        LEFT JOIN accounts a ON a.id = t.account_id
        LEFT JOIN users    u ON u.id = t.assigned_to
        WHERE  t.status != 'done'
        ORDER  BY t.due_at""")
    return render_template("journey/tasks.html", title="Tasks", tasks=rows)


@bp.route("/tasks/<task_id>/complete", methods=["POST"])
@login_required
def task_complete(task_id):
    execute("""UPDATE tasks SET status='done', completed_at=datetime('now')
               WHERE id=?""", (task_id,))
    audit("update", "task", task_id, {"status": "done"})
    return redirect(url_for("journey.tasks"))


# ── API ───────────────────────────────────────────────────────────────────────

@bp.route("/api/account/<account_id>/contacts")
@login_required
def api_contacts(account_id):
    return api_ok(query_all(
        "SELECT id, full_name, job_title FROM contacts WHERE account_id=?",
        (account_id,)))


@bp.route("/api/account/<account_id>/opportunities")
@login_required
def api_opps(account_id):
    return api_ok(query_all(
        """SELECT id, name, maturity FROM opportunities
           WHERE account_id=? AND stage NOT IN ('closed_won','closed_lost')""",
        (account_id,)))


# ── Internal helper ───────────────────────────────────────────────────────────

def _trigger_maturity_bump(event_id, opp_id, delta):
    """Bump maturity, create follow-up task, notify sales manager."""
    from app.modules.pipeline.service import recalculate_maturity
    opp = recalculate_maturity(opp_id, delta=delta,
                               reason="qualifying engagement logged",
                               changed_by=session.get("user_id"))

    # Create follow-up task (SLA: 48 h)
    task_id = str(uuid.uuid4())
    execute("""INSERT INTO tasks
                 (id, title, description, assigned_to, account_id,
                  opportunity_id, event_id, sla_hours, status,
                  due_at)
               VALUES (?,?,?,?,?,?,?,?,?,datetime('now','+48 hours'))""",
            (task_id,
             f"Follow up after engagement — {opp['name']}",
             "Qualifying engagement logged. Follow up with the account.",
             session.get("user_id"), opp["account_id"],
             opp_id, event_id, 48, "open"))

    # Notify sales managers
    managers = query_all("""SELECT id FROM users
                             WHERE role IN ('sales_manager','admin')
                               AND is_active=1""")
    for m in managers:
        execute("""INSERT INTO notifications (id, user_id, title, body, link)
                   VALUES (?,?,?,?,?)""",
                (str(uuid.uuid4()), m["id"],
                 f"Maturity bump: {opp['name']}",
                 f"A qualifying engagement raised maturity to {opp['maturity']}.",
                 f"/pipeline/opportunities/{opp_id}"))
