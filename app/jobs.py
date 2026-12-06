"""Scheduled / background jobs (the proposal's "background job queuing").

Runs every automatic behaviour in one idempotent pass:
  overdue tasks · dormant-deal downgrade · e-signature expiry · renewal alerts (180/90/60/30)
  · cross-sell engine · account health + status flags · strategic scores · sector snapshot · data retention

Triggers:  `flask --app run jobs-run` (cron) · Settings & Jobs → "Run now" · opportunistic every N minutes
while the app is in use (setting `jobs_interval_min`, disable with AUTO_JOBS=0).
"""
import json
import logging

from app.db import execute, query_all, query_one
from app.settings import get_int, get_setting, set_setting
from app.utils import audit, days_ago_iso, now_iso, parse_dt, utcnow

log = logging.getLogger("nexus360.jobs")

RETENTION_TARGETS = {          # entity -> (table, timestamp column, extra WHERE)
    "communications": ("communications", "created_at", ""),
    "notifications": ("notifications", "created_at", "AND is_read = 1"),
    "sync_logs": ("sync_logs", "created_at", ""),
    "tasks": ("tasks", "completed_at", "AND status = 'done'"),
}


def apply_retention() -> dict:
    out = {}
    for p in query_all("SELECT * FROM retention_policies WHERE is_enabled = ?", (True,)):
        target = RETENTION_TARGETS.get(p["entity_type"])
        if not target:
            continue
        table, col, extra = target
        cutoff = days_ago_iso(int(p["retain_days"]))
        extra = extra.replace("is_read = 1", "is_read = ?")
        extra_params = [True] if "is_read" in extra else []
        n = query_one(f"SELECT COUNT(*) AS n FROM {table} WHERE {col} IS NOT NULL AND {col} < ? {extra}", [cutoff] + extra_params)["n"]
        if n:
            execute(f"DELETE FROM {table} WHERE {col} IS NOT NULL AND {col} < ? {extra}", [cutoff] + extra_params)
        execute("UPDATE retention_policies SET last_run_at = ?, last_purged = ? WHERE id = ?", (now_iso(), n, p["id"]))
        out[p["entity_type"]] = n
        if n:
            audit("delete", "retention", None, {"entity": p["entity_type"], "purged": n, "older_than_days": p["retain_days"]})
    return out


def _steps():
    from app.modules.contracts import service as contracts
    from app.modules.cims import service as cims
    from app.modules.crosssell import engine
    from app.modules.journey import service as journey
    from app.modules.pipeline import service as pipeline
    from app.modules.vsi import service as vsi
    from app.modules.dashboard import service as dash
    def dormancy():
        r = pipeline.degrade_dormant_opportunities()
        return {k: r[k] for k in ("checked", "dormant_found", "degraded")}
    return [("overdue_tasks", journey.sync_overdue_tasks), ("dormancy", dormancy),
            ("signature_expiry", contracts.expire_signatures), ("renewal_scan", contracts.run_renewal_scan),
            ("crosssell", engine.run_all), ("account_health", cims.refresh_all),
            ("strategic_scores", vsi.compute_strategic_scores), ("sector_snapshot", vsi.take_snapshot), ("forecast_snapshot", dash.snapshot_forecast),
            ("retention", apply_retention)]


def run_all(trigger: str = "manual") -> dict:
    results = {}
    for name, fn in _steps():
        try:
            results[name] = fn()
        except Exception as e:                      # one failing job must not block the rest
            log.exception("job %s failed", name)
            results[name] = {"error": str(e)}
    set_setting("jobs_last_run", now_iso())
    set_setting("jobs_last_result", json.dumps({"trigger": trigger, "at": now_iso(), "results": results}, default=str))
    audit("run", "jobs", None, {"trigger": trigger, "errors": [k for k, v in results.items() if isinstance(v, dict) and "error" in v]})
    return results


def run_if_due() -> bool:
    if get_setting("auto_jobs", "1") != "1":
        return False
    last = parse_dt(get_setting("jobs_last_run", ""))
    if last and (utcnow() - last).total_seconds() < get_int("jobs_interval_min", 15) * 60:
        return False
    run_all(trigger="auto")
    return True
