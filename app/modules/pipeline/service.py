"""Shared CRM & Pipeline business logic.   OWNER: Person 3 (engine restored + extended).

Used by Pipeline routes, the Experiential Journey Tracker, Cross-Sell (convert a
recommendation) and Contracts (e-signature moves a deal to contract review / won).

Opportunity Maturity Model (proposal §Module 2) — maturity_score 0-100 maps to:
    Bronze   score  0-29   win probability 10-20 %   initial contact, no demo attended
    Silver   score 30-59   win probability 30-50 %   proposal / site tour / technical evaluation
    Gold     score 60-79   win probability 60-75 %   negotiation, decision-maker engaged, demo done
    Platinum score 80-100  win probability 80-95 %   contract review, e-signature, verbal commit

Score = stage base + qualifying-engagement points + buying-committee bonus − dormancy penalty.
Dormant opportunities are automatically downgraded after a configurable inactivity threshold
(settings: dormant_days, dormant_step).
"""
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

from app.db import execute, query_all, query_one, transaction
from app.settings import get_int
from app.utils import parse_dt, now_iso, to_float, to_int  # noqa: F401  (parse_dt re-exported)

LEAD_STATUSES = ("new", "contacted", "qualified", "disqualified", "converted")
LEAD_SOURCES = ("website", "referral", "event", "cold_outreach", "partner", "inbound")

OPP_STAGES = ("qualification", "discovery", "proposal", "negotiation",
              "contract_review", "closed_won", "closed_lost")
ACTIVE_STAGES = OPP_STAGES[:5]
MATURITY_TIERS = ("bronze", "silver", "gold", "platinum")

STAGE_BASE_SCORE = {
    "qualification": 15, "discovery": 25, "proposal": 42,
    "negotiation": 65, "contract_review": 85, "closed_won": 100, "closed_lost": 0,
}

TIER_CRITERIA = {
    "bronze":   "Initial contact, qualifying interest, no demo attended",
    "silver":   "Proposal submitted, site tour completed, technical evaluation underway",
    "gold":     "Commercial negotiation active, decision-maker engaged, demo completed",
    "platinum": "Contract review stage, e-signature initiated, verbal commitment received",
}


# ── Serialisation helpers (kept for backwards compatibility) ──────────────────

def _serialize_value(val):
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, uuid.UUID):
        return str(val)
    if isinstance(val, (datetime, date)):
        return val.isoformat()
    return val


def serialize_row(row):
    """Convert a DB row into JSON-safe Python primitives."""
    if row is None:
        return None
    return {k: _serialize_value(v) for k, v in dict(row).items()}


def serialize_rows(rows):
    return [serialize_row(r) for r in (rows or [])]


def compute_days_inactive(last_activity_at, now=None) -> int:
    dt = parse_dt(last_activity_at)
    if dt is None:
        return 0
    ref = now or datetime.now(timezone.utc)
    return max(0, int((ref - dt).total_seconds() // 86400))


# ── Maturity model ────────────────────────────────────────────────────────────

def score_to_maturity(score: int, stage: str | None = None) -> tuple[str, float]:
    """Map a 0-100 maturity score (and stage) to (tier, win_probability %)."""
    if stage == "closed_won":
        return ("platinum", 100.0)
    if stage == "closed_lost":
        return ("bronze", 0.0)
    s = max(0, min(100, int(round(score))))
    if s < 30:
        return ("bronze", round(10.0 + (s / 29.0) * 10.0, 2))          # 10-20 %
    if s < 60:
        return ("silver", round(30.0 + ((s - 30) / 29.0) * 20.0, 2))   # 30-50 %
    if s < 80:
        return ("gold", round(60.0 + ((s - 60) / 19.0) * 15.0, 2))     # 60-75 %
    return ("platinum", round(80.0 + ((s - 80) / 20.0) * 15.0, 2))     # 80-95 %


def maturity_breakdown(opp: dict, touch_activity: bool = True) -> dict:
    """Explain a maturity score: [{label, points}] + resulting tier/probability."""
    stage = opp.get("stage") or "qualification"
    parts = [{"label": f"Stage: {stage.replace('_', ' ')}", "points": STAGE_BASE_SCORE.get(stage, 15)}]

    eng = query_one(
        """SELECT COALESCE(SUM(maturity_impact), 0) AS pts, COUNT(*) AS n
           FROM engagement_events
           WHERE opportunity_id = ? AND is_qualifying = ? AND status = 'completed'""",
        (str(opp["id"]), True)) or {}
    bonus = min(45, int(float(eng.get("pts") or 0)))
    if bonus:
        parts.append({"label": f"{int(eng.get('n') or 0)} qualifying engagement(s) (tours / demos / briefings)",
                      "points": bonus})

    committee = query_one(
        """SELECT COUNT(*) AS cnt
           FROM engagement_events ee
           JOIN engagement_attendees ea ON ea.event_id = ee.id
           JOIN contacts c ON c.id = ea.contact_id
           WHERE ee.opportunity_id = ? AND ee.is_qualifying = ? AND ee.status = 'completed'
             AND c.decision_role IN ('economic_buyer', 'champion')""",
        (str(opp["id"]), True)) or {}
    if int(committee.get("cnt") or 0) > 0:
        parts.append({"label": "Decision-maker / champion engaged", "points": 5})

    days_inactive = compute_days_inactive(opp.get("last_activity_at"))
    dormant_days = max(1, get_int("dormant_days", 14))
    step = max(1, get_int("dormant_step", 10))
    penalty = 0
    if not touch_activity and days_inactive >= dormant_days:
        penalty = min(40, (days_inactive // dormant_days) * step)
        parts.append({"label": f"Dormant {days_inactive} days (threshold {dormant_days}d)", "points": -penalty})

    score = max(0, min(100, sum(p["points"] for p in parts)))
    tier, prob = score_to_maturity(score, stage)
    return {"score": score, "maturity": tier, "win_probability": prob, "parts": parts,
            "days_inactive": days_inactive, "criteria": TIER_CRITERIA[tier]}


def explain_opportunity(opp_id: str) -> dict | None:
    """Breakdown for display on the opportunity page (read-only: does not reset activity)."""
    opp = query_one("SELECT * FROM opportunities WHERE id = ?", (str(opp_id),))
    if not opp:
        return None
    if opp["stage"] in ("closed_won", "closed_lost"):
        tier, prob = score_to_maturity(100 if opp["stage"] == "closed_won" else 0, opp["stage"])
        return {"score": opp["maturity_score"], "maturity": tier, "win_probability": prob,
                "parts": [{"label": opp["stage"].replace("_", " ").title(), "points": opp["maturity_score"]}],
                "days_inactive": 0, "criteria": "Deal closed"}
    return maturity_breakdown(opp, touch_activity=False)


def recalculate_maturity(opportunity_id, reason: str = "recalculate", changed_by=None,
                         touch_activity: bool = True, record_history: bool = True):
    """Recalculate maturity tier, score and win probability for an opportunity.

    Returns the opportunity (JSON-safe dict) with previous_* fields and `changed`,
    or None if it does not exist.  weighted_amount is a generated column.
    """
    opp_id = str(opportunity_id)
    opp = query_one("SELECT * FROM opportunities WHERE id = ?", (opp_id,))
    if not opp:
        return None

    old_maturity, old_score = opp["maturity"], int(opp["maturity_score"] or 0)
    old_win = float(opp["win_probability"] or 0)
    stage = opp["stage"]

    if stage in ("closed_won", "closed_lost"):
        res = serialize_row(opp)
        res.update(previous_maturity=old_maturity, previous_score=old_score,
                   previous_win_probability=old_win, changed=False)
        return res

    bd = maturity_breakdown(opp, touch_activity=touch_activity)
    sets = ["maturity = ?", "maturity_score = ?", "win_probability = ?", "updated_at = CURRENT_TIMESTAMP"]
    params = [bd["maturity"], bd["score"], bd["win_probability"]]
    if touch_activity:
        sets.append("last_activity_at = CURRENT_TIMESTAMP")
    params.append(opp_id)
    execute(f"UPDATE opportunities SET {', '.join(sets)} WHERE id = ?", tuple(params))

    changed = (bd["maturity"] != old_maturity) or (bd["score"] != old_score)
    if record_history and changed:
        execute(
            """INSERT INTO opportunity_history
                 (opportunity_id, from_stage, to_stage, from_maturity, to_maturity, reason, changed_by)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (opp_id, stage, stage, old_maturity, bd["maturity"], reason, changed_by))

    updated = serialize_row(query_one("SELECT * FROM opportunities WHERE id = ?", (opp_id,)))
    updated.update(previous_maturity=old_maturity, previous_score=old_score,
                   previous_win_probability=old_win, changed=changed)
    return updated


# ── Opportunity lifecycle ─────────────────────────────────────────────────────

def _emit(event: str, opp_id: str):
    """Event-driven eSPF / ERP sync (never lets an integration failure break the deal flow)."""
    try:
        from app.modules.integrations import service as integ
        integ.dispatch(event, "opportunity", opp_id)
    except Exception:
        pass


def create_opportunity(account_id, name: str, amount: float = 0, stage: str = "qualification",
                       product_id=None, lead_id=None, expected_close=None, owner_id=None,
                       reason: str = "created", changed_by=None):
    """Create an opportunity with consistent maturity grading and a history entry."""
    if stage not in OPP_STAGES:
        raise ValueError(f"Invalid stage: {stage}")
    opp_id = str(uuid.uuid4())
    amt = max(0.0, to_float(amount))
    score = STAGE_BASE_SCORE.get(stage, 15)
    maturity, win_prob = score_to_maturity(score, stage)
    closed_at = now_iso() if stage in ("closed_won", "closed_lost") else None

    with transaction():
        execute(
            """INSERT INTO opportunities
                 (id, account_id, lead_id, product_id, name, stage, maturity, maturity_score,
                  win_probability, amount, expected_close, owner_id, closed_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (opp_id, str(account_id), str(lead_id) if lead_id else None,
             int(product_id) if product_id else None, name.strip(), stage, maturity, score,
             win_prob, amt, expected_close or None, str(owner_id) if owner_id else None, closed_at))
        execute(
            """INSERT INTO opportunity_history
                 (opportunity_id, from_stage, to_stage, from_maturity, to_maturity, reason, changed_by)
               VALUES (?,?,?,?,?,?,?)""",
            (opp_id, None, stage, None, maturity, reason, str(changed_by) if changed_by else owner_id))
    _emit("opportunity.created", opp_id)
    return serialize_row(query_one("SELECT * FROM opportunities WHERE id = ?", (opp_id,)))


def update_opportunity_stage(opportunity_id, new_stage: str, changed_by=None,
                             lost_reason: str | None = None, reason: str = "stage_change"):
    """Move a deal to a new stage, regrade maturity, log history, fire closed-won side-effects."""
    if new_stage not in OPP_STAGES:
        raise ValueError(f"Invalid stage: {new_stage}")
    opp_id = str(opportunity_id)
    opp = query_one("SELECT * FROM opportunities WHERE id = ?", (opp_id,))
    if not opp:
        return None
    old_stage, old_maturity = opp["stage"], opp["maturity"]

    with transaction():
        if new_stage in ("closed_won", "closed_lost"):
            score = 100 if new_stage == "closed_won" else 0
            maturity, win = score_to_maturity(score, new_stage)
            execute(
                """UPDATE opportunities
                   SET stage = ?, maturity = ?, maturity_score = ?, win_probability = ?, lost_reason = ?,
                       closed_at = CURRENT_TIMESTAMP, last_activity_at = CURRENT_TIMESTAMP,
                       updated_at = CURRENT_TIMESTAMP
                   WHERE id = ?""",
                (new_stage, maturity, score, win, lost_reason if new_stage == "closed_lost" else None, opp_id))
            if new_stage != old_stage or maturity != old_maturity:
                execute(
                    """INSERT INTO opportunity_history
                         (opportunity_id, from_stage, to_stage, from_maturity, to_maturity, reason, changed_by)
                       VALUES (?,?,?,?,?,?,?)""",
                    (opp_id, old_stage, new_stage, old_maturity, maturity, reason, changed_by))
            result = serialize_row(query_one("SELECT * FROM opportunities WHERE id = ?", (opp_id,)))
            result.update(previous_stage=old_stage, previous_maturity=old_maturity)
        else:
            execute(
                """UPDATE opportunities
                   SET stage = ?, lost_reason = NULL, closed_at = NULL,
                       last_activity_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
                   WHERE id = ?""", (new_stage, opp_id))
            result = recalculate_maturity(opp_id, reason=reason, changed_by=changed_by,
                                          touch_activity=True, record_history=False)
            if new_stage != old_stage or result["maturity"] != old_maturity:
                execute(
                    """INSERT INTO opportunity_history
                         (opportunity_id, from_stage, to_stage, from_maturity, to_maturity, reason, changed_by)
                       VALUES (?,?,?,?,?,?,?)""",
                    (opp_id, old_stage, new_stage, old_maturity, result["maturity"], reason, changed_by))
            result["previous_stage"] = old_stage

        if new_stage == "closed_won" and old_stage != "closed_won":
            _on_closed_won(opp)

    _emit("opportunity.updated", opp_id)
    return result


def _on_closed_won(opp: dict):
    """A won deal becomes a live service (feeds cross-sell learning + single customer view)."""
    if not opp.get("product_id"):
        return
    monthly = round(float(opp.get("amount") or 0) / 12.0, 2)
    existing = query_one("SELECT id FROM account_services WHERE account_id = ? AND product_id = ?",
                         (opp["account_id"], opp["product_id"]))
    if existing:
        execute("UPDATE account_services SET is_active = ?, monthly_value = ? WHERE id = ?",
                (True, monthly, existing["id"]))
    else:
        execute(
            """INSERT INTO account_services (id, account_id, product_id, monthly_value, started_on, is_active)
               VALUES (?,?,?,?,?,?)""",
            (str(uuid.uuid4()), opp["account_id"], opp["product_id"], monthly,
             now_iso()[:10], True))
    try:
        from app.modules.cims import service as cims
        cims.refresh_account(opp["account_id"])
    except Exception:
        pass


def degrade_dormant_opportunities(dormant_days: int | None = None, changed_by=None) -> dict:
    """Downgrade open opportunities inactive for >= dormant_days (default: setting `dormant_days`)."""
    threshold = max(1, int(dormant_days or get_int("dormant_days", 14)))
    open_opps = query_all(
        """SELECT id, name, stage, maturity, maturity_score, last_activity_at
           FROM opportunities WHERE stage NOT IN ('closed_won', 'closed_lost')""")
    now = datetime.now(timezone.utc)
    items, degraded = [], 0
    for opp in open_opps:
        days = compute_days_inactive(opp.get("last_activity_at"), now=now)
        if days < threshold:
            continue
        res = recalculate_maturity(opp["id"], reason=f"dormant {days}d", changed_by=changed_by,
                                   touch_activity=False, record_history=True)
        changed = bool(res and res.get("changed"))
        degraded += 1 if changed else 0
        items.append({"id": str(opp["id"]), "name": opp["name"], "days_inactive": days,
                      "previous_maturity": res.get("previous_maturity") if res else opp["maturity"],
                      "new_maturity": res.get("maturity") if res else opp["maturity"],
                      "previous_score": res.get("previous_score") if res else opp["maturity_score"],
                      "new_score": res.get("maturity_score") if res else opp["maturity_score"],
                      "changed": changed})
    return {"checked": len(open_opps), "dormant_found": len(items), "degraded": degraded,
            "threshold_days": threshold, "items": items}


# ── Leads ─────────────────────────────────────────────────────────────────────

_SOURCE_POINTS = {"referral": 30, "event": 25, "partner": 22, "inbound": 20, "website": 18, "cold_outreach": 8}


def score_lead(lead: dict) -> int:
    pts = _SOURCE_POINTS.get((lead.get("source") or "").lower(), 5)
    pts += 10 if lead.get("contact_email") else 0
    pts += 10 if lead.get("contact_phone") else 0
    pts += 10 if lead.get("vertical_id") else 0
    pts += 5 if lead.get("notes") else 0
    return min(100, pts)


def create_lead(data: dict, owner_id=None) -> dict:
    name = (data.get("company_name") or "").strip()
    if not name:
        raise ValueError("company_name is required")
    lead = {
        "company_name": name, "contact_name": data.get("contact_name"),
        "contact_email": data.get("contact_email"), "contact_phone": data.get("contact_phone"),
        "vertical_id": int(data["vertical_id"]) if data.get("vertical_id") else None,
        "source": data.get("source"), "notes": data.get("notes"),
    }
    lead_id = str(uuid.uuid4())
    execute(
        """INSERT INTO leads (id, company_name, contact_name, contact_email, contact_phone,
                              vertical_id, source, status, score, notes, owner_id)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (lead_id, lead["company_name"], lead["contact_name"], lead["contact_email"], lead["contact_phone"],
         lead["vertical_id"], lead["source"], "new", score_lead(lead), lead["notes"], owner_id))
    return query_one("SELECT * FROM leads WHERE id = ?", (lead_id,))


def convert_lead(lead_id: str, user_id=None, amount: float = 0, tier: str = "standard",
                 opportunity_name: str = None, stage: str = "qualification") -> dict:
    """Lead → Account (+ primary contact) + Opportunity.  Keeps leads and pipeline separate."""
    lead = query_one("SELECT * FROM leads WHERE id = ?", (str(lead_id),))
    if not lead:
        raise LookupError("Lead not found")
    if lead["status"] == "converted":
        raise ValueError("Lead already converted")
    acc_id = str(uuid.uuid4())
    opp_name = (opportunity_name or "").strip() or f"{lead['company_name']} — new business"
    if stage not in OPP_STAGES:
        stage = "qualification"
    with transaction():
        execute(
            """INSERT INTO accounts (id, company_name, vertical_id, tier, status, owner_id)
               VALUES (?,?,?,?,?,?)""",
            (acc_id, lead["company_name"], lead["vertical_id"], tier, "active", user_id or lead["owner_id"]))
        if lead.get("contact_name"):
            execute(
                """INSERT INTO contacts (id, account_id, full_name, email, phone, decision_role)
                   VALUES (?,?,?,?,?,?)""",
                (str(uuid.uuid4()), acc_id, lead["contact_name"], lead.get("contact_email"),
                 lead.get("contact_phone"), "champion"))
        opp = create_opportunity(acc_id, opp_name, amount=amount, stage=stage,
                                 lead_id=lead_id, owner_id=user_id or lead["owner_id"],
                                 reason="lead converted", changed_by=user_id)
        execute("UPDATE leads SET status = ?, converted_account_id = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                ("converted", acc_id, str(lead_id)))
    return {"account_id": acc_id, "opportunity": opp}


# ── Analytics ─────────────────────────────────────────────────────────────────

def pipeline_analytics() -> dict:
    stages = query_all(
        """SELECT stage, COUNT(*) AS deals, COALESCE(SUM(amount),0) AS total,
                  COALESCE(SUM(weighted_amount),0) AS weighted
           FROM opportunities WHERE stage NOT IN ('closed_won','closed_lost') GROUP BY stage""")
    won = query_one("SELECT COUNT(*) AS n, COALESCE(SUM(amount),0) AS total FROM opportunities WHERE stage='closed_won'") or {}
    lost = query_one("SELECT COUNT(*) AS n FROM opportunities WHERE stage='closed_lost'") or {}
    leads = query_one("SELECT COUNT(*) AS total, SUM(CASE WHEN status='converted' THEN 1 ELSE 0 END) AS conv FROM leads") or {}
    closed = (won.get("n") or 0) + (lost.get("n") or 0)
    return {
        "stages": stages,
        "won_deals": won.get("n") or 0, "won_value": won.get("total") or 0, "lost_deals": lost.get("n") or 0,
        "win_rate": round(100.0 * (won.get("n") or 0) / closed, 1) if closed else 0.0,
        "lead_total": leads.get("total") or 0, "lead_converted": leads.get("conv") or 0,
        "lead_conversion": round(100.0 * (leads.get("conv") or 0) / leads["total"], 1) if leads.get("total") else 0.0,
    }
