"""Seed demo data into whichever database is configured (SQLite locally, Postgres/Supabase in prod).

    python db/seed.py            # seeds an empty database (no-op if data already exists)

Runs through the app's own DB layer, so it behaves identically on both backends, and finishes by
running the scheduled-jobs pass so health scores, status flags, cross-sell recommendations,
strategic scores and renewal alerts are all populated.

Demo logins — password set by DEMO_PASSWORD env var (default: nexus123)
    admin@infratel.test    (admin)             manager@infratel.test (sales manager)
    am@infratel.test       (account manager)   am2@infratel.test     (account manager)
    rep@infratel.test      (sales rep)         noc@infratel.test     (NOC liaison)
    exec@infratel.test     (executive sponsor)
"""
import json
import os
import random
import sys
import uuid
from datetime import datetime, timedelta, timezone

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from werkzeug.security import generate_password_hash  # noqa: E402

from app import create_app  # noqa: E402
from app.db import execute, query_all, query_one, transaction  # noqa: E402

rng = random.Random(2026)
NOW = datetime.now(timezone.utc).replace(microsecond=0)


def uid():
    return str(uuid.uuid4())


def ts(days_ago=0, hour=10, minute=0):
    d = NOW - timedelta(days=days_ago)
    return d.replace(hour=hour, minute=minute, second=0).strftime("%Y-%m-%d %H:%M:%S")


def day(offset=0):
    return (NOW + timedelta(days=offset)).strftime("%Y-%m-%d")


VERTICALS = ["Telecommunications", "Mining", "Banking & Fintech", "Government & Public Sector", "Retail & FMCG", "Healthcare"]
PRODUCTS = [  # name, category, list price / month
    ("Colocation", "Infrastructure", 4200), ("Cloud Compute", "Cloud", 3100), ("Internet Connectivity", "Network", 2400),
    ("Managed Backup", "Cloud", 900), ("Disaster Recovery (DRaaS)", "Cloud", 3600), ("SD-WAN", "Network", 2100),
    ("Infrastructure Scale-Up / Cloud Burst", "Cloud", 5200), ("Dedicated Compute Tier", "Cloud", 4300),
    ("Multi-site Redundancy", "Infrastructure", 5800)]
USERS = [("admin@infratel.test", "Admin User", "admin"), ("manager@infratel.test", "Mwansa Banda", "sales_manager"),
         ("am@infratel.test", "Chanda Mulenga", "account_manager"), ("am2@infratel.test", "Thandiwe Phiri", "account_manager"),
         ("rep@infratel.test", "Kabwe Zulu", "sales_rep"), ("noc@infratel.test", "Natasha Tembo", "noc_liaison"),
         ("exec@infratel.test", "Dr. Lombe Chisanga", "executive")]

# company, vertical, tier, region, ARR, owner(am|am2), parent(company|None), services[(product, monthly)]
ACCOUNTS = [
    ("Zambezi Telecom Group", "Telecommunications", "key", "Lusaka", 1_450_000, "am", None,
     [("Colocation", 62000), ("Internet Connectivity", 38000), ("Cloud Compute", 21000)]),
    ("Zambezi Mobile Money", "Telecommunications", "strategic", "Lusaka", 0, "am", "Zambezi Telecom Group", []),
    ("Zambezi Towers Ltd", "Telecommunications", "standard", "Ndola", 180_000, "am", "Zambezi Telecom Group", [("Internet Connectivity", 15000)]),
    ("Copperbelt Minerals Group", "Mining", "key", "Kitwe", 1_120_000, "am2", None,
     [("Colocation", 48000), ("Internet Connectivity", 26000), ("Managed Backup", 8000), ("Cloud Compute", 11000)]),
    ("CMG Solwezi Operations", "Mining", "strategic", "Solwezi", 0, "am2", "Copperbelt Minerals Group", []),
    ("Kalumbila Resources", "Mining", "strategic", "Solwezi", 540_000, "am2", None, [("Internet Connectivity", 22000), ("Colocation", 23000)]),
    ("Lusaka Commercial Bank", "Banking & Fintech", "key", "Lusaka", 1_260_000, "am", None,
     [("Colocation", 54000), ("Cloud Compute", 36000), ("Internet Connectivity", 15000)]),
    ("LCB Capital Markets", "Banking & Fintech", "standard", "Lusaka", 0, "am", "Lusaka Commercial Bank", []),
    ("Pay-Zed Fintech", "Banking & Fintech", "strategic", "Lusaka", 410_000, "am2", None,
     [("Cloud Compute", 24000), ("Managed Backup", 5000), ("Disaster Recovery (DRaaS)", 5200)]),
    ("Ministry of Digital Transformation (Demo)", "Government & Public Sector", "key", "Lusaka", 980_000, "am", None,
     [("Colocation", 41000), ("Internet Connectivity", 24000), ("Cloud Compute", 16000), ("Managed Backup", 4000)]),
    ("National Revenue Portal Authority (Demo)", "Government & Public Sector", "strategic", "Lusaka", 360_000, "am2", None,
     [("Cloud Compute", 20000), ("Disaster Recovery (DRaaS)", 10000)]),
    ("Mukuba Retail Holdings", "Retail & FMCG", "strategic", "Kitwe", 330_000, "am2", None,
     [("Internet Connectivity", 19000), ("Cloud Compute", 8500)]),
    ("Freshmart Stores", "Retail & FMCG", "standard", "Livingstone", 96_000, "am", None, [("Internet Connectivity", 8000)]),
    ("Chilenje Health Network", "Healthcare", "strategic", "Lusaka", 275_000, "am", None, [("Cloud Compute", 14000), ("Managed Backup", 3500), ("Internet Connectivity", 5500)]),
    ("Kasama Regional Hospital Trust", "Healthcare", "standard", "Kasama", 64_000, "am2", None, [("Internet Connectivity", 5300)]),
    ("Eastern Agro Cooperative", "Retail & FMCG", "standard", "Chipata", 0, "am2", None, []),
]

# company -> [(name, title, role, seniority, sentiment, reports_to_name|None, phone)]
CONTACTS = {
    "Zambezi Telecom Group": [("Bupe Kalaba", "Chief Executive Officer", "economic_buyer", "c_suite", "positive", None, "+260 977 100 201"),
                              ("Misozi Daka", "Chief Technology Officer", "technical_evaluator", "c_suite", "positive", "Bupe Kalaba", "+260 977 100 202"),
                              ("Joe Sakala", "Head of Infrastructure", "champion", "director", "positive", "Misozi Daka", "+260 977 100 203"),
                              ("Ruth Mbewe", "Network Operations Manager", "influencer", "manager", "neutral", "Joe Sakala", "+260 977 100 204")],
    "Copperbelt Minerals Group": [("Alick Mwamba", "Group CFO", "economic_buyer", "c_suite", "neutral", None, "+260 966 200 301"),
                                  ("Esther Chola", "IT Director", "technical_evaluator", "director", "positive", "Alick Mwamba", "+260 966 200 302"),
                                  ("Mark Simwanza", "Plant Systems Lead", "influencer", "manager", "neutral", "Esther Chola", "+260 966 200 303"),
                                  ("Peter Njovu", "Procurement Manager", "blocker", "manager", "negative", "Alick Mwamba", "+260 966 200 304")],
    "Kalumbila Resources": [("Grace Lungu", "Managing Director", "economic_buyer", "c_suite", "neutral", None, "+260 955 300 401"),
                            ("Victor Phiri", "IT Manager", "technical_evaluator", "manager", "positive", "Grace Lungu", "+260 955 300 402")],
    "Lusaka Commercial Bank": [("Dr. Namwali Sichone", "Chief Information Officer", "economic_buyer", "c_suite", "positive", None, "+260 977 400 501"),
                               ("Brian Chisenga", "Head of Core Banking Infrastructure", "technical_evaluator", "director", "positive", "Dr. Namwali Sichone", "+260 977 400 502"),
                               ("Patricia Kunda", "Head of Digital Channels", "champion", "director", "positive", "Dr. Namwali Sichone", "+260 977 400 503"),
                               ("Henry Musonda", "Risk & Compliance Officer", "influencer", "manager", "neutral", "Dr. Namwali Sichone", "+260 977 400 504")],
    "Pay-Zed Fintech": [("Tendai Moyo", "Founder & CEO", "economic_buyer", "c_suite", "positive", None, "+260 966 500 601"),
                        ("Yande Lungu", "Head of Engineering", "champion", "director", "positive", "Tendai Moyo", "+260 966 500 602")],
    "Ministry of Digital Transformation (Demo)": [("Permanent Secretary (Demo)", "Permanent Secretary", "economic_buyer", "c_suite", "neutral", None, "+260 211 600 701"),
                                                  ("Director ICT (Demo)", "Director — ICT Infrastructure", "technical_evaluator", "director", "positive", "Permanent Secretary (Demo)", "+260 211 600 702"),
                                                  ("Chief Procurement Officer (Demo)", "Chief Procurement Officer", "influencer", "director", "neutral", "Permanent Secretary (Demo)", "+260 211 600 703")],
    "National Revenue Portal Authority (Demo)": [("Commissioner (Demo)", "Commissioner General", "economic_buyer", "c_suite", "neutral", None, "+260 211 610 801"),
                                                 ("Head of Systems (Demo)", "Head of Systems", "technical_evaluator", "director", "positive", "Commissioner (Demo)", "+260 211 610 802")],
    "Mukuba Retail Holdings": [("Sarah Banda", "Chief Operating Officer", "economic_buyer", "c_suite", "neutral", None, "+260 955 700 901"),
                               ("Dennis Kapambwe", "IT Manager", "champion", "manager", "positive", "Sarah Banda", "+260 955 700 902")],
    "Freshmart Stores": [("Lilian Zimba", "Owner / Director", "economic_buyer", "c_suite", "neutral", None, "+260 977 800 111")],
    "Chilenje Health Network": [("Dr. Chikondi Mwale", "Chief Executive", "economic_buyer", "c_suite", "negative", None, "+260 966 900 211"),
                                (("Moses Tembo"), "IT Lead", "champion", "manager", "neutral", "Dr. Chikondi Mwale", "+260 966 900 212")],
    "Kasama Regional Hospital Trust": [("Rev. Joseph Mulenga", "Trust Administrator", "economic_buyer", "director", "neutral", None, "+260 955 910 311")],
}

# usage series: (company, product, metric, [oldest..newest], capacity)
USAGE = [
    ("Zambezi Telecom Group", "Colocation", "rack_utilization_pct", [66, 71, 74, 79, 83, 87], None),
    ("Zambezi Telecom Group", "Internet Connectivity", "bandwidth_mbps", [610, 650, 700, 760, 820, 870], 1000),
    ("Lusaka Commercial Bank", "Cloud Compute", "cpu_peak_pct", [72, 84, 88, 91, 90, 93], None),
    ("Lusaka Commercial Bank", "Colocation", "rack_utilization_pct", [58, 60, 61, 63, 62, 64], None),
    ("Mukuba Retail Holdings", "Internet Connectivity", "latency_spikes", [0, 1, 2, 4, 5, 6], None),
    ("Copperbelt Minerals Group", "Colocation", "rack_utilization_pct", [55, 58, 62, 64, 67, 69], None),
    ("Copperbelt Minerals Group", "Colocation", "regions_active", [1, 1, 2, 2, 3, 3], None),
    ("Ministry of Digital Transformation (Demo)", "Colocation", "rack_utilization_pct", [70, 72, 75, 78, 80, 82], None),
    ("Pay-Zed Fintech", "Cloud Compute", "cpu_peak_pct", [55, 60, 63, 66, 70, 71], None),
    ("Chilenje Health Network", "Cloud Compute", "cpu_peak_pct", [48, 50, 52, 51, 55, 54], None),
]

# (company, product|None, name, stage, amount, expected_close_offset, last_activity_days_ago, created_days_ago, owner)
OPEN_OPPS = [
    ("Zambezi Telecom Group", "Infrastructure Scale-Up / Cloud Burst", "Zambezi — Lusaka DC2 expansion", "negotiation", 420_000, 40, 3, 70, "am"),
    ("Copperbelt Minerals Group", "Disaster Recovery (DRaaS)", "CMG — Disaster recovery for plant systems", "proposal", 190_000, 55, 5, 60, "am2"),
    ("Kalumbila Resources", "Cloud Compute", "Kalumbila — Cloud migration", "proposal", 260_000, 75, 34, 95, "am2"),
    ("Lusaka Commercial Bank", "Dedicated Compute Tier", "LCB — Dedicated core-banking compute", "contract_review", 340_000, 18, 2, 80, "am"),
    ("Pay-Zed Fintech", "SD-WAN", "Pay-Zed — SD-WAN for agent network", "discovery", 85_000, 90, 21, 45, "am2"),
    ("Ministry of Digital Transformation (Demo)", "Managed Backup", "MoDT — Government backup service", "discovery", 120_000, 100, 9, 40, "am"),
    ("Mukuba Retail Holdings", "SD-WAN", "Mukuba — Store network optimisation", "qualification", 70_000, 110, 41, 52, "am2"),
    ("Freshmart Stores", "Cloud Compute", "Freshmart — Cloud POS hosting", "qualification", 36_000, 120, 6, 15, "am"),
    ("Chilenje Health Network", "Disaster Recovery (DRaaS)", "Chilenje — DR for patient records", "proposal", 110_000, 60, 30, 70, "am"),
    ("Eastern Agro Cooperative", "Internet Connectivity", "Eastern Agro — First connectivity deal", "qualification", 48_000, 85, 4, 12, "am2"),
    ("National Revenue Portal Authority (Demo)", "Dedicated Compute Tier", "NRPA — Dedicated compute for portal", "negotiation", 230_000, 45, 7, 66, "am2"),
]
# closed deals for win-rate / cycle / forecast history: (company, product, name, won?, amount, closed_days_ago, cycle_days)
CLOSED_OPPS = [
    ("Zambezi Telecom Group", "Cloud Compute", "Zambezi — Cloud compute rollout", True, 252_000, 150, 85),
    ("Lusaka Commercial Bank", "Cloud Compute", "LCB — Cloud compute for digital channels", True, 432_000, 140, 100),
    ("Copperbelt Minerals Group", "Managed Backup", "CMG — Managed backup", True, 96_000, 120, 60),
    ("Pay-Zed Fintech", "Disaster Recovery (DRaaS)", "Pay-Zed — DRaaS", True, 62_400, 95, 55),
    ("National Revenue Portal Authority (Demo)", "Disaster Recovery (DRaaS)", "NRPA — DRaaS", True, 120_000, 80, 75),
    ("Ministry of Digital Transformation (Demo)", "Cloud Compute", "MoDT — Government cloud", True, 192_000, 62, 90),
    ("Mukuba Retail Holdings", "Cloud Compute", "Mukuba — Retail cloud hosting", True, 102_000, 40, 50),
    ("Zambezi Towers Ltd", "Internet Connectivity", "Zambezi Towers — Backhaul", True, 180_000, 25, 65),
    ("Kasama Regional Hospital Trust", "Cloud Compute", "Kasama — Hospital cloud pilot", False, 60_000, 110, 45),
    ("Freshmart Stores", "SD-WAN", "Freshmart — SD-WAN", False, 40_000, 70, 30),
    ("Kalumbila Resources", "Disaster Recovery (DRaaS)", "Kalumbila — DRaaS", False, 150_000, 50, 80),
    ("Chilenje Health Network", "SD-WAN", "Chilenje — SD-WAN", False, 55_000, 30, 40),
]


def main():
    app = create_app()
    with app.app_context():
        if query_one("SELECT COUNT(*) AS n FROM users")["n"]:
            print("Database already has data — nothing to seed.")
            return
        print("Seeding Nexus 360 demo data …")
        with transaction():
            ids = seed_core()
            seed_pipeline(ids)
            seed_engagement(ids)
            seed_contracts(ids)
            seed_platform(ids)
        from app import jobs
        res = jobs.run_all(trigger="seed")
        seed_history(ids)
        print("Scheduled jobs:", json.dumps({k: v for k, v in res.items()}, default=str)[:400])
        print(f"Done. Log in as any demo user with password '{os.environ.get('DEMO_PASSWORD','nexus123')}' (set via DEMO_PASSWORD in .env).")


def seed_core():
    demo_pw = os.environ.get("DEMO_PASSWORD", "nexus123")
    pw = generate_password_hash(demo_pw)
    ids = {"user": {}, "vert": {}, "prod": {}, "acc": {}, "contact": {}}
    for email, name, role in USERS:
        u = uid(); ids["user"][email.split("@")[0]] = u
        execute("INSERT INTO users (id, email, password_hash, full_name, role) VALUES (?,?,?,?,?)", (u, email, pw, name, role))
    for v in VERTICALS:
        ids["vert"][v] = execute("INSERT INTO verticals (name) VALUES (?) RETURNING id", (v,))["id"]
    for n, c, p in PRODUCTS:
        ids["prod"][n] = execute("INSERT INTO products (name, category, list_price) VALUES (?,?,?) RETURNING id", (n, c, p))["id"]
    # accounts (parents first)
    for pass_ in (0, 1):
        for name, vert, tier, region, arr, owner, parent, services in ACCOUNTS:
            if (parent is None) != (pass_ == 0):
                continue
            a = uid(); ids["acc"][name] = a
            execute("""INSERT INTO accounts (id, company_name, vertical_id, parent_account_id, tier, region, country, contracted_revenue,
                                             annual_revenue, owner_id, data_class, created_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (a, name, ids["vert"][vert], ids["acc"].get(parent), tier, region, "Zambia", arr, arr * rng.randint(6, 14) if arr else None,
                     ids["user"][owner], "commercially_sensitive" if tier == "key" else "internal", ts(rng.randint(300, 700))))
            for prod, monthly in services:
                execute("INSERT INTO account_services (id, account_id, product_id, monthly_value, started_on, is_active) VALUES (?,?,?,?,?,?)",
                        (uid(), a, ids["prod"][prod], monthly, day(-rng.randint(120, 600)), True))
    for company, rows in CONTACTS.items():
        if company not in ids["acc"]:
            continue
        for name, title, role, sen, sent, boss, phone in rows:
            c = uid(); ids["contact"][(company, name)] = c
            ids["contact"][name] = c
            first = name.split(" ")[0].lower().replace(".", "")
            execute("""INSERT INTO contacts (id, account_id, reports_to_id, full_name, job_title, email, phone, decision_role, seniority, sentiment, last_interaction_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    (c, ids["acc"][company], ids["contact"].get((company, boss)) if boss else None, name, title,
                     f"{first}.{name.split(' ')[-1].lower().replace('.', '')}@{company.split(' ')[0].lower().replace('(', '').replace(')', '')}.example",
                     phone, role, sen, sent, ts(rng.randint(5, 80))))
    for company, prod, metric, series, cap in USAGE:
        for i, v in enumerate(series):
            execute("INSERT INTO usage_metrics (account_id, product_id, metric_name, value, capacity, recorded_at) VALUES (?,?,?,?,?,?)",
                    (ids["acc"][company], ids["prod"][prod], metric, v, cap, ts((len(series) - 1 - i) * 30 + 2)))
    return ids


def seed_pipeline(ids):
    leads = [("Mansa Sugar Estates", "Collins Mumba", "collins@mansasugar.example", "+260 977 123 400", "Retail & FMCG", "referral", "qualified"),
             ("Livingstone Lodges Group", "Hope Siame", "hope@lodges.example", "+260 966 222 210", "Retail & FMCG", "event", "contacted"),
             ("Zam-Air Logistics", "Fred Kasonde", "fred@zamair.example", None, "Telecommunications", "cold_outreach", "new"),
             ("Solwezi Copper Haulage", "Doreen Kaluba", None, "+260 955 330 330", "Mining", "inbound", "new"),
             ("Ndola Medical Centre", "Dr. Bwalya", "bwalya@ndolamed.example", "+260 977 441 120", "Healthcare", "partner", "qualified"),
             ("Kitwe Savings & Credit", "Agnes Chilufya", "agnes@kitwesc.example", "+260 966 555 780", "Banking & Fintech", "website", "contacted")]
    from app.modules.pipeline import service as pipe
    for company, cn, em, ph, vert, src, st in leads:
        lead = pipe.create_lead({"company_name": company, "contact_name": cn, "contact_email": em, "contact_phone": ph,
                                 "vertical_id": ids["vert"][vert], "source": src, "notes": "Seed lead"}, ids["user"]["rep"])
        if st != "new":
            execute("UPDATE leads SET status = ? WHERE id = ?", (st, lead["id"]))
    ids["opp"] = {}
    for company, prod, name, stage, amount, close_off, last_act, created, owner in OPEN_OPPS:
        o = uid(); ids["opp"][name] = o
        execute("""INSERT INTO opportunities (id, account_id, product_id, name, stage, maturity, maturity_score, win_probability, amount,
                       expected_close, owner_id, last_activity_at, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (o, ids["acc"][company], ids["prod"][prod], name, stage, "bronze", pipe.STAGE_BASE_SCORE[stage], 15, amount,
                 day(close_off), ids["user"][owner], ts(last_act), ts(created)))
        execute("""INSERT INTO opportunity_history (opportunity_id, from_stage, to_stage, from_maturity, to_maturity, reason, changed_by, changed_at)
                   VALUES (?,?,?,?,?,?,?,?)""", (o, None, "qualification", None, "bronze", "created", ids["user"][owner], ts(created)))
    for company, prod, name, won, amount, closed_ago, cycle in CLOSED_OPPS:
        o = uid(); ids["opp"][name] = o
        stage = "closed_won" if won else "closed_lost"
        execute("""INSERT INTO opportunities (id, account_id, product_id, name, stage, maturity, maturity_score, win_probability, amount,
                       expected_close, owner_id, lost_reason, last_activity_at, closed_at, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (o, ids["acc"][company], ids["prod"][prod], name, stage, "platinum" if won else "bronze", 100 if won else 0, 100 if won else 0, amount,
                 day(-closed_ago), ids["user"]["am"], None if won else "Budget deferred / competitor", ts(closed_ago), ts(closed_ago), ts(closed_ago + cycle)))
        execute("""INSERT INTO opportunity_history (opportunity_id, from_stage, to_stage, from_maturity, to_maturity, reason, changed_by, changed_at)
                   VALUES (?,?,?,?,?,?,?,?)""", (o, "negotiation", stage, "gold", "platinum" if won else "bronze", "closed", ids["user"]["am"], ts(closed_ago)))
    # cross-sell learning evidence: wins that came from recommendations; a few dismissals
    prods = ids["prod"]
    for name, rule, prod in (("Pay-Zed — DRaaS", "draas", "Disaster Recovery (DRaaS)"), ("NRPA — DRaaS", "draas", "Disaster Recovery (DRaaS)")):
        co = [c for c, p, n, *_ in CLOSED_OPPS if n == name][0]
        execute("""INSERT INTO recommendations (id, account_id, product_id, probability, revenue_impact, confidence, opportunity_id, rule_key, signals, status, actioned_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""", (uid(), ids["acc"][co], prods[prod], 74, 95000, 40, ids["opp"][name], rule,
                                                         json.dumps(["Historic recommendation — converted"]), "converted", ts(100)))
    for co, prod, rule in (("Freshmart Stores", "SD-WAN", "sdwan"), ("Kasama Regional Hospital Trust", "SD-WAN", "sdwan")):
        execute("""INSERT INTO recommendations (id, account_id, product_id, probability, revenue_impact, confidence, rule_key, signals, status, actioned_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""", (uid(), ids["acc"][co], prods[prod], 50, 60000, 40, rule, json.dumps(["Historic recommendation — dismissed"]), "dismissed", ts(80)))
    # white space
    for co, desc, val in (("Copperbelt Minerals Group", "CMG Solwezi Operations has no Infratel connectivity or cloud services", 260000),
                          ("Zambezi Telecom Group", "Zambezi Mobile Money platform not hosted with Infratel (competitor-hosted)", 340000)):
        execute("INSERT INTO white_space (id, account_id, description, est_value, status) VALUES (?,?,?,?,?)", (uid(), ids["acc"][co], desc, val, "open"))


def seed_engagement(ids):
    from app.modules.journey import service as journey
    me = ids["user"]["am"]
    def ev(co, opp, typ, title, days_ago, attendees, notes=None, qualifying=True, impact=None, status="completed", tour=None, fac="am"):
        e = uid()
        d = ts(days_ago, 10) if days_ago >= 0 else ts(days_ago, 14)
        execute("""INSERT INTO engagement_events (id, account_id, opportunity_id, type, title, tour_type, event_date, facilitator_id, outcome_notes,
                       follow_up_actions, is_qualifying, maturity_impact, status, completed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (e, ids["acc"][co], ids["opp"].get(opp), typ, title, tour, d, ids["user"][fac], notes, "Share summary and proposal timeline" if notes else None,
                 qualifying, impact if impact is not None else journey.ENGAGEMENT_DEFAULTS[typ][1], status, d if status == "completed" else None))
        for a in attendees:
            execute("INSERT INTO engagement_attendees (event_id, contact_id) VALUES (?,?)", (e, ids["contact"][(co, a)]))
        return e
    ev("Zambezi Telecom Group", "Zambezi — Lusaka DC2 expansion", "dc_tour", "C-suite data centre tour — Lusaka DC1", 34, ["Bupe Kalaba", "Misozi Daka"], "CEO impressed by power resilience; asked for DC2 capacity plan", tour="Data Centre Tour")
    ev("Zambezi Telecom Group", "Zambezi — Lusaka DC2 expansion", "solution_demo", "Cloud burst demonstration", 21, ["Misozi Daka", "Joe Sakala"], "Technical team validated burst model", tour="Cloud Burst Demo")
    ev("Copperbelt Minerals Group", "CMG — Disaster recovery for plant systems", "dc_tour", "Mining IT leadership DC tour", 28, ["Esther Chola", "Mark Simwanza"], "Interested in DR for SCADA historians", tour="Disaster Recovery Tour")
    ev("Copperbelt Minerals Group", "CMG — Disaster recovery for plant systems", "solution_demo", "DRaaS failover demo", 12, ["Esther Chola"], "Failover test impressed IT; procurement still sceptical", tour="DR Demo", fac="am2")
    ev("Lusaka Commercial Bank", "LCB — Dedicated core-banking compute", "executive_briefing", "CIO executive briefing", 26, ["Dr. Namwali Sichone", "Brian Chisenga"], "Board approval path agreed")
    ev("Lusaka Commercial Bank", "LCB — Dedicated core-banking compute", "solution_demo", "Dedicated compute performance demo", 15, ["Brian Chisenga", "Patricia Kunda", "Henry Musonda"], "Compliance requirements captured", tour="Compute Demo")
    ev("Ministry of Digital Transformation (Demo)", "MoDT — Government backup service", "dc_tour", "Director ICT site visit", 18, ["Director ICT (Demo)"], "Requested government compliance pack", tour="Data Centre Tour")
    ev("National Revenue Portal Authority (Demo)", "NRPA — Dedicated compute for portal", "meeting", "Commercial negotiation meeting", 8, ["Commissioner (Demo)", "Head of Systems (Demo)"], "Pricing discussion", qualifying=False, impact=8)
    ev("Pay-Zed Fintech", None, "event", "Fintech Zambia summit stand", 45, ["Tendai Moyo"], "Intro conversation", qualifying=True)
    ev("Kalumbila Resources", "Kalumbila — Cloud migration", "call", "Discovery call", 38, ["Victor Phiri"], "Awaiting budget cycle", qualifying=False)
    ev("Mukuba Retail Holdings", None, "meeting", "QBR — latency complaints", 20, ["Sarah Banda", "Dennis Kapambwe"], "Store latency incidents raised", qualifying=False)
    # upcoming + one overdue-for-outcome (post-event prompt)
    ev("Pay-Zed Fintech", "Pay-Zed — SD-WAN for agent network", "solution_demo", "SD-WAN agent network demo", -6, ["Yande Lungu"], status="scheduled", tour="SD-WAN Demo", fac="am2")
    ev("Zambezi Telecom Group", "Zambezi — Lusaka DC2 expansion", "executive_briefing", "DC2 commercial briefing", -12, ["Bupe Kalaba"], status="scheduled")
    past = ev("Chilenje Health Network", "Chilenje — DR for patient records", "dc_tour", "Hospital board DC tour", 2, [], status="scheduled", tour="Data Centre Tour")
    execute("UPDATE engagement_events SET status='scheduled', completed_at=NULL WHERE id = ?", (past,))
    # recompute maturity from the logged engagements (no dormancy applied here — the jobs run applies it)
    from app.modules.pipeline import service as pipe
    for name, oid in ids["opp"].items():
        o = query_one("SELECT stage FROM opportunities WHERE id = ?", (oid,))
        if o["stage"] not in ("closed_won", "closed_lost"):
            pipe.recalculate_maturity(oid, reason="seed", touch_activity=False, record_history=False)
    # tasks
    for title, co, who, due_off, status, kind in (
            ("Send DC2 capacity plan to Zambezi CEO", "Zambezi Telecom Group", "am", 2, "open", "engagement"),
            ("Resolve procurement objections — CMG DR", "Copperbelt Minerals Group", "am2", -3, "open", "engagement"),
            ("Prepare Chilenje executive stakeholder plan", "Chilenje Health Network", "am", -6, "open", "manual"),
            ("Refresh Mukuba SD-WAN business case", "Mukuba Retail Holdings", "am2", 5, "open", "manual")):
        execute("""INSERT INTO tasks (id, title, description, assigned_to, account_id, due_at, sla_hours, status, kind) VALUES (?,?,?,?,?,?,?,?,?)""",
                (uid(), title, "Seeded action", ids["user"][who], ids["acc"][co], ts(-due_off, 17), 48, status, kind))


def seed_contracts(ids):
    from app.modules.contracts import service as cs
    cs.ensure_default_templates()
    tpl = {r["type"]: r["id"] for r in query_all("SELECT id, type FROM contract_templates")}
    am = ids["user"]["am"]

    def make(co, title, typ, status, eff_off, exp_off, value, opp=None, auto=False, discount=None, renewed_from=None):
        cid = cs.create_contract({"account_id": ids["acc"][co], "title": title, "type": typ, "template_id": tpl[typ],
                                  "effective_date": day(eff_off), "expiry_date": day(exp_off), "annual_value": value,
                                  "opportunity_id": ids["opp"].get(opp), "auto_renew": auto, "discount_pct": discount,
                                  "renewed_from_id": renewed_from}, am)
        execute("UPDATE contracts SET status = ?, owner_id = ? WHERE id = ?", (status, ids["user"]["am"], cid))
        if status == "active":
            cs.ensure_alert_rows(cid)
        return cid
    zam = make("Zambezi Telecom Group", "Master Service Agreement — Colocation & Connectivity", "msa", "active", -700, 25, 1_450_000)
    lcb = make("Lusaka Commercial Bank", "Master Service Agreement — Core Banking Hosting", "msa", "active", -330, 70, 1_260_000, discount=6)
    execute("UPDATE contracts SET discount_approved = ? WHERE id = ?", (True, lcb))
    cmg = make("Copperbelt Minerals Group", "Service Level Agreement — Mining Operations", "sla", "active", -225, 140, 1_120_000)
    make("Ministry of Digital Transformation (Demo)", "Government Hosting Agreement", "msa", "active", -500, 220, 980_000)
    make("Pay-Zed Fintech", "MSA — Cloud & DR", "msa", "active", -150, 215, 410_000, auto=True)
    make("Chilenje Health Network", "Hospital Network Services Agreement", "msa", "active", -355, 10, 275_000)
    exp = make("Freshmart Stores", "Retail Connectivity Agreement", "msa", "active", -400, -5, 96_000)
    make("Kalumbila Resources", "Connectivity & Colocation MSA", "msa", "active", -300, 60, 540_000)
    old = make("Mukuba Retail Holdings", "Retail Hosting Agreement (2024)", "msa", "renewed", -730, -10, 330_000)
    make("Mukuba Retail Holdings", "Retail Hosting Agreement (2025 renewal)", "msa", "active", -9, 356, 330_000, renewed_from=old)
    make("Zambezi Telecom Group", "NDA — DC2 expansion discussions", "nda", "active", -40, 325, None)
    # renewal in progress (draft successor to the Zambezi MSA)
    cs.start_renewal(zam, am)
    # contract mid-signature: sequential signers
    pend = make("Lusaka Commercial Bank", "Addendum — Dedicated Compute Tier", "addendum", "draft", 0, 365, 340_000, opp="LCB — Dedicated core-banking compute")
    s1 = cs.add_signatory(pend, "Dr. Namwali Sichone", "namwali@lusaka.example", 1, ids["contact"][("Lusaka Commercial Bank", "Dr. Namwali Sichone")])
    cs.add_signatory(pend, "Brian Chisenga", "brian@lusaka.example", 2, ids["contact"][("Lusaka Commercial Bank", "Brian Chisenga")])
    cs.add_signatory(pend, "Mwansa Banda (Infratel)", "manager@infratel.test", 3, None, ids["user"]["manager"])
    cs.set_status(pend, "in_review", am)
    cs.set_status(pend, "pending_signature", am)
    tok = query_one("SELECT sign_token FROM contract_signatories WHERE id = ?", (s1,))["sign_token"]
    print(f"   Demo e-signature link (signer 1 of 3, sequential): /contracts/sign/{tok}")
    # a drafted contract with an unapproved discount (shows approval gate)
    make("Kalumbila Resources", "Addendum — Cloud Migration", "addendum", "draft", 15, 380, 260_000, discount=12)


def seed_platform(ids):
    for name, ch, subj, body in (
        ("Renewal reminder (email)", "email", "Your Infratel agreement {{contract_number}} renews on {{expiry_date}}",
         "Dear {{contact_name}},\n\nYour agreement {{contract_number}} with Infratel is due for renewal on {{expiry_date}}. I'd like to schedule 30 minutes to review your services and plan ahead.\n\nKind regards,\n{{sender_name}}"),
        ("Data centre tour invitation", "email", "Invitation: tour Infratel's data centre — {{company_name}}",
         "Dear {{contact_name}},\n\nI'd be delighted to host you and your team for a tour of our Lusaka data centre and a short briefing on resilience and disaster recovery.\n\nKind regards,\n{{sender_name}}"),
        ("Meeting confirmation (SMS)", "sms", None, "Hi {{contact_name}}, confirming our Infratel meeting. Reply to reschedule. — {{sender_name}}"),
        ("Contract signature reminder (SMS)", "sms", None, "Hi {{contact_name}}, a contract is awaiting your signature. Please check your email for the secure link. — Infratel")):
        execute("INSERT INTO message_templates (name, channel, subject, body) VALUES (?,?,?,?)", (name, ch, subj, body))
    for ent, days, en in (("communications", 730, False), ("notifications", 180, False), ("sync_logs", 365, False), ("tasks", 365, False)):
        execute("INSERT INTO retention_policies (entity_type, retain_days, is_enabled) VALUES (?,?,?)", (ent, days, en))
    for name, mapping in (("erp", {"contract": {"customer_name": "company_name", "contract_ref": "contract_number", "title": "title", "annual_value": "annual_value",
                                                "currency": "currency", "start_date": "effective_date", "end_date": "expiry_date", "nexus_id": "id"}}),
                          ("espf", {"opportunity": {"account": "company_name", "deal_name": "name", "stage": "stage", "maturity": "maturity", "amount": "amount", "nexus_id": "id"}})):
        execute("INSERT INTO integration_configs (name, base_url, field_mapping, is_enabled) VALUES (?,?,?,?)", (name, None, json.dumps(mapping), True))
    for subj, ch, co, contact in (("Quarterly review follow-up", "email", "Lusaka Commercial Bank", "Patricia Kunda"),
                                  ("Call: latency complaints", "call", "Mukuba Retail Holdings", "Sarah Banda"),
                                  ("DC tour invitation", "email", "Ministry of Digital Transformation (Demo)", "Director ICT (Demo)")):
        execute("""INSERT INTO communications (id, channel, direction, account_id, contact_id, subject, body, user_id, status, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""", (uid(), ch, "outbound", ids["acc"][co], ids["contact"][(co, contact)], subj, "Seeded", ids["user"]["am"], "sent", ts(rng.randint(3, 30))))


def seed_history(ids):
    """Back-fill sector snapshots (growth / decline baseline) and frozen forecasts (variance history)."""
    from app.modules.vsi import service as vsi
    from app.modules.dashboard import service as dash
    from app.settings import set_setting
    factors = {"Telecommunications": 1.06, "Mining": 0.90, "Banking & Fintech": 0.97, "Government & Public Sector": 1.0,
               "Retail & FMCG": 0.93, "Healthcare": 1.03}
    for s in vsi.sector_metrics():
        for months_ago in (3, 2, 1):
            execute("""INSERT INTO sector_snapshots (vertical_id, snapshot_date, revenue, pipeline_value, pipeline_velocity, churn_risk, expansion_potential)
                       VALUES (?,?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
                    (s["id"], day(-30 * months_ago - 3), round(s["revenue"] * (1 + (factors[s["vertical"]] - 1) * (1 - 0.25 * (3 - months_ago))), 2),
                     s["pipeline"] * 0.9, s["velocity"] * 0.9, s["churn_risk"], s["expansion"] * 0.9))
    # frozen forecasts for elapsed months, set near delivered revenue with realistic misses
    start = NOW.date().replace(day=1)
    for i in range(1, 6):
        y, m = divmod(start.year * 12 + start.month - 1 - i, 12)
        month = datetime(y, m + 1, 1).date()
        delivered = query_one("""SELECT COALESCE(SUM(amount),0) AS v FROM opportunities WHERE stage = 'closed_won' AND closed_at >= ? AND closed_at < ?""",
                              (month.isoformat(), (month.replace(day=28) + timedelta(days=4)).replace(day=1).isoformat()))["v"]
        set_setting(f"forecast:{month.strftime('%Y-%m')}", round(float(delivered) * rng.choice([0.8, 0.9, 1.15, 1.3]) + 20000, 2))
    dash.snapshot_forecast()


if __name__ == "__main__":
    main()
