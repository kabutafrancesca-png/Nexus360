"""API governance (JWT / API keys / OpenAPI), channels, scheduled jobs, retention, exports."""
import json

from tests.base import NexusCase, query_one, query_all, execute
from app import jobs, apiauth
from app.modules.integrations import service as integ


class ApiAuth(NexusCase):
    def _token(self, who):
        r = self.app.test_client().post("/api/auth/token", json={"email": f"{who}@infratel.test", "password": "nexus123"})
        self.assertEqual(r.status_code, 200)
        return r.get_json()["access_token"]

    def test_token_endpoint(self):
        c = self.app.test_client()
        self.assertEqual(c.post("/api/auth/token", json={"email": "admin@infratel.test", "password": "bad"}).status_code, 401)
        r = c.post("/api/auth/token", json={"email": "am@infratel.test", "password": "nexus123"}).get_json()
        self.assertEqual(r["token_type"], "Bearer"); self.assertEqual(r["role"], "account_manager")

    def test_jwt_validation(self):
        t = self._token("am")
        self.assertIsNotNone(apiauth.jwt_decode(t))
        self.assertIsNone(apiauth.jwt_decode(t[:-3] + "abc"))                   # bad signature
        self.assertIsNone(apiauth.jwt_decode(apiauth.jwt_encode({"sub": "x"}, ttl_minutes=-1)))   # expired

    def test_endpoints_require_credentials_and_session_cookie_is_not_enough(self):
        c = self.login("admin")
        self.assertEqual(c.get("/api/v1/accounts").status_code, 401)
        self.assertEqual(self.app.test_client().get("/api/v1/accounts", headers={"Authorization": "Bearer junk"}).status_code, 401)

    def test_jwt_applies_role_based_redaction(self):
        for who, expect_hidden in (("rep", True), ("manager", False)):
            r = self.app.test_client().get("/api/v1/accounts", headers={"Authorization": f"Bearer {self._token(who)}"}).get_json()
            self.assertEqual(r["data"][0]["contracted_revenue"] is None, expect_hidden, who)
        acc = self.acc("Zambezi Telecom Group")["id"]
        d = self.app.test_client().get(f"/api/v1/accounts/{acc}", headers={"Authorization": f"Bearer {self._token('noc')}"}).get_json()["data"]
        self.assertIsNone(d["contacts"][0]["email"])

    def test_write_requires_capability(self):
        h = lambda who: {"Authorization": f"Bearer {self._token(who)}"}
        c = self.app.test_client()
        self.assertEqual(c.post("/api/v1/accounts", json={"company_name": "X"}, headers=h("rep")).status_code, 403)
        r = c.post("/api/v1/accounts", json={"company_name": "API Co", "tier": "key"}, headers=h("manager"))
        self.assertEqual(r.status_code, 201)
        self.assertTrue(query_one("SELECT id FROM audit_logs WHERE entity_type='account' AND changes LIKE '%api:jwt%'"))

    def test_api_key_system_endpoints(self):
        key = {"X-API-Key": self.api_key()}
        c = self.app.test_client()
        self.assertEqual(c.get("/api/v1/me", headers=key).get_json()["data"]["kind"], "key")
        acc = self.acc("Chilenje Health Network")
        r = c.post("/api/v1/usage", json=[{"account_id": acc["id"], "product_id": self.prod("Cloud Compute")["id"], "metric_name": "cpu_peak_pct", "value": 97},
                                           {"account_id": "nope", "product_id": 1, "metric_name": "x", "value": 1}], headers=key)
        self.assertEqual(r.status_code, 207)
        self.assertEqual(r.get_json()["data"]["ingested"], 1)
        # JWT users cannot call system-only webhooks
        jwt = {"Authorization": f"Bearer {self._token('admin')}"}
        self.assertEqual(c.post("/api/v1/inbound/email", json={}, headers=jwt).status_code, 403)

    def test_erp_and_espf_inbound(self):
        key = {"X-API-Key": self.api_key()}
        c = self.app.test_client()
        cid = query_one("SELECT id FROM contracts WHERE status='active' LIMIT 1")["id"]
        c.post(f"/api/v1/contracts/{cid}/billing", json={"erp_ref": "ERP-7781"}, headers=key)
        self.assertEqual(query_one("SELECT erp_ref FROM contracts WHERE id=?", (cid,))["erp_ref"], "ERP-7781")
        r = c.post("/api/v1/espf/opportunities", json={"account": "Freshmart Stores", "deal_name": "eSPF deal", "stage": "discovery", "amount": 1000}, headers=key)
        self.assertEqual(r.status_code, 201)
        opp = self.opp("eSPF deal")
        r2 = c.post("/api/v1/espf/opportunities", json={"nexus_id": opp["id"], "stage": "negotiation"}, headers=key)
        self.assertFalse(r2.get_json()["data"]["created"])
        self.assertEqual(query_one("SELECT stage FROM opportunities WHERE id=?", (opp["id"],))["stage"], "negotiation")

    def test_inbound_email_and_call_match_contacts(self):
        key = {"X-API-Key": self.api_key()}
        c = self.app.test_client()
        ct = query_one("SELECT email, phone, account_id FROM contacts WHERE phone IS NOT NULL AND email IS NOT NULL LIMIT 1")
        r = c.post("/api/v1/inbound/email", json={"from": ct["email"].upper(), "subject": "Re: renewal", "body": "ok"}, headers=key).get_json()["data"]
        self.assertEqual(r["account_id"], ct["account_id"])
        r = c.post("/api/v1/inbound/call", json={"number": ct["phone"].replace(" ", "")}, headers=key).get_json()["data"]
        self.assertTrue(r["matched"]); self.assertIn(ct["account_id"], r["screen_pop_url"])

    def test_openapi_is_generated_from_routes(self):
        spec = self.app.test_client().get("/api/openapi.json").get_json()
        self.assertEqual(spec["openapi"], "3.0.3")
        self.assertIn("/api/v1/accounts/{account_id}", spec["paths"])
        self.assertIn("post", spec["paths"]["/api/v1/usage"])
        self.assertEqual(self.app.test_client().get("/api/docs").status_code, 200)


class Channels(NexusCase):
    def test_email_and_sms_simulated_and_logged(self):
        ct = query_one("SELECT id, email, phone FROM contacts WHERE phone IS NOT NULL LIMIT 1")
        base = query_one("SELECT COUNT(*) AS n FROM communications WHERE contact_id=? AND status='simulated'", (ct["id"],))["n"]
        self.assertEqual(integ.send_email(ct["email"], "Hi", "Body", contact_id=ct["id"]), "simulated")
        self.assertEqual(integ.send_sms(ct["phone"], "Hi", contact_id=ct["id"]), "simulated")
        self.assertEqual(query_one("SELECT COUNT(*) AS n FROM communications WHERE contact_id=? AND status='simulated'", (ct["id"],))["n"], base + 2)

    def test_template_rendering_via_compose(self):
        ct = query_one("SELECT id FROM contacts WHERE full_name='Patricia Kunda'")["id"]
        t = query_one("SELECT id FROM message_templates WHERE name='Data centre tour invitation'")["id"]
        d = self.login("am").get(f"/integrations/compose/context?template_id={t}&contact_id={ct}").get_json()
        self.assertIn("Patricia Kunda", d["body"]); self.assertIn("Lusaka Commercial Bank", d["subject"]); self.assertNotIn("{{", d["body"])

    def test_screen_pop_redirects_to_account(self):
        ct = query_one("SELECT phone, account_id FROM contacts WHERE phone IS NOT NULL LIMIT 1")
        r = self.login("am").get("/integrations/cti/screenpop", query_string={"number": ct["phone"]})
        self.assertIn(ct["account_id"], r.headers["Location"])
        self.assertTrue(query_one("SELECT id FROM communications WHERE channel='call' AND direction='inbound'"))

    def test_field_mapping_applied_to_erp_payload(self):
        e = {"company_name": "Acme", "contract_number": "NX-1", "annual_value": 5, "secret": "no"}
        self.assertEqual(integ.apply_mapping(e, {"customer_name": "company_name", "ref": "contract_number"}), {"customer_name": "Acme", "ref": "NX-1"})
        cid = query_one("SELECT id FROM contracts WHERE status='active' LIMIT 1")["id"]
        self.assertEqual(integ.dispatch("contract.activated", "contract", cid), "simulated")
        execute("UPDATE integration_configs SET is_enabled = ? WHERE name='erp'", (False,))
        self.assertIsNone(integ.dispatch("contract.activated", "contract", cid))

    def test_stage_change_pushes_to_espf(self):
        o = self.opp("Freshmart — Cloud POS hosting")
        n = query_one("SELECT COUNT(*) AS n FROM sync_logs WHERE integration='espf'")["n"]
        self.login("am").post(f"/pipeline/opportunities/{o['id']}/stage", data={"stage": "discovery"})
        self.assertGreater(query_one("SELECT COUNT(*) AS n FROM sync_logs WHERE integration='espf'")["n"], n)


class JobsAndReports(NexusCase):
    def test_run_all_is_idempotent_and_error_free(self):
        r1 = jobs.run_all("test")
        self.assertFalse([k for k, v in r1.items() if isinstance(v, dict) and "error" in v], r1)
        n = query_one("SELECT COUNT(*) AS n FROM notifications")["n"]
        r2 = jobs.run_all("test")
        self.assertEqual(r2["renewal_scan"]["alerts_sent"], 0)
        self.assertEqual(query_one("SELECT COUNT(*) AS n FROM notifications")["n"], n)

    def test_status_flags_are_derived(self):
        st = {a["company_name"]: a["status"] for a in query_all("SELECT company_name, status FROM accounts")}
        self.assertEqual(st["Chilenje Health Network"], "at_risk")             # negative decision-maker + overdue + contract ending
        self.assertEqual(st["Zambezi Telecom Group"], "renewal_due")           # contract ends in 25 days
        self.assertEqual(len({v for v in st.values()}), 4, st)                  # variety across the portfolio
        a = self.acc("Chilenje Health Network")
        h = json.loads(a["score_detail"])["health"]
        self.assertEqual(sum(p["points"] for p in h["parts"]), a["health_score"])

    def test_churned_is_sticky(self):
        a = self.acc("Freshmart Stores")
        execute("UPDATE accounts SET status='churned' WHERE id=?", (a["id"],))
        jobs.run_all("test")
        self.assertEqual(self.acc("Freshmart Stores")["status"], "churned")

    def test_retention_policy_purges_only_when_enabled(self):
        execute("UPDATE communications SET created_at = '2019-01-01 00:00:00' WHERE id IN (SELECT id FROM communications LIMIT 2)")
        jobs.apply_retention()
        self.assertGreaterEqual(query_one("SELECT COUNT(*) AS n FROM communications WHERE created_at < '2020-01-01'")["n"], 2)
        execute("UPDATE retention_policies SET is_enabled = ? WHERE entity_type='communications'", (True,))
        out = jobs.apply_retention()
        self.assertEqual(out["communications"], 2)
        self.assertEqual(query_one("SELECT COUNT(*) AS n FROM communications WHERE created_at < '2020-01-01'")["n"], 0)
        self.assertTrue(query_one("SELECT id FROM audit_logs WHERE entity_type='retention'"))
        self.assertEqual(self.as_user("am").post("/admin/retention", data={}).status_code, 403)

    def test_forecast_variance_has_history(self):
        from app.modules.dashboard import service as dash
        rows = dash.forecast_variance()
        past = [r for r in rows if r["variance"] is not None]
        self.assertGreaterEqual(len(past), 3)
        for r in past:
            self.assertAlmostEqual(r["variance"], r["delivered"] - r["forecast"], places=1)
        self.assertTrue(any(r["current"] for r in rows))

    def test_exports(self):
        c = self.login("manager")
        for name in ("pipeline", "accounts", "renewals", "crosssell"):
            r = c.get(f"/dashboard/export/{name}.csv")
            self.assertEqual(r.mimetype, "text/csv"); self.assertGreater(len(r.data.splitlines()), 2)
        r = c.get("/dashboard/export/summary.pdf")
        self.assertTrue(r.data.startswith(b"%PDF"))
        self.assertEqual(self.as_user("rep").get("/dashboard/export/pipeline.csv").status_code, 403)
        rep_csv = self.login("exec").get("/dashboard/export/accounts.csv").get_data(as_text=True)
        self.assertIn("contracted_revenue", rep_csv)

    def test_settings_page_and_manual_run(self):
        c = self.login("admin")
        self.assertEqual(c.post("/admin/settings", data={"dormant_days": "21"}).status_code, 302)
        from app.settings import get_int
        self.assertEqual(get_int("dormant_days"), 21)
        self.assertEqual(c.post("/admin/jobs/run").status_code, 302)
        self.assertIn("Last job run", c.get("/admin/settings").get_data(as_text=True))


class HealthModel(NexusCase):
    def test_non_customers_are_never_flagged_at_risk(self):
        a = self.acc("CMG Solwezi Operations")
        self.assertEqual(a["status"], "active")
        self.assertIn("not yet a customer", json.loads(a["score_detail"])["health"]["status_reason"])
