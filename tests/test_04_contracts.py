"""Contract lifecycle (proposal Module 5): templates, versions, PDF, search, e-signature, renewals."""
import io
import os
import shutil
import subprocess
import unittest
from datetime import timedelta

from tests.base import NexusCase, query_one, query_all, execute
from app.modules.contracts import service as cs
from app.utils import today

HAVE_QPDF = shutil.which("qpdf") is not None
HAVE_PDFTOTEXT = shutil.which("pdftotext") is not None


def _create(self, **kw):
    acc = self.acc("Kalumbila Resources")
    tpl = query_one("SELECT id FROM contract_templates WHERE type='msa'")["id"]
    data = dict(account_id=acc["id"], title="Test MSA", type="msa", template_id=tpl, annual_value=120000,
                effective_date=today().isoformat(), expiry_date=(today() + timedelta(days=365)).isoformat())
    data.update(kw)
    return cs.create_contract(data, self.uid("am"))


class Generation(NexusCase):
    def test_all_four_standard_templates_exist(self):
        self.assertEqual({t["type"] for t in query_all("SELECT type FROM contract_templates")}, {"msa", "sla", "addendum", "nda"})

    def test_body_populated_from_cims(self):
        cid = _create(self)
        body = cs.latest_version(cid)["body_html"]
        self.assertIn("Kalumbila Resources", body)
        self.assertIn("Grace Lungu", body)                       # economic buyer from CIMS contacts
        self.assertIn("Colocation", body)                         # services from account_services
        self.assertIn("99.9%", body)                              # SLA commitments
        self.assertNotIn("{{", body)

    def test_html_in_values_is_escaped(self):
        cid = _create(self, sla_terms="<script>alert(1)</script>")
        self.assertNotIn("<script>", cs.latest_version(cid)["body_html"])

    def test_versioning_tracks_every_revision_and_locks_executed(self):
        cid = _create(self)
        cs.add_version(cid, "<p>v2</p>", "Tightened liability", self.uid("am"))
        vs = query_all("SELECT version_no, change_summary, created_by FROM contract_versions WHERE contract_id=? ORDER BY version_no", (cid,))
        self.assertEqual([v["version_no"] for v in vs], [1, 2])
        self.assertEqual(vs[1]["change_summary"], "Tightened liability")
        self.assertEqual(query_one("SELECT current_version FROM contracts WHERE id=?", (cid,))["current_version"], 2)
        active = query_one("SELECT id FROM contracts WHERE status='active' LIMIT 1")["id"]
        with self.assertRaises(ValueError):
            cs.add_version(active, "x", "x", self.uid("am"))

    def test_regenerate_repulls_account_data(self):
        cid = _create(self)
        execute("UPDATE accounts SET region = 'Copperbelt' WHERE company_name = 'Kalumbila Resources'")
        cs.regenerate_from_template(cid, self.uid("am"))
        self.assertIn("Copperbelt", cs.latest_version(cid)["body_html"])


class RepositoryAndPdf(NexusCase):
    def test_generated_pdf_is_valid(self):
        cid = query_one("SELECT id FROM contracts WHERE status='active' LIMIT 1")["id"]
        data, name = cs.contract_pdf(cid)
        path = os.path.join(os.environ["UPLOAD_DIR"], "t.pdf")
        open(path, "wb").write(data)
        self.assertTrue(data.startswith(b"%PDF"))
        self.assertIn(b"%%EOF", data[-64:])          # structural end marker
        if HAVE_QPDF:
            out = subprocess.run(["qpdf", "--check", path], capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        if HAVE_PDFTOTEXT:
            text = subprocess.run(["pdftotext", path, "-"], capture_output=True, text=True).stdout
            self.assertIn("Governing Law", text)

    @unittest.skipUnless(HAVE_PDFTOTEXT, "pdftotext (poppler) not installed")
    def test_pdf_hides_pricing_from_sales_rep(self):
        cid = query_one("SELECT id FROM contracts WHERE status='active' AND annual_value = 1450000")["id"]
        def pdf_text(who):
            r = self.as_user(who).get(f"/contracts/{cid}/pdf")
            path = os.path.join(os.environ["UPLOAD_DIR"], f"{who}.pdf"); open(path, "wb").write(r.data)
            return subprocess.run(["pdftotext", path, "-"], capture_output=True, text=True).stdout
        self.assertIn("1,450,000", pdf_text("manager"))
        self.assertNotIn("1,450,000", pdf_text("rep"))

    def test_upload_stores_pdf_and_rejects_fakes(self):
        cid = query_one("SELECT id FROM contracts WHERE status='draft' LIMIT 1")["id"]
        c = self.login("am")
        good = cs.contract_pdf(cid)[0]
        r = c.post(f"/contracts/{cid}/upload", data={"file": (io.BytesIO(good), "signed.pdf")}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302)
        row = query_one("SELECT pdf_path, pdf_filename FROM contracts WHERE id=?", (cid,))
        self.assertEqual(row["pdf_filename"], "signed.pdf")
        self.assertEqual(c.get(f"/contracts/{cid}/file").data[:4], b"%PDF")
        c.post(f"/contracts/{cid}/upload", data={"file": (io.BytesIO(b"<html>not a pdf"), "x.pdf")}, content_type="multipart/form-data")
        self.assertEqual(query_one("SELECT pdf_filename FROM contracts WHERE id=?", (cid,))["pdf_filename"], "signed.pdf")

    def test_full_text_clause_search(self):
        hits = cs.search("service credits")
        self.assertTrue(hits and all(h["snippet"] for h in hits))
        self.assertTrue(any(h["type"] == "sla" for h in hits))
        self.assertIn("<mark>", hits[0]["snippet"])
        self.assertEqual(cs.search("zzz-no-such-clause"), [])
        self.assertTrue(cs.search("NX-2026-0001"))

    def test_search_cannot_be_used_to_probe_hidden_pricing(self):
        self.as_user("rep").get("/")                                  # sets session role through the request below
        c = self.as_user("rep")
        html = c.get("/contracts/?q=1,450,000").get_data(as_text=True)
        self.assertNotIn("NX-2026-0001", html)
        self.assertIn("NX-2026-0001", self.as_user("manager").get("/contracts/?q=1,450,000").get_data(as_text=True))


class ESignature(NexusCase):
    def _pending(self):
        return query_one("SELECT id FROM contracts WHERE status='pending_signature'")["id"]

    def _signers(self, cid):
        return query_all("SELECT * FROM contract_signatories WHERE contract_id=? ORDER BY sign_order", (cid,))

    def test_sequential_order_enforced(self):
        cid = self._pending()
        s1, s2, s3 = self._signers(cid)
        self.assertEqual(cs.current_group(cid), 1)
        with self.assertRaisesRegex(ValueError, "not your turn"):
            cs.record_signature(s2["sign_token"], "", "Brian Chisenga")
        self.assertEqual(cs.record_signature(s1["sign_token"], "", "Dr. Namwali Sichone")["completed"], False)
        self.assertEqual(cs.current_group(cid), 2)
        self.assertIsNotNone(query_one("SELECT notified_at FROM contract_signatories WHERE id=?", (s2["id"],))["notified_at"])   # next signer notified
        self.assertIsNone(query_one("SELECT notified_at FROM contract_signatories WHERE id=?", (s3["id"],))["notified_at"])
        with self.assertRaisesRegex(ValueError, "already signed"):
            cs.record_signature(s1["sign_token"], "", "again")

    def test_completion_activates_and_runs_side_effects(self):
        cid = self._pending()
        opp_id = query_one("SELECT opportunity_id FROM contracts WHERE id=?", (cid,))["opportunity_id"]
        for s in self._signers(cid):
            res = cs.record_signature(s["sign_token"], "", s["full_name"])
        self.assertTrue(res["completed"])
        c = query_one("SELECT * FROM contracts WHERE id=?", (cid,))
        self.assertEqual(c["status"], "active")
        self.assertEqual(query_one("SELECT COUNT(*) AS n FROM renewal_alerts WHERE contract_id=?", (cid,))["n"], 4)
        self.assertEqual(query_one("SELECT stage FROM opportunities WHERE id=?", (opp_id,))["stage"], "closed_won")
        self.assertTrue(query_one("SELECT s.id FROM account_services s JOIN opportunities o ON o.product_id = s.product_id AND o.account_id = s.account_id WHERE o.id=?", (opp_id,)))
        self.assertTrue(query_one("SELECT id FROM sync_logs WHERE integration='erp' AND entity_id=?", (cid,)))      # ERP push (simulated)

    def test_parallel_group_signs_in_any_order(self):
        cid = self._pending()
        sigs = self._signers(cid)
        execute("UPDATE contract_signatories SET sign_order = 1 WHERE contract_id = ?", (cid,))
        for s in reversed(sigs):
            cs.record_signature(s["sign_token"], "", s["full_name"])
        self.assertEqual(query_one("SELECT status FROM contracts WHERE id=?", (cid,))["status"], "active")

    def test_decline_returns_contract_to_review_and_notifies_owner(self):
        cid = self._pending()
        s1 = self._signers(cid)[0]
        cs.decline_signature(s1["sign_token"], "Clause 6 unacceptable")
        self.assertEqual(query_one("SELECT status FROM contracts WHERE id=?", (cid,))["status"], "in_review")
        self.assertEqual(query_one("SELECT status, decline_reason FROM contract_signatories WHERE id=?", (s1["id"],))["decline_reason"], "Clause 6 unacceptable")
        owner = query_one("SELECT owner_id FROM contracts WHERE id=?", (cid,))["owner_id"]
        self.assertTrue(query_one("SELECT id FROM notifications WHERE user_id=? AND title LIKE 'Declined%'", (owner,)))
        # re-send resets and works again
        cs.set_status(cid, "pending_signature", self.uid("am"))
        self.assertEqual(query_one("SELECT status FROM contract_signatories WHERE id=?", (s1["id"],))["status"], "pending")

    def test_expired_links_are_marked_expired(self):
        cid = self._pending()
        s1 = self._signers(cid)[0]
        execute("UPDATE contract_signatories SET expires_at = '2020-01-01 00:00:00' WHERE id=?", (s1["id"],))
        with self.assertRaisesRegex(ValueError, "expired"):
            cs.record_signature(s1["sign_token"], "", "x")
        self.assertEqual(cs.expire_signatures(), 1)
        self.assertEqual(query_one("SELECT status FROM contract_signatories WHERE id=?", (s1["id"],))["status"], "expired")

    def test_public_sign_page_and_invalid_token(self):
        cid = self._pending()
        s1, s2, _ = self._signers(cid)
        c = self.app.test_client()                                   # not logged in: external signer
        self.assertIn("Review the agreement", c.get(f"/contracts/sign/{s1['sign_token']}").get_data(as_text=True))
        self.assertIn("not your turn", c.get(f"/contracts/sign/{s2['sign_token']}").get_data(as_text=True))
        self.assertEqual(c.get("/contracts/sign/nope").status_code, 404)
        r = c.post(f"/contracts/sign/{s1['sign_token']}", data={"typed_name": "Dr. Namwali Sichone", "signature_data": ""})
        self.assertIn("Signed", r.get_data(as_text=True))

    def test_cannot_send_without_signatories_or_with_unapproved_discount(self):
        cid = _create(self, discount_pct=10)
        cs.set_status(cid, "in_review", self.uid("am"))
        with self.assertRaisesRegex(ValueError, "signatory"):
            cs.set_status(cid, "pending_signature", self.uid("am"))
        cs.add_signatory(cid, "A Signer", "a@x.example", 1)
        with self.assertRaisesRegex(ValueError, "approval"):
            cs.set_status(cid, "pending_signature", self.uid("am"))
        self.assertEqual(self.as_user("am").post(f"/contracts/{cid}/approve-discount").status_code, 403)
        self.assertEqual(self.as_user("manager").post(f"/contracts/{cid}/approve-discount").status_code, 302)
        cs.set_status(cid, "pending_signature", self.uid("am"))

    def test_invalid_transition_rejected(self):
        cid = query_one("SELECT id FROM contracts WHERE status='active' LIMIT 1")["id"]
        with self.assertRaises(ValueError):
            cs.set_status(cid, "draft", self.uid("am"))


class Renewals(NexusCase):
    def test_escalation_ladder(self):
        # the seed already ran the scheduled jobs, so the escalation notifications exist
        def alerts(title_like):
            return {r["user_id"] for r in query_all("SELECT user_id FROM notifications WHERE title LIKE ?", (title_like,))}
        # 25 days left (Zambezi MSA) → FINAL alert reaches AM + sales manager + executive sponsor
        final = alerts("FINAL 30-day renewal alert: Zambezi%")
        self.assertEqual(final, {self.uid("am"), self.uid("manager"), self.uid("exec")})
        # 70 days (LCB) → 90-day level: AM + manager, no executive yet
        mid = alerts("90-day renewal alert: Lusaka Commercial Bank%")
        self.assertEqual(mid, {self.uid("am"), self.uid("manager")})
        # 140 days (Copperbelt) → 6-month level: AM only
        early = alerts("6-month renewal alert: Copperbelt%")
        self.assertEqual(early, {self.uid("am2")})

    def test_alerts_are_sent_once_and_sms_reminder_logged(self):
        cs.run_renewal_scan()
        n = query_one("SELECT COUNT(*) AS n FROM notifications")["n"]
        again = cs.run_renewal_scan()
        self.assertEqual(again["alerts_sent"], 0)
        self.assertEqual(query_one("SELECT COUNT(*) AS n FROM notifications")["n"], n)
        self.assertTrue(query_one("SELECT id FROM communications WHERE channel='sms' AND body LIKE '%expires%'"))
        self.assertEqual(query_one("SELECT COUNT(*) AS n FROM tasks WHERE kind='renewal' AND title LIKE 'Renewal:%Zambezi%'")["n"], 1)

    def test_expired_contracts_flip_status_and_auto_renew_extends(self):
        cs.run_renewal_scan()
        self.assertEqual(query_one("SELECT status FROM contracts WHERE title='Retail Connectivity Agreement'")["status"], "expired")
        pz = query_one("SELECT id FROM contracts WHERE title='MSA — Cloud & DR'")["id"]
        execute("UPDATE contracts SET expiry_date = ? WHERE id=?", ((today() - timedelta(days=1)).isoformat(), pz))
        cs.run_renewal_scan()
        c = query_one("SELECT status, expiry_date FROM contracts WHERE id=?", (pz,))
        self.assertEqual(c["status"], "active")
        self.assertGreater(c["expiry_date"], today().isoformat())

    def test_dashboard_buckets(self):
        b = cs.renewal_dashboard()
        self.assertTrue(any("Zambezi" in r["company_name"] for r in b["renegotiation"]))     # renewal draft already open
        self.assertTrue(any("Chilenje" in r["company_name"] for r in b["at_risk"]))           # 10 days left, nothing started
        self.assertTrue(b["due"])
        self.assertTrue(any("2024" in r["title"] for r in b["renewed"]))

    def test_start_renewal_clones_and_activation_marks_original_renewed(self):
        old = query_one("SELECT id FROM contracts WHERE title='Master Service Agreement — Core Banking Hosting'")["id"]
        new = cs.start_renewal(old, self.uid("am"))
        n = query_one("SELECT * FROM contracts WHERE id=?", (new,))
        self.assertEqual(n["renewed_from_id"], old); self.assertEqual(n["status"], "draft")
        self.assertIn("Core Banking", cs.latest_version(new)["body_html"])
        with self.assertRaisesRegex(ValueError, "already in progress"):
            cs.start_renewal(old, self.uid("am"))
        cs.set_status(new, "in_review", self.uid("am")); cs.set_status(new, "active", self.uid("am"))
        self.assertEqual(query_one("SELECT status FROM contracts WHERE id=?", (old,))["status"], "renewed")
