"""Tiny key/value settings store (table app_settings) for tunables and job bookkeeping."""
from app.db import query_one, execute, transaction
from app.utils import now_iso

DEFAULTS = {
    "dormant_days": "14",          # opportunities inactive this long lose maturity score
    "dormant_step": "10",          # points removed per full dormant period
    "signature_valid_days": "14",  # e-signature links expire after this many days
    "capacity_alert_pct": "80",    # usage >= this % of capacity raises a NOC/AM alert
    "auto_jobs": "1",              # run scheduled jobs opportunistically on requests
    "jobs_interval_min": "15",
}


def get_setting(key: str, default=None) -> str:
    row = query_one("SELECT value FROM app_settings WHERE key = ?", (key,))
    if row:
        return row["value"]
    return DEFAULTS.get(key, default)


def get_int(key: str, default: int = 0) -> int:
    try:
        return int(float(get_setting(key, default)))
    except (TypeError, ValueError):
        return default


def set_setting(key: str, value) -> None:
    with transaction():
        if query_one("SELECT key FROM app_settings WHERE key = ?", (key,)):
            execute("UPDATE app_settings SET value = ?, updated_at = ? WHERE key = ?",
                    (str(value), now_iso(), key))
        else:
            execute("INSERT INTO app_settings (key, value, updated_at) VALUES (?,?,?)",
                    (key, str(value), now_iso()))
