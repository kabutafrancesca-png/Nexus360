"""Shared helpers: audit(), API responses, portable date/time utilities."""
import json
from datetime import date, datetime, timedelta, timezone

from flask import request, session, jsonify
from app.db import execute


# ── Time helpers (portable: no SQLite/Postgres date functions needed) ─────────

def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def now_iso() -> str:
    """UTC 'YYYY-MM-DD HH:MM:SS' — same shape as CURRENT_TIMESTAMP in SQLite."""
    return utcnow().strftime("%Y-%m-%d %H:%M:%S")


def in_hours(hours: float) -> str:
    return (utcnow() + timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")


def days_ago_iso(days: int) -> str:
    return (utcnow() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")


def today() -> date:
    return utcnow().date()


def today_iso() -> str:
    return today().isoformat()


def days_from_today(days: int) -> str:
    return (today() + timedelta(days=days)).isoformat()


def parse_dt(value):
    """Parse an ISO-ish string / date / datetime into an aware UTC datetime (or None)."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    text = str(value).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(text, fmt)
                break
            except ValueError:
                dt = None
        if dt is None:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def days_until(value):
    """Whole days from today until `value` (negative if in the past); None if unparseable."""
    dt = parse_dt(value)
    if dt is None:
        return None
    return (dt.date() - today()).days


def parse_json(value, default=None):
    """JSON text (SQLite) or already-parsed list/dict (Postgres JSONB) -> Python object."""
    if value is None or value == "":
        return default
    if isinstance(value, (list, dict)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


# ── Audit trail ────────────────────────────────────────────────────────────────

def audit(action, entity, entity_id=None, changes=None):
    """Write an append-only audit row (DB triggers forbid UPDATE/DELETE).

    audit("update", "account", account_id, {"status": ["active", "at_risk"]})
    Records user, timestamp (DB default), IP, and the change delta.
    """
    try:
        user_id = session.get("user_id")
        ip = request.remote_addr
    except RuntimeError:          # outside a request (jobs / CLI)
        user_id, ip = None, "system"
    execute(
        """INSERT INTO audit_logs (user_id, action, entity_type, entity_id, changes, ip_address)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (user_id, action, entity, str(entity_id) if entity_id else None,
         json.dumps(changes or {}, default=str), ip),
    )


def diff(before: dict, after: dict, fields=None) -> dict:
    """Return {field: [old, new]} for fields whose value changed."""
    out = {}
    for k in (fields or after.keys()):
        old, new = (before or {}).get(k), (after or {}).get(k)
        if str(old if old is not None else "") != str(new if new is not None else ""):
            out[k] = [old, new]
    return out


# ── JSON API helpers ──────────────────────────────────────────────────────────

def api_ok(data=None, **extra):
    return jsonify({"ok": True, "data": data, **extra})


def api_error(message, status=400):
    return jsonify({"ok": False, "error": message}), status


def to_int(value, default=0, lo=None, hi=None):
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        n = default
    if lo is not None:
        n = max(lo, n)
    if hi is not None:
        n = min(hi, n)
    return n


def to_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default
