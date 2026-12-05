"""VSI & ABM Engine business logic.

Provides analytics, strategic scoring, and account intelligence
used by VSI (WP4) and Cross-Sell (WP5) modules.
"""
from decimal import Decimal
import uuid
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


def get_vertical_revenue_ranking():
    """Get revenue ranking by vertical with account counts."""
    rows = query_all(
        """SELECT 
            v.id AS vertical_id,
            v.name AS vertical_name,
            COUNT(DISTINCT a.id) AS account_count,
            COALESCE(SUM(a.contracted_revenue), 0) AS total_revenue,
            COALESCE(SUM(CASE WHEN a.tier = 'strategic' THEN a.contracted_revenue ELSE 0 END), 0) AS strategic_revenue,
            COALESCE(SUM(CASE WHEN a.tier = 'key' THEN a.contracted_revenue ELSE 0 END), 0) AS key_revenue,
            COALESCE(AVG(a.health_score), 0) AS avg_health_score
        FROM verticals v
        LEFT JOIN accounts a ON a.vertical_id = v.id AND a.status != 'churned'
        GROUP BY v.id, v.name
        ORDER BY total_revenue DESC"""
    )
    return serialize_rows(rows)


def get_sector_heatmap():
    """Get sector snapshot data for heatmap visualization."""
    rows = query_all(
        """SELECT 
            ss.*,
            v.name AS vertical_name
        FROM sector_snapshots ss
        JOIN verticals v ON v.id = ss.vertical_id
        ORDER BY ss.snapshot_date DESC, ss.revenue DESC
        LIMIT 100"""
    )
    return serialize_rows(rows)


def get_top_accounts(limit=20):
    """Get top accounts ranked by strategic value score."""
    rows = query_all(
        """SELECT 
            a.*,
            v.name AS vertical_name,
            u.full_name AS owner_name,
            COUNT(DISTINCT c.id) AS contact_count,
            COUNT(DISTINCT o.id) AS opportunity_count,
            COALESCE(SUM(CASE WHEN o.stage NOT IN ('closed_won', 'closed_lost') 
                              THEN o.amount ELSE 0 END), 0) AS pipeline_value
        FROM accounts a
        LEFT JOIN verticals v ON v.id = a.vertical_id
        LEFT JOIN users u ON u.id = a.owner_id
        LEFT JOIN contacts c ON c.account_id = a.id
        LEFT JOIN opportunities o ON o.account_id = a.id
        WHERE a.status != 'churned'
        GROUP BY a.id, v.name, u.full_name
        ORDER BY a.strategic_score DESC, a.contracted_revenue DESC
        LIMIT ?""",
        (limit,)
    )
    return serialize_rows(rows)


def get_buying_committee(account_id):
    """Get buying committee contacts with relationships for an account."""
    contacts = query_all(
        """SELECT 
            c.*,
            reports_to.full_name AS reports_to_name,
            reports_to.job_title AS reports_to_title,
            COUNT(DISTINCT ea.event_id) AS engagement_count
        FROM contacts c
        LEFT JOIN contacts reports_to ON reports_to.id = c.reports_to_id
        LEFT JOIN engagement_attendees ea ON ea.contact_id = c.id
        WHERE c.account_id = ?
        GROUP BY c.id, reports_to.full_name, reports_to.job_title
        ORDER BY 
            CASE c.decision_role
                WHEN 'economic_buyer' THEN 1
                WHEN 'champion' THEN 2
                WHEN 'technical_evaluator' THEN 3
                WHEN 'influencer' THEN 4
                WHEN 'blocker' THEN 5
                WHEN 'user' THEN 6
            END,
            c.seniority DESC,
            c.full_name""",
        (str(account_id),)
    )
    return serialize_rows(contacts)


def get_account_hierarchy(account_id):
    """Get account hierarchy (parent and subsidiaries)."""
    # Get the account with its parent
    account = query_one(
        """SELECT a.*, 
                  parent.company_name AS parent_name,
                  v.name AS vertical_name
           FROM accounts a
           LEFT JOIN accounts parent ON parent.id = a.parent_account_id
           LEFT JOIN verticals v ON v.id = a.vertical_id
           WHERE a.id = ?""",
        (str(account_id),)
    )
    
    if not account:
        return None
    
    # Get subsidiaries
    subsidiaries = query_all(
        """SELECT a.*, v.name AS vertical_name
           FROM accounts a
           LEFT JOIN verticals v ON v.id = a.vertical_id
           WHERE a.parent_account_id = ?
           ORDER BY a.company_name""",
        (str(account_id),)
    )
    
    result = serialize_row(account)
    result["subsidiaries"] = serialize_rows(subsidiaries)
    return result


def get_white_space_analysis(account_id):
    """Get white space opportunities for an account."""
    # Get products not currently used by account
    unused_products = query_all(
        """SELECT p.*
           FROM products p
           WHERE p.id NOT IN (
               SELECT DISTINCT product_id 
               FROM account_services 
               WHERE account_id = ? AND is_active = 1
           )
           ORDER BY p.category, p.name""",
        (str(account_id),)
    )
    
    # Get documented white space opportunities
    white_space = query_all(
        """SELECT ws.*, p.name AS product_name, p.category AS product_category
           FROM white_space ws
           LEFT JOIN products p ON p.list_price IS NOT NULL
           WHERE ws.account_id = ?
           ORDER BY ws.est_value DESC""",
        (str(account_id),)
    )
    
    return {
        "unused_products": serialize_rows(unused_products),
        "documented_opportunities": serialize_rows(white_space)
    }


def calculate_strategic_score(account_id):
    """Calculate strategic value score for an account (0-100).
    
    Factors:
    - Revenue (40 points max): based on contracted_revenue
    - Pipeline potential (20 points): open opportunities
    - Health (15 points): current health_score
    - Tier (10 points): strategic=10, key=7, standard=3
    - Engagement (15 points): number of qualifying events
    """
    account = query_one(
        """SELECT a.*,
                  COUNT(DISTINCT o.id) FILTER (WHERE o.stage NOT IN ('closed_won', 'closed_lost')) AS open_opps,
                  COALESCE(SUM(CASE WHEN o.stage NOT IN ('closed_won', 'closed_lost') 
                                    THEN o.amount ELSE 0 END), 0) AS pipeline_value,
                  COUNT(DISTINCT e.id) FILTER (WHERE e.is_qualifying = 1) AS qualifying_events
           FROM accounts a
           LEFT JOIN opportunities o ON o.account_id = a.id
           LEFT JOIN engagement_events e ON e.account_id = a.id
           WHERE a.id = ?
           GROUP BY a.id""" if not _is_sqlite() else
        """SELECT a.*,
                  COUNT(DISTINCT CASE WHEN o.stage NOT IN ('closed_won', 'closed_lost') 
                                      THEN o.id END) AS open_opps,
                  COALESCE(SUM(CASE WHEN o.stage NOT IN ('closed_won', 'closed_lost') 
                                    THEN o.amount ELSE 0 END), 0) AS pipeline_value,
                  COUNT(DISTINCT CASE WHEN e.is_qualifying = 1 THEN e.id END) AS qualifying_events
           FROM accounts a
           LEFT JOIN opportunities o ON o.account_id = a.id
           LEFT JOIN engagement_events e ON e.account_id = a.id
           WHERE a.id = ?
           GROUP BY a.id""",
        (str(account_id),)
    )
    
    if not account:
        return None
    
    score = 0.0
    
    # Revenue component (40 points max)
    revenue = float(account.get("contracted_revenue") or 0)
    if revenue >= 1_000_000:
        score += 40
    elif revenue >= 500_000:
        score += 30
    elif revenue >= 100_000:
        score += 20
    elif revenue > 0:
        score += 10
    
    # Pipeline potential (20 points max)
    pipeline = float(account.get("pipeline_value") or 0)
    if pipeline >= 500_000:
        score += 20
    elif pipeline >= 200_000:
        score += 15
    elif pipeline >= 50_000:
        score += 10
    elif pipeline > 0:
        score += 5
    
    # Health score (15 points max)
    health = float(account.get("health_score") or 70)
    score += (health / 100.0) * 15
    
    # Tier bonus (10 points max)
    tier = account.get("tier", "standard")
    if tier == "strategic":
        score += 10
    elif tier == "key":
        score += 7
    else:
        score += 3
    
    # Engagement (15 points max)
    events = int(account.get("qualifying_events") or 0)
    if events >= 10:
        score += 15
    elif events >= 5:
        score += 10
    elif events >= 2:
        score += 5
    elif events > 0:
        score += 3
    
    final_score = round(min(100, max(0, score)), 2)
    
    # Update the account's strategic_score
    execute(
        "UPDATE accounts SET strategic_score = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (final_score, str(account_id))
    )
    
    return {
        "account_id": str(account_id),
        "strategic_score": final_score,
        "components": {
            "revenue": revenue,
            "pipeline": pipeline,
            "health": health,
            "tier": tier,
            "qualifying_events": events
        }
    }


def recalculate_all_strategic_scores():
    """Recalculate strategic scores for all active accounts."""
    accounts = query_all(
        "SELECT id FROM accounts WHERE status != 'churned'"
    )
    
    results = []
    for acc in accounts:
        result = calculate_strategic_score(acc["id"])
        if result:
            results.append(result)
    
    return {
        "total_accounts": len(accounts),
        "updated": len(results),
        "results": results
    }
