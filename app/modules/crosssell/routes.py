"""Cross-Sell & Upsell Engine module.  OWNER: Member 5

Implements:
- Usage analytics from usage_metrics
- Rule-based recommendation engine with scoring/probability
- Ranked list: probability x revenue impact, with transparent signals
- Accept / dismiss recommendations, track conversion
- Convert recommendations to opportunities

Conventions:
  - Page routes render templates in app/templates/crosssell/
  - JSON API routes live under /crosssell/api/... and return api_ok()/api_error()
  - Protect every route with @login_required or @role_required(...)
  - Call audit(...) on create/update/delete
"""
from flask import Blueprint, render_template, request, session
from app.db import query_all, query_one, execute
from app.utils import api_ok, api_error, audit
from app.modules.auth.routes import login_required, role_required
from app.modules.crosssell import service

bp = Blueprint("crosssell", __name__)


@bp.route("/")
@login_required
def index():
    return render_template("crosssell/index.html", title="Cross-Sell & Upsell Engine")


@bp.route("/api/ping")
@login_required
def ping():
    return api_ok("crosssell module is wired up")


# ---------------------------------------------------------------------------
# Usage Analytics
# ---------------------------------------------------------------------------

@bp.route("/api/accounts/<uuid:account_id>/usage", methods=["GET"])
@login_required
def api_account_usage(account_id):
    """Get usage metrics for an account."""
    data = service.get_account_usage_metrics(str(account_id))
    return api_ok(data)


@bp.route("/api/accounts/<uuid:account_id>/services", methods=["GET"])
@login_required
def api_account_services(account_id):
    """Get active services for an account."""
    data = service.get_account_services(str(account_id))
    return api_ok(data)


# ---------------------------------------------------------------------------
# Recommendation Engine
# ---------------------------------------------------------------------------

@bp.route("/api/recommendations", methods=["GET"])
@login_required
def api_list_recommendations():
    """Get all recommendations, ranked by priority score."""
    status = request.args.get("status", "").strip() or None
    
    if status and status not in ("suggested", "accepted", "dismissed", "converted"):
        return api_error(f"Invalid status: {status}")
    
    try:
        limit = int(request.args.get("limit", 50))
    except (TypeError, ValueError):
        return api_error("limit must be an integer")
    
    limit = max(1, min(200, limit))
    data = service.get_all_recommendations(status=status, limit=limit)
    return api_ok(data)


@bp.route("/api/accounts/<uuid:account_id>/recommendations", methods=["GET"])
@login_required
def api_account_recommendations(account_id):
    """Get recommendations for a specific account."""
    status = request.args.get("status", "").strip() or None
    
    if status and status not in ("suggested", "accepted", "dismissed", "converted"):
        return api_error(f"Invalid status: {status}")
    
    data = service.get_recommendations_for_account(str(account_id), status=status)
    return api_ok(data)


@bp.route("/api/accounts/<uuid:account_id>/recommendations/generate", methods=["POST"])
@login_required
def api_generate_recommendations(account_id):
    """Generate recommendations for an account using the rule engine."""
    recommendations = service.generate_recommendations(
        str(account_id), 
        user_id=session.get("user_id")
    )
    
    if recommendations is None:
        return api_error("Account not found", 404)
    
    audit("generate", "recommendations", str(account_id), 
          {"count": len(recommendations)})
    
    return api_ok({
        "account_id": str(account_id),
        "recommendations": recommendations,
        "count": len(recommendations)
    }), 201


@bp.route("/api/recommendations/generate-all", methods=["POST"])
@role_required("account_manager", "sales_manager", "admin")
def api_generate_all_recommendations():
    """Run the recommendation engine for all active accounts."""
    result = service.run_recommendation_engine_for_all_accounts()
    
    audit("bulk_generate", "recommendations", None, 
          {"total_accounts": result["total_accounts"], 
           "total_recommendations": result["total_recommendations"]})
    
    return api_ok(result)


# ---------------------------------------------------------------------------
# Recommendation Actions
# ---------------------------------------------------------------------------

@bp.route("/api/recommendations/<uuid:rec_id>/accept", methods=["POST"])
@login_required
def api_accept_recommendation(rec_id):
    """Accept a recommendation."""
    result = service.accept_recommendation(
        str(rec_id), 
        user_id=session.get("user_id")
    )
    
    if not result:
        return api_error("Recommendation not found or already actioned", 404)
    
    audit("accept", "recommendation", str(rec_id), 
          {"product": result.get("product_name"), "account": result.get("company_name")})
    
    return api_ok(result)


@bp.route("/api/recommendations/<uuid:rec_id>/dismiss", methods=["POST"])
@login_required
def api_dismiss_recommendation(rec_id):
    """Dismiss a recommendation."""
    result = service.dismiss_recommendation(
        str(rec_id), 
        user_id=session.get("user_id")
    )
    
    if not result:
        return api_error("Recommendation not found or already actioned", 404)
    
    audit("dismiss", "recommendation", str(rec_id), 
          {"product": result.get("product_name"), "account": result.get("company_name")})
    
    return api_ok(result)


@bp.route("/api/recommendations/<uuid:rec_id>/convert", methods=["POST"])
@login_required
def api_convert_recommendation(rec_id):
    """Convert an accepted recommendation into an opportunity."""
    data = request.get_json() or {}
    
    result = service.convert_recommendation_to_opportunity(
        str(rec_id),
        user_id=session.get("user_id"),
        opportunity_data=data
    )
    
    if not result:
        return api_error("Recommendation not found or not accepted", 404)
    
    audit("convert", "recommendation", str(rec_id), 
          {"opportunity_id": result["opportunity"]["id"], 
           "opportunity_name": result["opportunity"]["name"]})
    
    return api_ok(result), 201
