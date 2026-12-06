"""Create (or reset) the local SQLite database and seed it.

    python db/init_local.py
"""
import os
import sqlite3
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(_HERE, "nexus360_local.sqlite3")
SCHEMA = os.path.join(_HERE, "schema_sqlite.sql")


def main():
    if os.path.exists(DB_PATH):
        ans = input(f"{DB_PATH} exists. Delete and recreate? [y/N] ").strip().lower() if sys.stdin.isatty() else "y"
        if ans != "y":
            print("Aborted.")
            return
        os.remove(DB_PATH)
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(open(SCHEMA, encoding="utf-8").read())
    conn.commit()
    conn.close()
    print(f"Schema created at {DB_PATH}")
    # Pin the target explicitly: a DATABASE_URL in .env must never cause the demo seed to hit Supabase.
    os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH}"
    from db import seed  # noqa
    seed.main()


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(_HERE))
    main()
