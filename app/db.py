"""Database helper — works with both Postgres (Supabase) and local SQLite.

The driver is chosen automatically from DATABASE_URL:
  postgresql://...  or  postgres://...  → psycopg2  (Supabase / local Postgres)
  sqlite:///...                         → sqlite3   (local fallback, no install needed)

Usage in any route (identical regardless of backend):
    from app.db import query_all, query_one, execute, transaction

    rows = query_all("SELECT * FROM accounts WHERE status = ?", ("active",))
    row  = query_one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    new  = execute("INSERT INTO leads (company_name) VALUES (?) RETURNING id", ("Acme",))

    with transaction():            # several writes that must succeed or fail together
        execute(...); execute(...)

IMPORTANT
  * Use ? for every placeholder, not %s (db.py translates for Postgres).
  * Write portable SQL: CURRENT_TIMESTAMP (not datetime('now')), ON CONFLICT DO NOTHING
    (not INSERT OR IGNORE), pass booleans as True/False (not 1/0), and compute
    date arithmetic in Python (see app/utils.py) instead of julianday()/INTERVAL.
  * Rows come back with identical Python types on both backends: UUID -> str,
    Decimal -> float, date/datetime -> ISO strings.
"""
import re
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import UUID

from flask import current_app, g


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _is_sqlite_url(url: str) -> bool:
    return url.startswith("sqlite")


def is_sqlite() -> bool:
    """True when the running app is using the SQLite fallback."""
    return _is_sqlite_url(current_app.config["DATABASE_URL"])


def _pg_sql(sql: str) -> str:
    """Translate ?-style placeholders to %s for psycopg2 (and escape literal %)."""
    return sql.replace("%", "%%").replace("?", "%s")


def _sqlite_path(url: str) -> str:
    """Extract the file path from  sqlite:///path/to/file.sqlite3"""
    return re.sub(r"^sqlite:///", "", url)


def _norm(v):
    """Make Postgres values look like SQLite ones so templates/JSON behave the same."""
    if isinstance(v, UUID):
        return str(v)
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, datetime):
        if v.tzinfo is not None:
            v = v.astimezone(timezone.utc).replace(tzinfo=None)
        return v.isoformat(sep=" ", timespec="seconds")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, memoryview):
        return bytes(v)
    return v


def _norm_row(row) -> dict:
    return {k: _norm(v) for k, v in dict(row).items()}


# ---------------------------------------------------------------------------
# Connection management  (one connection per Flask request, stored in g)
# ---------------------------------------------------------------------------

def get_conn():
    if "db" not in g:
        url = current_app.config["DATABASE_URL"]
        if _is_sqlite_url(url):
            conn = sqlite3.connect(_sqlite_path(url))
            conn.row_factory = sqlite3.Row   # rows behave like dicts
            conn.execute("PRAGMA foreign_keys = ON")
            g.db = conn
            g.db_sqlite = True
        else:
            import psycopg2
            import psycopg2.extras  # noqa: F401
            g.db = psycopg2.connect(url)
            g.db_sqlite = False
    return g.db


def close_conn(_exc=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()
    g.pop("db_sqlite", None)
    g.pop("_tx", None)


def init_app(app):
    app.teardown_appcontext(close_conn)


@contextmanager
def transaction():
    """Group several execute() calls into one atomic unit (nestable)."""
    conn = get_conn()
    outer = g.get("_tx", False)
    g._tx = True
    try:
        yield
        if not outer:
            conn.commit()
    except Exception:
        if not outer:
            conn.rollback()
        raise
    finally:
        g._tx = outer


# ---------------------------------------------------------------------------
# Public query helpers
# ---------------------------------------------------------------------------

def query_all(sql: str, params=None):
    """Run a SELECT and return a list of row-dicts."""
    conn = get_conn()
    params = tuple(params) if params else ()

    if g.get("db_sqlite"):
        cur = conn.execute(sql, params)
        return [_norm_row(r) for r in cur.fetchall()]

    import psycopg2.extras
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(_pg_sql(sql), params)
        rows = [_norm_row(r) for r in cur.fetchall()]
    if not g.get("_tx"):
        conn.rollback()   # release the read transaction
    return rows


def query_one(sql: str, params=None):
    """Run a SELECT and return the first row-dict, or None."""
    rows = query_all(sql, params)
    return rows[0] if rows else None


def execute(sql: str, params=None):
    """INSERT / UPDATE / DELETE.

    Add  RETURNING id  (works on both backends). Returns a dict of the inserted row
    (SQLite re-reads it by rowid; Postgres uses RETURNING), or None.
    """
    conn = get_conn()
    params = tuple(params) if params else ()
    in_tx = g.get("_tx", False)

    if g.get("db_sqlite"):
        wants_row = bool(re.search(r"\sRETURNING\s", sql, re.IGNORECASE))
        clean_sql = re.sub(r"\s+RETURNING\s+.+$", "", sql, flags=re.IGNORECASE | re.DOTALL).strip()
        try:
            cur = conn.execute(clean_sql, params)
        except Exception:
            if not in_tx:
                conn.rollback()
            raise
        if not in_tx:
            conn.commit()
        if wants_row and cur.lastrowid:
            m = re.search(r"INTO\s+(\w+)", clean_sql, re.IGNORECASE)
            if m:
                row = conn.execute(
                    f"SELECT * FROM {m.group(1)} WHERE rowid = ?", (cur.lastrowid,)
                ).fetchone()
                return _norm_row(row) if row else None
        return None

    import psycopg2.extras
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(_pg_sql(sql), params)
            result = _norm_row(cur.fetchone()) if cur.description else None
        if not in_tx:
            conn.commit()
        return result
    except Exception:
        if not in_tx:
            conn.rollback()
        raise


# ---------------------------------------------------------------------------
# Small portable-SQL helpers
# ---------------------------------------------------------------------------

def like(q: str) -> str:
    """Lower-cased %q% pattern — pair with  LOWER(col) LIKE ?  for case-insensitive search."""
    return f"%{(q or '').strip().lower()}%"
