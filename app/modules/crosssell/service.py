"""Cross-Sell & Upsell Engine business logic.

Rule-based recommendation engine with usage analytics and transparent signal tracking.
"""
from decimal import Decimal
import uuid
import json
from datetime import date, datetime, timezone

from flask import current_app

from app.db import execute, query_all, query_one


def _is_sqlite() -> bool:
    url = current_app.config.get("DATABASE_URL") or ""
    return url.startswith("sqlite")


def _serialize_value(val):
    """Convert database values to JSON-safe primitives."""
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, uuid.UUID):
        return str(val)
    if isinstance(val, (datetime, date)):
        return val.isoformat()
    return val


def serialize_row(row):
    """Convert Postgres/SQLite row values into JSON-safe Python primitives."""
    if row is None:
        return None
    return {k: _serialize_value(v) for k, v in dict(row).items()}


def serialize_rows(rows):
    return [serialize_row(r) for r in (rows or [])]


# Rule Engine Definitions
RECOMMENDATION_RULES = [
    {
        "id": "rack_scale_up",
        "name": "Rack Scale-Up",
        "product_category": "colocation",
        "condition": lambda metrics: any(
            m.get("metric_name") == "rack_utilization" and 
            float(m.get("value", 0)) > 80
            for m in metrics
        ),
        "probability": 75.0,
        "revenue_multiplier": 1.5,
        "signal": "Rack utilization >80%",
        "recommendation": "Scale-up colocation capacity"
    },
    {
        "id": "no_dr_draaas",
        "name": "No DR → DRaaS",
        "product_category": "drass",
        "condition": lambda metrics: not any(
            m.get("product_id") and 
            query_one("SELECT category FROM products WHERE id = ?", (m["product_id"],)).get("category") == "drass"
            for m in metrics
        ),
        "probability": 60.0,
        "revenue_multiplier": 1.0,
        "signal": "No disaster recovery service",
        "recommendation": "Add DRaaS for business continuity"
    },
    {
        "id": "bandwidth_upgrade",
        "name": "Bandwidth Upgrade",
        "product_category": "bandwidth",
        "condition": lambda metrics: any(
            m.get("metric_name") == "bandwidth_utilization" and 
            float(m.get("value", 0)) > 75
            for m in metrics
        ),
        "probability": 70.0,
        "revenue_multiplier": 1.3,
        "signal": "Bandwidth utilization >75%",
        "recommendation": "Upgrade bandwidth capacity"
    },
    {
        "id": "storage_expansion",
        "name": "Storage Expansion",
        "product_category": "storage",
        "condition": lambda metrics: any(
            m.get("metric_name") == "storage_utilization" and 
            float(m.get("value", 0)) > 85
            for m in metrics
        ),
        "probability": 80.0,
        "revenue_multiplier": 1.4,
        "signal": "Storage utilization >85%",
        "recommendation": "Expand storage capacity"
    },
    {
        "id": "cloud_migration",
        "name": "Cloud Migration",
        "product_category": "cloud",
        "condition": lambda metrics: (
            # Has colocation but no cloud services
            any(m.get("product_id") and 
                query_one("SELECT category FROM products WHERE id = ?", (m["product_id"],)).get("category") == "colocation"
                for m in metrics) and
            not any(m.get("product_id") and 
                   query_one("SELECT category FROM products WHERE id = ?", (m["product_id"],)).get("category") == "cloud"
                   for m in metrics)
        ),
        "probability": 50.0,
        "revenue_multiplier": 2.0,
        "signal": "Colocation customer without cloud services",
        "recommendation": "Hybrid cloud adoption"
    },
    {
        "id": "managed_services",
        "name": "Add Managed Services",
        "product_category": "managed_services",
        "condition": lambda metrics: (
            # Has infrastructure but no managed services
            len([m for m in metrics if m.get("product_id")]) > 0 and
            not any(m.get("product_id") and 
                   query_one("SELECT category FROM products WHERE id = ?", (m["product_id"],)).get("category") == "managed_services"
                   for m in metrics)
        ),
        "probability": 55.0,
        "revenue_multiplier": 1.2,
        "signal": "Infrastructure without managed services",
        "recommendation": "Add managed services for optimization"
    },
    {
        "id": "security_upgrade",
        "name": "Security Enhancement",
        "product_category": "security",
        "condition": lambda metrics: not any(
            m.get("product_id") and 
            query_one("SELECT category FROM products WHERE id = ?", (m["product_id"],)).get("category") == "security"
            for m in metrics
        ),
        "probability": 65.0,
        "revenue_multiplier": 1.1,
        "signal": "No security services",
        "recommendation": "Add security services (DDoS, firewall)"
    }
]


def get_account_usage_metrics(account_id):
    """Get all usage metrics for an account with product details."""
    rows = query_all(
        """SELECT 
            um.*,
            p.name AS product_name,
            p.category AS product_category,
            p.list_price AS product_list_price,
            (um.value / NULLIF(um.capacity, 0)) * 100 AS utilization_pct
        FROM usage_metrics um
        JOIN products p ON p.id = um.product_id
        WHERE um.account_id = ?
        ORDER BY um.recorded_at DESC""",
        (str(account_id),)
    )
    return serialize_rows(rows)


def get_account_services(account_id):
    """Get active services for an account."""
    rows = query_all(
        """SELECT 
            acs.*,
            p.name AS product_name,
            p.category AS product_category,
            p.list_price AS product_list_price
        FROM account_services acs
        JOIN products p ON p.id = acs.product_id
        WHERE acs.account_id = ? AND acs.is_active = 1
        ORDER BY acs.monthly_value DESC""",
        (str(account_id),)
    )
    return serialize_rows(rows)


def evaluate_rule(rule, account_id):
    """Evaluate a single recommendation rule for an account."""
    # Get usage metrics and services
    metrics_data = query_all(
        """SELECT um.*, p.category AS product_category
           FROM usage_metrics um
           LEFT JOIN products p ON p.id = um.product_id
           WHERE um.account_id = ?""",
        (str(account_id),)
    )
    
    metrics = [dict(m) for m in metrics_data]
    
    try:
        # Evaluate the rule condition
        if rule["condition"](metrics):
            # Find matching product
            product = query_one(
                "SELECT * FROM products WHERE category = ? ORDER BY list_price DESC LIMIT 1",
                (rule["product_category"],)
            )
            
            if product:
                # Calculate revenue impact
                base_revenue = float(product.get("list_price") or 1000)
                revenue_impact = round(base_revenue * rule["revenue_multiplier"] * 12, 2)  # Annual
                
                return {
                    "rule_id": rule["id"],
                    "product_id": product["id"],
                    "product_name": product["name"],
                    "probability": rule["probability"],
                    "revenue_impact": revenue_impact,
                    "signal": rule["signal"],
                    "recommendation": rule["recommendation"],
                    "matched": True
                }
    except Exception as e:
        # Rule evaluation failed, skip it
        pass
    
    return None


def generate_recommendations(account_id, user_id=None):
    """Generate recommendations for an account using the rule engine.
    
    Returns a list of recommendations with transparent signals and scoring.
    """
    account = query_one("SELECT * FROM accounts WHERE id = ?", (str(account_id),))
    if not account:
        return None
    
    # Deactivate old suggested recommendations
    execute(
        """UPDATE recommendations 
           SET status = 'dismissed', actioned_at = CURRENT_TIMESTAMP
           WHERE account_id = ? AND status = 'suggested'""",
        (str(account_id),)
    )
    
    recommendations = []
    
    for rule in RECOMMENDATION_RULES:
        result = evaluate_rule(rule, account_id)
        if result:
            # Check if this product is already recommended or in use
            existing_service = query_one(
                """SELECT id FROM account_services 
                   WHERE account_id = ? AND product_id = ? AND is_active = 1""",
                (str(account_id), result["product_id"])
            )
            
            existing_rec = query_one(
                """SELECT id FROM recommendations 
                   WHERE account_id = ? AND product_id = ? AND status IN ('suggested', 'accepted')""",
                (str(account_id), result["product_id"])
            )
            
            if not existing_service and not existing_rec:
                # Create new recommendation
                rec_id = str(uuid.uuid4())
                priority_score = round(
                    result["probability"] * result["revenue_impact"] / 100.0, 
                    2
                )
                
                signals = json.dumps([{
                    "signal": result["signal"],
                    "rule": result["rule_id"],
                    "recommendation": result["recommendation"]
                }])
                
                execute(
                    """INSERT INTO recommendations
                         (id, account_id, product_id, probability, revenue_impact, 
                          priority_score, signals, status, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, 'suggested', CURRENT_TIMESTAMP)""",
                    (rec_id, str(account_id), result["product_id"], 
                     result["probability"], result["revenue_impact"],
                     priority_score, signals)
                )
                
                recommendations.append({
                    "id": rec_id,
                    "account_id": str(account_id),
                    "product_id": result["product_id"],
                    "product_name": result["product_name"],
                    "probability": result["probability"],
                    "revenue_impact": result["revenue_impact"],
                    "priority_score": priority_score,
                    "signals": json.loads(signals),
                    "status": "suggested"
                })
    
    return recommendations


def get_recommendations_for_account(account_id, status=None):
    """Get recommendations for a specific account."""
    clauses = ["r.account_id = ?"]
    params = [str(account_id)]
    
    if status:
        clauses.append("r.status = ?")
        params.append(status)
    
    where = " AND ".join(clauses)
    
    rows = query_all(
        f"""SELECT 
            r.*,
            p.name AS product_name,
            p.category AS product_category,
            a.company_name,
            u.full_name AS actioned_by_name
        FROM recommendations r
        JOIN products p ON p.id = r.product_id
        JOIN accounts a ON a.id = r.account_id
        LEFT JOIN users u ON u.id = r.actioned_by
        WHERE {where}
        ORDER BY r.priority_score DESC, r.created_at DESC""",
        tuple(params)
    )
    
    result = serialize_rows(rows)
    
    # Parse signals JSON
    for rec in result:
        if rec.get("signals"):
            try:
                rec["signals"] = json.loads(rec["signals"])
            except:
                rec["signals"] = []
    
    return result


def get_all_recommendations(status=None, limit=50):
    """Get all recommendations across accounts, ranked by priority."""
    clauses = []
    params = []
    
    if status:
        clauses.append("r.status = ?")
        params.append(status)
    
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    
    rows = query_all(
        f"""SELECT 
            r.*,
            p.name AS product_name,
            p.category AS product_category,
            a.company_name,
            a.tier AS account_tier,
            u.full_name AS actioned_by_name
        FROM recommendations r
        JOIN products p ON p.id = r.product_id
        JOIN accounts a ON a.id = r.account_id
        LEFT JOIN users u ON u.id = r.actioned_by
        {where}
        ORDER BY r.priority_score DESC, r.created_at DESC
        LIMIT ?""",
        tuple(params + [limit])
    )
    
    result = serialize_rows(rows)
    
    # Parse signals JSON
    for rec in result:
        if rec.get("signals"):
            try:
                rec["signals"] = json.loads(rec["signals"])
            except:
                rec["signals"] = []
    
    return result


def accept_recommendation(recommendation_id, user_id):
    """Accept a recommendation."""
    rec = query_one(
        "SELECT * FROM recommendations WHERE id = ?", 
        (str(recommendation_id),)
    )
    
    if not rec or rec["status"] != "suggested":
        return None
    
    execute(
        """UPDATE recommendations
           SET status = 'accepted', actioned_by = ?, actioned_at = CURRENT_TIMESTAMP
           WHERE id = ?""",
        (str(user_id), str(recommendation_id))
    )
    
    return serialize_row(query_one(
        """SELECT r.*, p.name AS product_name, a.company_name
           FROM recommendations r
           JOIN products p ON p.id = r.product_id
           JOIN accounts a ON a.id = r.account_id
           WHERE r.id = ?""",
        (str(recommendation_id),)
    ))


def dismiss_recommendation(recommendation_id, user_id):
    """Dismiss a recommendation."""
    rec = query_one(
        "SELECT * FROM recommendations WHERE id = ?", 
        (str(recommendation_id),)
    )
    
    if not rec or rec["status"] != "suggested":
        return None
    
    execute(
        """UPDATE recommendations
           SET status = 'dismissed', actioned_by = ?, actioned_at = CURRENT_TIMESTAMP
           WHERE id = ?""",
        (str(user_id), str(recommendation_id))
    )
    
    return serialize_row(query_one(
        """SELECT r.*, p.name AS product_name, a.company_name
           FROM recommendations r
           JOIN products p ON p.id = r.product_id
           JOIN accounts a ON a.id = r.account_id
           WHERE r.id = ?""",
        (str(recommendation_id),)
    ))


def convert_recommendation_to_opportunity(recommendation_id, user_id, opportunity_data):
    """Convert an accepted recommendation into an opportunity.
    
    Args:
        recommendation_id: ID of the recommendation
        user_id: User performing the conversion
        opportunity_data: Dict with opportunity details (name, stage, expected_close, etc.)
    """
    from app.modules.pipeline import service as pipeline_service
    
    rec = query_one(
        """SELECT r.*, p.name AS product_name, a.company_name
           FROM recommendations r
           JOIN products p ON p.id = r.product_id
           JOIN accounts a ON a.id = r.account_id
           WHERE r.id = ?""",
        (str(recommendation_id),)
    )
    
    if not rec or rec["status"] != "accepted":
        return None
    
    # Create opportunity
    opp_name = opportunity_data.get("name") or f"{rec['company_name']} - {rec['product_name']}"
    stage = opportunity_data.get("stage", "qualification")
    amount = opportunity_data.get("amount") or rec.get("revenue_impact", 0)
    
    opp = pipeline_service.create_opportunity(
        account_id=rec["account_id"],
        name=opp_name,
        amount=amount,
        stage=stage,
        product_id=rec["product_id"],
        expected_close=opportunity_data.get("expected_close"),
        owner_id=user_id,
        reason=f"converted from recommendation {recommendation_id}",
        changed_by=user_id
    )
    
    # Mark recommendation as converted
    execute(
        """UPDATE recommendations
           SET status = 'converted', actioned_by = ?, actioned_at = CURRENT_TIMESTAMP
           WHERE id = ?""",
        (str(user_id), str(recommendation_id))
    )
    
    return {
        "recommendation": serialize_row(rec),
        "opportunity": opp
    }


def run_recommendation_engine_for_all_accounts():
    """Run the recommendation engine for all active accounts."""
    accounts = query_all(
        """SELECT id, company_name 
           FROM accounts 
           WHERE status != 'churned'
           ORDER BY strategic_score DESC"""
    )
    
    results = []
    total_recommendations = 0
    
    for acc in accounts:
        recs = generate_recommendations(acc["id"])
        if recs:
            total_recommendations += len(recs)
            results.append({
                "account_id": str(acc["id"]),
                "company_name": acc["company_name"],
                "recommendation_count": len(recs)
            })
    
    return {
        "total_accounts": len(accounts),
        "accounts_with_recommendations": len(results),
        "total_recommendations": total_recommendations,
        "results": results
    }
