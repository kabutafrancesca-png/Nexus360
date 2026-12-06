"""Opportunity Maturity Model + Experiential Journey triggers (proposal Module 2)."""
from datetime import datetime, timedelta, timezone

from tests.base import NexusCase, query_one, query_all, execute
from app.modules.pipeline import service as pipe
from app.modules.journey import service as journey
from app.utils import days_ago_iso


class MaturityModel(NexusCase):
    def test_tier_ranges_match_proposal(self):
        for score in range(0, 101):
            tier, prob = pipe.score_to_maturity(score)
            lo, hi = {"bronze": (10, 20), "silver": (30, 50), "gold": (60, 75), "platinum": (80, 95)}[tier]
            self.assertTrue(lo <= prob <= hi, (score, tier, prob))
        self.assertEqual(pipe.score_to_maturity(29)[0], "bronze")
        self.assertEqual(pipe.score_to_maturity(30)[0], "silver")
        self.assertEqual(pipe.score_to_maturity(60)[0], "gold")
        self.assertEqual(pipe.score_to_maturity(80)[0], "platinum")

    def test_seeded_deals_use_all_tiers_consistently(self):
        for o in query_all("SELECT * FROM opportunities WHERE stage NOT IN ('closed_won','closed_lost')"):
            tier, prob = pipe.score_to_maturity(o["maturity_score"], o["stage"])
            self.assertEqual(o["maturity"], tier, o["name"])
            self.assertAlmostEqual(o["win_probability"], prob, places=1)
            self.assertAlmostEqual(o["weighted_amount"], round(o["amount"] * o["win_probability"] / 100, 2), places=1)
        self.assertGreaterEqual(len({o["maturity"] for o in query_all("SELECT maturity FROM opportunities")}), 3)

    def test_stage_move_regrades_and_writes_history(self):
        o = self.opp("Freshmart — Cloud POS hosting")
        before = query_one("SELECT COUNT(*) AS n FROM opportunity_history WHERE opportunity_id = ?", (o["id"],))["n"]
        res = pipe.update_opportunity_stage(o["id"], "negotiation", changed_by=self.uid("am"))
        self.assertEqual(res["maturity"], "gold")
        self.assertGreater(query_one("SELECT COUNT(*) AS n FROM opportunity_history WHERE opportunity_id = ?", (o["id"],))["n"], before)

    def test_explanation_sums_to_score(self):
        o = self.opp("Zambezi — Lusaka DC2 expansion")
        ex = pipe.explain_opportunity(o["id"])
        self.assertEqual(max(0, min(100, sum(p["points"] for p in ex["parts"]))), ex["score"])
        self.assertTrue(any("qualifying engagement" in p["label"] for p in ex["parts"]))

    def test_dormant_deal_is_downgraded_and_threshold_is_configurable(self):
        o = self.opp("Eastern Agro — First connectivity deal")
        execute("UPDATE opportunities SET stage='proposal', maturity_score=42, maturity='silver', last_activity_at=? WHERE id=?", (days_ago_iso(60), o["id"]))
        res = pipe.degrade_dormant_opportunities(dormant_days=14)
        item = [i for i in res["items"] if i["id"] == o["id"]][0]
        self.assertTrue(item["changed"])
        self.assertLess(item["new_score"], 42)
        self.assertEqual(query_one("SELECT maturity FROM opportunities WHERE id=?", (o["id"],))["maturity"], "bronze")
        # a huge threshold means nothing is dormant
        self.assertEqual(pipe.degrade_dormant_opportunities(dormant_days=999)["dormant_found"], 0)

    def test_closed_won_creates_live_service(self):
        o = self.opp("Pay-Zed — SD-WAN for agent network")
        self.assertIsNone(query_one("SELECT id FROM account_services WHERE account_id=? AND product_id=?", (o["account_id"], o["product_id"])))
        pipe.update_opportunity_stage(o["id"], "closed_won", changed_by=self.uid("am"))
        svc = query_one("SELECT * FROM account_services WHERE account_id=? AND product_id=?", (o["account_id"], o["product_id"]))
        self.assertTrue(svc["is_active"])
        self.assertAlmostEqual(svc["monthly_value"], round(o["amount"] / 12, 2), places=1)

    def test_lead_conversion_creates_account_contact_opportunity(self):
        lead = query_one("SELECT * FROM leads WHERE status='qualified' LIMIT 1")
        res = pipe.convert_lead(lead["id"], self.uid("am"), amount=50000)
        self.assertIsNotNone(query_one("SELECT id FROM accounts WHERE id=?", (res["account_id"],)))
        self.assertEqual(query_one("SELECT status FROM leads WHERE id=?", (lead["id"],))["status"], "converted")
        with self.assertRaises(ValueError):
            pipe.convert_lead(lead["id"], self.uid("am"))


class JourneyTriggers(NexusCase):
    def _log(self, **kw):
        acc = self.acc("Mukuba Retail Holdings")
        opp = self.opp("Mukuba — Store network optimisation")
        contacts = [c["id"] for c in query_all("SELECT id FROM contacts WHERE account_id=?", (acc["id"],))]
        data = dict(account_id=acc["id"], opportunity_id=opp["id"], type="dc_tour", title="Board DC tour",
                    event_date=(datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S"), attendee_ids=contacts)
        data.update(kw)
        return opp, journey.log_engagement(data, self.uid("am"))

    def test_qualifying_tour_fires_all_four_triggers(self):
        opp, res = self._log()
        t = res["trigger"]
        self.assertTrue(t["fired"])
        # 1 maturity elevated
        self.assertGreater(t["maturity_update"]["maturity_score"], t["maturity_update"]["previous_score"])
        self.assertEqual(query_one("SELECT maturity_score FROM opportunities WHERE id=?", (opp["id"],))["maturity_score"], t["maturity_update"]["maturity_score"])
        # 2 follow-up task with SLA
        task = t["task"]
        self.assertEqual(task["sla_hours"], 24)
        self.assertEqual(task["status"], "open")
        self.assertEqual(task["assigned_to"], self.acc("Mukuba Retail Holdings")["owner_id"])
        # 3 sales manager notified
        mgr = query_one("SELECT COUNT(*) AS n FROM notifications WHERE user_id=? AND title LIKE 'Qualifying%'", (self.uid("manager"),))["n"]
        self.assertGreaterEqual(mgr, 1)
        # 4 next best action suggestions
        self.assertTrue(t["suggestions"])
        self.assertIn("next_best_action", t)

    def test_non_qualifying_engagement_does_not_bump_deal(self):
        opp, res = self._log(type="email", title="Follow-up email")
        self.assertFalse(res["trigger"]["fired"])
        self.assertIsNone(res["trigger"]["maturity_update"])
        self.assertIsNone(res["trigger"]["task"])

    def test_future_event_is_scheduled_then_completion_fires_triggers(self):
        future = (datetime.now(timezone.utc) + timedelta(days=5)).strftime("%Y-%m-%d %H:%M:%S")
        opp, res = self._log(event_date=future)
        ev = res["event"]
        self.assertEqual(ev["status"], "scheduled")
        self.assertFalse(res["trigger"]["fired"])
        prompt = query_one("SELECT * FROM tasks WHERE event_id=? AND kind='engagement'", (ev["id"],))
        self.assertIn("Log outcome", prompt["title"])
        done = journey.complete_engagement(ev["id"], {"outcome_notes": "Great visit", "attendee_ids": []}, self.uid("am"))
        self.assertTrue(done["trigger"]["fired"])
        self.assertEqual(query_one("SELECT status FROM engagement_events WHERE id=?", (ev["id"],))["status"], "completed")
        self.assertEqual(query_one("SELECT status FROM tasks WHERE id=?", (prompt["id"],))["status"], "done")
        with self.assertRaises(ValueError):
            journey.complete_engagement(ev["id"], {}, self.uid("am"))

    def test_next_best_action_follows_engagement_pattern(self):
        acc = self.acc("Mukuba Retail Holdings")
        acts = " ".join(x["action"] for x in journey.suggest_next_actions(acc["id"]))
        self.assertIn("Invite decision-makers", acts)           # only a meeting so far — no tour / demo / briefing
        zam = self.acc("Copperbelt Minerals Group")      # tour + demo done, no exec briefing
        acts = " ".join(s["action"] for s in journey.suggest_next_actions(zam["id"]))
        self.assertIn("executive briefing", acts)

    def test_pending_post_event_prompts_listed(self):
        self.assertTrue(any(p["company_name"] == "Chilenje Health Network" for p in journey.pending_outcome_logs()))

    def test_ics_export(self):
        r = self.login("am").get("/journey/calendar.ics")
        body = r.get_data(as_text=True)
        self.assertEqual(r.mimetype, "text/calendar")
        self.assertIn("BEGIN:VEVENT", body)
        self.assertIn("\r\n", body)

    def test_post_via_ui_creates_event_and_redirects(self):
        acc = self.acc("Freshmart Stores")
        r = self.login("rep").post("/journey/new", data={"account_id": acc["id"], "type": "solution_demo", "title": "Demo",
                                                         "event_date": "2026-01-01T10:00", "is_qualifying_set": "1", "is_qualifying": "on"})
        self.assertEqual(r.status_code, 302)
        self.assertIn("/journey/events/", r.headers["Location"])

    def test_overdue_task_sync(self):
        n = journey.sync_overdue_tasks()
        self.assertGreaterEqual(n + query_one("SELECT COUNT(*) AS n FROM tasks WHERE status='overdue'")["n"], 1)
