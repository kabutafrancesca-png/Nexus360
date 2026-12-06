"""Portability (Postgres + SQLite), RBAC, audit immutability, CSRF."""
import os
import re
import sqlite3

from tests.base import NexusCase, query_one, query_all, execute
from tests import _ROOT
from app.permissions import can

def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


BANNED = [r"datetime\('now'", r"INSERT OR (IGNORE|REPLACE)", r"julianday", r"::text", r"date\('now'",
          r"\bis_active\s*=\s*1\b", r"\bis_read\s*=\s*0\b", r"strftime\('", r"AUTOINCREMENT"]


class Portability(NexusCase):
    def test_no_sqlite_only_sql_in_app_code(self):
        offenders = []
        for root, _d, files in os.walk(os.path.join(_ROOT, "app")):
            for f in files:
                if not f.endswith((".py", ".html")):
                    continue
                text = _read(os.path.join(root, f))
                if f == "db.py":
                    text = text.split('"""', 2)[2]          # docstring mentions the banned tokens on purpose
                for pat in BANNED:
                    if re.search(pat, text):
                        offenders.append((f, pat))
        self.assertEqual(offenders, [])

    def test_schemas_define_same_tables_and_new_columns(self):
        pg = _read(os.path.join(_ROOT, "db", "schema.sql"))
        sq = _read(os.path.join(_ROOT, "db", "schema_sqlite.sql"))
        t_pg = set(re.findall(r"CREATE TABLE (?:IF NOT EXISTS )?(\w+)", pg))
        t_sq = set(re.findall(r"CREATE TABLE (?:IF NOT EXISTS )?(\w+)", sq))
        self.assertEqual(t_pg, t_sq)
        for col in ("sla_terms", "renewed_from_id", "decline_reason", "score_detail", "confidence", "completed_at"):
            self.assertIn(col, pg); self.assertIn(col, sq)
        self.assertIn("audit_logs_immutable", pg)

    def test_rows_have_json_safe_types(self):
        a = query_one("SELECT * FROM accounts LIMIT 1")
        for v in a.values():
            self.assertIsInstance(v, (str, int, float, type(None), bytes))


class Rbac(NexusCase):
    def test_capability_matrix(self):
        self.assertTrue(can("view_pricing", "account_manager"))
        self.assertFalse(can("view_pricing", "sales_rep"))
        self.assertFalse(can("view_pricing", "noc_liaison"))
        self.assertFalse(can("view_pii", "noc_liaison"))
        self.assertTrue(can("record_usage", "noc_liaison"))
        self.assertFalse(can("edit_accounts", "executive"))

    def test_pricing_masked_for_sales_rep_but_visible_for_manager(self):
        cid = query_one("SELECT id FROM contracts WHERE status='active' AND annual_value > 0 LIMIT 1")["id"]
        rep = self.as_user("rep").get(f"/contracts/{cid}").get_data(as_text=True)
        mgr = self.as_user("manager").get(f"/contracts/{cid}").get_data(as_text=True)
        self.assertIn("restricted", rep)
        self.assertNotIn("restricted", mgr.split("Annual value")[1][:200])
        val = query_one("SELECT annual_value FROM contracts WHERE id = ?", (cid,))["annual_value"]
        self.assertIn(f"{val:,.0f}", mgr)
        self.assertNotIn(f"{val:,.0f}", rep)

    def test_pii_masked_for_noc(self):
        acc = self.acc("Zambezi Telecom Group")
        html = self.as_user("noc").get(f"/cims/accounts/{acc['id']}").get_data(as_text=True)
        self.assertNotIn("@zambezi.example", html)
        self.assertIn("restricted", html)

    def test_forbidden_actions(self):
        acc = self.acc("Zambezi Telecom Group")
        self.assertEqual(self.as_user("exec").get("/cims/accounts/new").status_code, 403)
        self.assertEqual(self.as_user("rep").post(f"/cims/accounts/{acc['id']}/edit", data={"company_name": "x"}).status_code, 403)
        self.assertEqual(self.as_user("rep").get("/admin/audit").status_code, 403)
        self.assertEqual(self.as_user("am").get("/admin/settings").status_code, 403)

    def test_executive_is_read_only_but_sees_audit(self):
        c = self.as_user("exec")
        self.assertEqual(c.get("/admin/audit").status_code, 200)
        self.assertEqual(c.get("/dashboard/").status_code, 200)

    def test_cross_site_post_blocked(self):
        c = self.login("admin")
        r = c.post("/pipeline/dormancy/run", headers={"Origin": "https://evil.example"})
        self.assertEqual(r.status_code, 403)


class Audit(NexusCase):
    def test_audit_log_is_append_only(self):
        n = query_one("SELECT COUNT(*) AS n FROM audit_logs")["n"]
        self.assertGreater(n, 0)
        with self.assertRaises(sqlite3.IntegrityError):
            execute("DELETE FROM audit_logs")
        with self.assertRaises(sqlite3.IntegrityError):
            execute("UPDATE audit_logs SET action = 'x'")

    def test_updates_record_user_and_delta(self):
        c = self.login("manager")
        acc = self.acc("Freshmart Stores")
        c.post(f"/cims/accounts/{acc['id']}/edit", data={"company_name": "Freshmart Stores", "tier": "strategic", "status": "active", "country": "Zambia"})
        row = query_one("SELECT * FROM audit_logs WHERE entity_type='account' AND entity_id = ? AND action='update' ORDER BY id DESC LIMIT 1", (acc["id"],))
        self.assertIsNotNone(row["user_id"])
        self.assertIn('"tier": ["standard", "strategic"]', row["changes"])

    def test_viewer_filters_and_csv(self):
        c = self.login("admin")
        self.assertEqual(c.get("/admin/audit?action=create&entity_type=account").status_code, 200)
        r = c.get("/admin/audit?format=csv")
        self.assertEqual(r.mimetype, "text/csv")
        self.assertIn("timestamp,user", r.get_data(as_text=True).splitlines()[0])
