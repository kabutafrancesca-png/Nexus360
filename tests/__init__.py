"""Test bootstrap: build ONE seeded SQLite template database, then give each test its own copy.

Run:  python -m unittest discover -s tests -v        (or:  pytest -q)
"""
import os
import shutil
import sqlite3
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

TMP = tempfile.mkdtemp(prefix="nexus360-tests-")
TEMPLATE_DB = os.path.join(TMP, "template.sqlite3")
os.environ["DATABASE_URL"] = f"sqlite:///{TEMPLATE_DB}"
os.environ["UPLOAD_DIR"] = os.path.join(TMP, "uploads")
os.environ["AUTO_JOBS"] = "0"

_c = sqlite3.connect(TEMPLATE_DB)
_c.executescript(open(os.path.join(_ROOT, "db", "schema_sqlite.sql"), encoding="utf-8").read())
_c.commit(); _c.close()

import io, contextlib  # noqa: E402
from db import seed  # noqa: E402
with contextlib.redirect_stdout(io.StringIO()):
    seed.main()
