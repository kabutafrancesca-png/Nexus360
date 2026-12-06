import os
import shutil
import uuid
import unittest

from tests import TEMPLATE_DB, TMP
from app import create_app
from app.db import query_all, query_one, execute

PASSWORD = "nexus123"


class NexusCase(unittest.TestCase):
    """Each test gets a private copy of the seeded database."""

    def setUp(self):
        self.db_path = os.path.join(TMP, f"{uuid.uuid4().hex}.sqlite3")
        shutil.copy(TEMPLATE_DB, self.db_path)
        self.app = create_app({"DATABASE_URL": f"sqlite:///{self.db_path}", "TESTING": True, "AUTO_JOBS": False})
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.client = self.app.test_client()

    def tearDown(self):
        self.ctx.pop()
        try:
            os.remove(self.db_path)
        except OSError:
            pass

    # helpers
    def login(self, who="admin", client=None):
        c = client or self.client
        r = c.post("/login", data={"email": f"{who}@infratel.test", "password": PASSWORD})
        self.assertIn(r.status_code, (302, 200))
        return c

    def as_user(self, who):
        return self.login(who, self.app.test_client())

    def uid(self, who):
        return query_one("SELECT id FROM users WHERE email = ?", (f"{who}@infratel.test",))["id"]

    def acc(self, name):
        return query_one("SELECT * FROM accounts WHERE company_name = ?", (name,))

    def opp(self, name):
        return query_one("SELECT * FROM opportunities WHERE name = ?", (name,))

    def prod(self, name):
        return query_one("SELECT * FROM products WHERE name = ?", (name,))

    def api_key(self):
        import hashlib, secrets
        raw = secrets.token_hex(32)
        execute("INSERT INTO api_keys (id, name, key_hash) VALUES (?,?,?)", (str(uuid.uuid4()), "test", hashlib.sha256(raw.encode()).hexdigest()))
        return raw
