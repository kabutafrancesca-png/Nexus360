"""VSI & ABM Engine module.  OWNER: Member 4

Implements:
- Revenue ranking by vertical, sector heatmap
- Top account ranking (strategic value score)
- Account map (subsidiaries), white-space analysis
- Buying committee relationship graph (contacts by decision_role)
- Strategic account intelligence & opportunity scoring for ABM

Conventions:
  - Page routes render templates in app/templates/vsi/
  - JSON API routes live under /vsi/api/... and return api_ok()/api_error()
  - Protect every route with @login_required or @role_required(...)
  - Call audit(...) on create/update/delete
"""
from flask import Blueprint, render_template, request, session
from app.db import query_all, query_one, execute
from app.utils import api_ok, api_error, audit
from app.modules.auth.routes import login_required, role_required
from app.modules.vsi import service

bp = Blueprint("vsi", __name__)


@bp.route("/")
@login_required
def index():
    return render_template("vsi/index.html", title="VSI & ABM Engine")


@bp.route("/api/ping")
@login_required
def ping():
    return api_ok("vsi module is wired up")


# ---------------------------------------------------------------------------
# Revenue & Vertical Analytics
# ---------------------------------------------------------------------------

@bp.route("/api/vertical-revenue", methods=["GET"])
@login_required
def api_vertical_revenue():
    """Get revenue ranking by vertical."""
    data = service.get_vertical_revenue_ranking()
    return api_ok(data)


@bp.route("/api/sector-heatmap", methods=["GET"])
@login_required
def api_sector_heatmap():
    """Get sector snapshot data for heatmap visualization."""
    data = service.get_sector_heatmap()
    return api_ok(data)


# ---------------------------------------------------------------------------
# Strategic Account Intelligence
# ---------------------------------------------------------------------------

@bp.route("/api/top-accounts", methods=["GET"])
@login_required
def api_top_accounts():
    """Get top accounts ranked by strategic value score."""
    try:
        limit = int(request.args.get("limit", 20))
    except (TypeError, ValueError):
        return api_error("limit must be an integer")
    
    limit = max(1, min(100, limit))
    data = service.get_top_accounts(limit=limit)
    return api_ok(data)


@bp.route("/api/accounts/<uuid:account_id>/strategic-score", methods=["GET"])
@login_required
def api_get_strategic_score(account_id):
    """Get strategic score calculation for an account."""
    result = service.calculate_strategic_score(str(account_id))
    if not result:
        return api_error("Account not found", 404)
    return api_ok(result)


@bp.route("/api/accounts/<uuid:account_id>/strategic-score", methods=["POST"])
@login_required
def api_recalculate_strategic_score(account_id):
    """Recalculate strategic score for an account."""
    result = service.calculate_strategic_score(str(account_id))
    if not result:
        return api_error("Account not found", 404)
    
    audit("recalculate", "strategic_score", str(account_id), 
          {"score": result["strategic_score"]})
    return api_ok(result)


@bp.route("/api/strategic-scores/recalculate-all", methods=["POST"])
@role_required("account_manager", "sales_manager", "admin")
def api_recalculate_all_scores():
    """Recalculate strategic scores for all accounts."""
    result = service.recalculate_all_strategic_scores()
    audit("bulk_recalculate", "strategic_score", None, 
          {"total_accounts": result["total_accounts"], "updated": result["updated"]})
    return api_ok(result)


# ---------------------------------------------------------------------------
# Buying Committee & Relationship Graph
# ---------------------------------------------------------------------------

@bp.route("/api/accounts/<uuid:account_id>/buying-committee", methods=["GET"])
@login_required
def api_buying_committee(account_id):
    """Get buying committee contacts with relationships for an account."""
    data = service.get_buying_committee(str(account_id))
    return api_ok(data)


# ---------------------------------------------------------------------------
# Account Hierarchy & White Space
# ---------------------------------------------------------------------------

@bp.route("/api/accounts/<uuid:account_id>/hierarchy", methods=["GET"])
@login_required
def api_account_hierarchy(account_id):
    """Get account hierarchy (parent and subsidiaries)."""
    result = service.get_account_hierarchy(str(account_id))
    if not result:
        return api_error("Account not found", 404)
    return api_ok(result)


@bp.route("/api/accounts/<uuid:account_id>/white-space", methods=["GET"])
@login_required
def api_white_space(account_id):
    """Get white space analysis for an account."""
    result = service.get_white_space_analysis(str(account_id))
    return api_ok(result)
