"""VSI & ABM (Module 3) and the Intelligent Cross-Sell engine (Module 4)."""
from tests.base import NexusCase, query_one, query_all, execute
from app.modules.vsi import service as vsi
from app.modules.crosssell import engine
from app.modules.pipeline import service as pipe


class Vsi(NexusCase):
    def test_all_six_verticals_have_four_heat_dimensions(self):
        rows = vsi.sector_metrics()
        self.assertEqual(len(rows), 6)
        for r in rows:
            for k in ("revenue", "velocity", "churn_risk", "expansion", "heat_revenue", "heat_velocity", "heat_churn", "heat_expansion"):
                self.assertIn(k, r)
            for k in ("heat_revenue", "heat_velocity", "heat_churn", "heat_expansion"):
                self.assertTrue(0 <= r[k] <= 1)
        self.assertAlmostEqual(sum(r["share"] for r in rows), 100, delta=0.5)
        self.assertEqual([r["rank"] for r in rows], list(range(1, 7)))

    def test_growth_trend_derived_from_snapshots(self):
        trends = {r["vertical"]: r["trend"] for r in vsi.sector_metrics()}
        self.assertEqual(trends["Mining"], "growing")
        self.assertEqual(trends["Telecommunications"], "declining")
        self.assertIn(trends["Government & Public Sector"], ("stable", "growing", "declining"))

    def test_strategic_score_composition(self):
        vsi.compute_strategic_scores()
        top = vsi.top_accounts(5)
        self.assertEqual(top[0]["strategic_score"], max(a["strategic_score"] for a in top))
        a = self.acc(top[0]["company_name"])
        import json
        parts = json.loads(a["score_detail"])["strategic"]["parts"]
        self.assertEqual(sum(p["max"] for p in parts), 100)
        self.assertAlmostEqual(sum(p["points"] for p in parts), a["strategic_score"], delta=0.2)
        # a churn-risk, tiny account must rank below the group leaders
        scores = {x["company_name"]: x["strategic_score"] for x in query_all("SELECT company_name, strategic_score FROM accounts")}
        self.assertGreater(scores["Zambezi Telecom Group"], scores["Freshmart Stores"])

    def test_account_group_penetration_and_geo(self):
        g = vsi.account_group(self.acc("Copperbelt Minerals Group")["id"])
        self.assertEqual(g["entities_total"], 2)
        self.assertEqual(g["entities_served"], 1)
        self.assertEqual(g["entity_penetration"], 50)
        # opening from the subsidiary resolves to the same group
        self.assertEqual(vsi.account_group(self.acc("CMG Solwezi Operations")["id"])["root"]["company_name"], "Copperbelt Minerals Group")

    def test_white_space_detection_suggests_uncovered_subsidiary(self):
        sug = vsi.detect_white_space(self.acc("Lusaka Commercial Bank")["id"])
        self.assertTrue(any("LCB Capital Markets" in s["description"] for s in sug))

    def test_buying_committee_graph_flags_gaps_and_objectives(self):
        g = vsi.committee_graph(self.acc("Copperbelt Minerals Group")["id"])
        roles = {n["role"] for n in g["nodes"]}
        self.assertTrue({"economic_buyer", "technical_evaluator", "influencer", "blocker"} <= roles)
        self.assertIn("Champion", g["coverage_gaps"])
        blocker = [n for n in g["nodes"] if n["role"] == "blocker"][0]
        self.assertEqual(blocker["objective"], "Proactively resolve objections with evidence")
        self.assertEqual(blocker["sentiment"], "negative")
        ceo = [n for n in vsi.committee_graph(self.acc("Zambezi Telecom Group")["id"])["nodes"] if n["role"] == "economic_buyer"][0]
        self.assertTrue(ceo["events"])                       # engagement history attached
        self.assertTrue(ceo["last_interaction"])

    def test_pages_render_with_heatmap_and_graph(self):
        c = self.login("manager")
        self.assertIn("Sector Performance Heatmap", c.get("/vsi/").get_data(as_text=True))
        html = c.get(f"/vsi/account/{self.acc('Copperbelt Minerals Group')['id']}").get_data(as_text=True)
        self.assertIn("rel-graph", html)
        self.assertIn("Coverage gaps", html)


class CrossSell(NexusCase):
    def _recs(self, company):
        return {r["rule_key"]: r for r in query_all("SELECT * FROM recommendations WHERE account_id=? AND status='suggested'", (self.acc(company)["id"],))}

    def test_proposal_rule_table(self):
        self.assertIn("scale_up", self._recs("Zambezi Telecom Group"))            # colocation > 80%
        self.assertIn("compute_tier", self._recs("Lusaka Commercial Bank"))       # consistent peak load
        self.assertIn("sdwan", self._recs("Mukuba Retail Holdings"))              # latency spikes
        self.assertIn("draas", self._recs("Chilenje Health Network"))             # cloud with no DR
        self.assertIn("multisite", self._recs("Copperbelt Minerals Group"))       # single-site + multi-region
        self.assertNotIn("draas", self._recs("Pay-Zed Fintech"))                  # already has DRaaS
        self.assertNotIn("scale_up", self._recs("Lusaka Commercial Bank"))        # rack util only 64%

    def test_example_from_proposal_colocation_85_no_dr(self):
        acc = self.acc("Zambezi Telecom Group")
        r = self._recs("Zambezi Telecom Group")
        self.assertTrue(r["scale_up"]["probability"] > 70)
        self.assertIn("draas", r)
        sig = " ".join(__import__("json").loads(r["scale_up"]["signals"]))
        self.assertIn("rack utilisation 87%", sig)
        self.assertIn("Model:", sig)                                              # transparent reasoning

    def test_ranked_by_probability_times_impact(self):
        rows = query_all("SELECT probability, revenue_impact, priority_score FROM recommendations WHERE status='suggested' ORDER BY priority_score DESC")
        for r in rows:
            self.assertAlmostEqual(r["priority_score"], round(r["probability"] * r["revenue_impact"] / 100, 2), places=1)
        scores = [r["priority_score"] for r in rows]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_confidence_and_probability_bounds(self):
        for r in query_all("SELECT probability, confidence FROM recommendations"):
            self.assertTrue(0 < r["probability"] <= 100)
            self.assertTrue(20 <= r["confidence"] <= 95)

    def test_model_learns_from_outcomes(self):
        acc = self.acc("Mukuba Retail Holdings")
        before = self._recs("Mukuba Retail Holdings")["sdwan"]["probability"]
        sd = self.prod("SD-WAN")
        for i in range(6):                                    # six more dismissals of the same rule
            execute("""INSERT INTO recommendations (id, account_id, product_id, probability, revenue_impact, rule_key, signals, status)
                       VALUES (?,?,?,?,?,?,?,?)""", (f"learn-{i}", acc["id"], sd["id"], 50, 1000, "sdwan", "[]", "dismissed"))
        engine.run_rules(acc["id"])
        after = self._recs("Mukuba Retail Holdings")["sdwan"]["probability"]
        self.assertLess(after, before)

    def test_recommendation_expires_when_signal_clears(self):
        acc = self.acc("Mukuba Retail Holdings")
        engine.record_usage(acc["id"], self.prod("Internet Connectivity")["id"], "latency_spikes", 0)
        engine.run_rules(acc["id"])
        self.assertNotIn("sdwan", self._recs("Mukuba Retail Holdings"))

    def test_usage_ingestion_alert_and_trend(self):
        acc = self.acc("Chilenje Health Network")
        res = engine.record_usage(acc["id"], self.prod("Cloud Compute")["id"], "storage_tb", 90, 100)
        self.assertTrue(res["alerted"])
        self.assertGreaterEqual(query_one("SELECT COUNT(*) AS n FROM notifications WHERE title LIKE 'Capacity alert%' AND user_id=?", (acc["owner_id"],))["n"], 1)
        self.assertFalse(engine.record_usage(acc["id"], self.prod("Cloud Compute")["id"], "storage_tb", 91, 100)["alerted"])   # deduped same day
        z = {u["metric"]: u for u in engine.usage_summary(self.acc("Zambezi Telecom Group")["id"])}
        self.assertEqual(z["rack_utilization_pct"]["status"], "threshold")
        self.assertEqual(z["rack_utilization_pct"]["trend"], "rising")
        self.assertEqual(z["rack_utilization_pct"]["value"], 87)                  # newest reading, not oldest

    def test_convert_to_opportunity_and_track_roi(self):
        c = self.login("am")
        rec = query_one("SELECT * FROM recommendations WHERE status='suggested' AND rule_key='draas' LIMIT 1")
        r = c.post(f"/crosssell/recommendations/{rec['id']}/convert")
        self.assertEqual(r.status_code, 302)
        rec = query_one("SELECT * FROM recommendations WHERE id=?", (rec["id"],))
        self.assertEqual(rec["status"], "converted")
        self.assertIsNotNone(rec["opportunity_id"])
        base = engine.roi_summary()
        pipe.update_opportunity_stage(rec["opportunity_id"], "closed_won", changed_by=self.uid("am"))
        roi = engine.roi_summary()
        self.assertEqual(roi["won_deals"], base["won_deals"] + 1)
        self.assertGreater(roi["expansion_revenue"], base["expansion_revenue"])

    def test_noc_can_record_usage_but_not_convert(self):
        acc = self.acc("Chilenje Health Network")
        c = self.as_user("noc")
        r = c.post(f"/crosssell/account/{acc['id']}/usage", data={"product_id": self.prod("Cloud Compute")["id"], "metric_name": "cpu_peak_pct", "value": 60})
        self.assertEqual(r.status_code, 302)
        rec = query_one("SELECT id FROM recommendations WHERE status='suggested' LIMIT 1")
        self.assertEqual(c.post(f"/crosssell/recommendations/{rec['id']}/convert").status_code, 403)
