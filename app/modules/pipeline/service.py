"""Pipeline service layer.
Shared by Journey (trigger on engagement) and Cross-Sell (convert recommendation).

Usage:
    from app.modules.pipeline.service import recalculate_maturity
    recalculate_maturity(opp_id, reason="dc_tour logged", changed_by=user_id)
"""
from app.db import query_one, execute


# Maturity tier boundaries (maturity_score 0-100)
_TIERS = [
    (80, "platinum", 90.0),
    (60, "gold",     70.0),
    (30, "silver",   40.0),
    (0,  "bronze",   15.0),
]


def recalculate_maturity(opp_id: str, delta: int = 0,
                         reason: str = "", changed_by: str = None) -> dict:
    """Recalculate and persist maturity tier + win probability for an opportunity.

    Args:
        opp_id:     UUID string of the opportunity.
        delta:      Points to ADD to maturity_score (pass 0 to just re-tier).
        reason:     Human-readable reason for the change (stored in history).
        changed_by: user_id of whoever triggered the change.

    Returns:
        Updated opportunity row dict.
    """
    opp = query_one("SELECT * FROM opportunities WHERE id = ?", (opp_id,))
    if not opp:
        raise ValueError(f"Opportunity {opp_id} not found")

    old_score    = opp["maturity_score"]
    old_maturity = opp["maturity"]
    new_score    = min(100, max(0, old_score + delta))

    # Determine tier from score
    new_maturity, new_prob = _tier_from_score(new_score)

    # Persist
    execute("""UPDATE opportunities
               SET maturity_score=?, maturity=?, win_probability=?,
                   weighted_amount=ROUND(amount * ? / 100, 2),
                   last_activity_at=datetime('now'), updated_at=datetime('now')
               WHERE id=?""",
            (new_score, new_maturity, new_prob, new_prob, opp_id))

    # Write history row if something changed
    if new_maturity != old_maturity or new_score != old_score:
        execute("""INSERT INTO opportunity_history
                     (opportunity_id, from_maturity, to_maturity, reason, changed_by)
                   VALUES (?,?,?,?,?)""",
                (opp_id, old_maturity, new_maturity, reason, changed_by))

    return query_one("SELECT * FROM opportunities WHERE id = ?", (opp_id,))


def _tier_from_score(score: int):
    for threshold, tier, prob in _TIERS:
        if score >= threshold:
            return tier, prob
    return "bronze", 15.0


def degrade_dormant_opportunities(days_dormant: int = 30):
    """Lower maturity score for opportunities with no activity.
    Call this from a scheduled job or manually.
    """
    stale = execute("""SELECT id, maturity_score FROM opportunities
                       WHERE stage NOT IN ('closed_won','closed_lost')
                         AND last_activity_at < datetime('now', ?)""",
                    (f"-{days_dormant} days",))
    # execute returns one row; for bulk we use query_all
    from app.db import query_all
    stale_opps = query_all("""SELECT id FROM opportunities
                               WHERE stage NOT IN ('closed_won','closed_lost')
                                 AND last_activity_at < datetime('now', ?)""",
                           (f"-{days_dormant} days",))
    for o in stale_opps:
        recalculate_maturity(o["id"], delta=-10, reason=f"dormant >{days_dormant}d")
