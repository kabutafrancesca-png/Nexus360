"""VSI & ABM Engine.  OWNER: Person 4."""
from flask import Blueprint, render_template, request
from app.db import query_all, query_one
from app.utils import api_ok, audit
from app.modules.auth.routes import login_required, role_required

bp = Blueprint("vsi", __name__)


@bp.route("/")
@login_required
def index():
    verticals  = _vertical_revenue()
    top_accs   = _top_accounts()
    audit("view", "vsi_dashboard")
    return render_template("vsi/index.html", title="VSI & ABM",
                           verticals=verticals, top_accs=top_accs)


@bp.route("/account/<account_id>")
@login_required
def account_map(account_id):
    account    = query_one("""SELECT a.*, v.name AS vertical_name
                               FROM accounts a LEFT JOIN verticals v ON v.id=a.vertical_id
                               WHERE a.id=?""", (account_id,))
    if not account: return "Not found", 404
    committee  = query_all("""SELECT * FROM contacts
                               WHERE account_id=?
                               ORDER BY decision_role, full_name""", (account_id,))
    subsidiaries = query_all("""SELECT * FROM accounts
                                 WHERE parent_account_id=?""", (account_id,))
    white_space  = query_all("""SELECT * FROM white_space
                                 WHERE account_id=? AND status='open'""", (account_id,))
    opps         = query_all("""SELECT o.*, p.name AS product_name
                                 FROM opportunities o
                                 LEFT JOIN products p ON p.id=o.product_id
                                 WHERE o.account_id=?
                                   AND o.stage NOT IN ('closed_won','closed_lost')""",
                             (account_id,))
    audit("view", "account_map", account_id)
    return render_template("vsi/account_map.html",
                           title=f"ABM — {account['company_name']}",
                           account=account, committee=committee,
                           subsidiaries=subsidiaries,
                           white_space=white_space, opps=opps)


# ── API ───────────────────────────────────────────────────────────────────────

@bp.route("/api/vertical-revenue")
@login_required
def api_vertical_revenue():
    return api_ok(_vertical_revenue())


@bp.route("/api/top-accounts")
@login_required
def api_top_accounts():
    return api_ok(_top_accounts())


@bp.route("/api/committee/<account_id>")
@login_required
def api_committee(account_id):
    return api_ok(query_all("""SELECT full_name, job_title, decision_role, sentiment
                                FROM contacts WHERE account_id=?
                                ORDER BY decision_role""", (account_id,)))


# ── Helpers ───────────────────────────────────────────────────────────────────

def _vertical_revenue():
    return query_all("""
        SELECT v.id, v.name AS vertical,
               COUNT(DISTINCT a.id)              AS accounts,
               COALESCE(SUM(a.contracted_revenue),0) AS revenue,
               COALESCE(SUM(o.weighted_amount),0)    AS pipeline
        FROM   verticals v
        LEFT JOIN accounts a ON a.vertical_id=v.id AND a.status != 'churned'
        LEFT JOIN opportunities o ON o.account_id=a.id
                                  AND o.stage NOT IN ('closed_won','closed_lost')
        GROUP  BY v.id, v.name
        ORDER  BY revenue DESC""")


def _top_accounts():
    return query_all("""
        SELECT a.id, a.company_name, a.tier, a.status, a.health_score,
               a.contracted_revenue, a.strategic_score, v.name AS vertical,
               (SELECT COUNT(*) FROM opportunities o
                WHERE o.account_id=a.id
                  AND o.stage NOT IN ('closed_won','closed_lost')) AS open_opps
        FROM   accounts a
        LEFT JOIN verticals v ON v.id=a.vertical_id
        WHERE  a.status != 'churned'
        ORDER  BY a.contracted_revenue DESC
        LIMIT  20""")
