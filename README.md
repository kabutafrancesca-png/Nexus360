# Nexus 360 — Infratel Sales & Customer Platform

A unified CRM and account management system for Infratel's sales team.
Manages customers, pipeline, engagements, contracts, and cross-sell intelligence in one place.

---

## Quick Start (local — no Supabase needed)

```bash
# 1. Clone the repo
git clone https://github.com/kabutafrancesca-png/Nexus360.git
cd Nexus360

# 2. Create and activate virtual environment
python -m venv .venv
.venv\Scripts\Activate.ps1        # Windows PowerShell
# source .venv/bin/activate        # Mac / Linux

# 3. Install dependencies
pip install -r requirements.txt

# 4. Set up your environment file
copy .env.example .env             # Windows
# cp .env.example .env             # Mac / Linux
# Open .env and fill in SECRET_KEY (see instructions inside)

# 5. Create the local database and seed demo data
python db/init_local.py

# 6. Run the app
python run.py
```

App runs at **http://127.0.0.1:5000**

Demo logins (password for all: `nexus123`):

| Email | Role |
|---|---|
| admin@infratel.test | Admin |
| manager@infratel.test | Sales Manager (approves discounts, sees pricing) |
| am@infratel.test, am2@infratel.test | Account Managers |
| rep@infratel.test | Sales Rep (pricing hidden) |
| noc@infratel.test | NOC Liaison (usage ingestion; pricing & PII hidden) |
| exec@infratel.test | Executive Sponsor (read-only; receives 30-day renewal escalations) |

**Compare roles:** open *Contracts → NX-2026-0001* as `manager` and as `rep` — the same record, with field-level access control applied.

**Run the tests:** `python -m unittest discover -s tests -t .` (88 tests, ~7 s, builds its own temp database).
**Scheduled jobs:** run automatically while the app is in use; or `flask --app run jobs-run` from cron. Admin → *Settings & Jobs* shows the last run.

---

## Project Structure

```
Nexus360/
  app/
    modules/          ← one folder per module (each person owns theirs)
      auth/           ← Person 1   login, users, RBAC decorators
      dashboard/      ← Person 1   KPIs, funnel, forecast-vs-delivered variance, CSV / PDF exports
      cims/           ← Person 2   single customer view, health score + status flags, contact hierarchy
      pipeline/       ← Person 3   leads, kanban, Opportunity Maturity Model (service.py)
      journey/        ← Person 3   tours/demos, qualifying triggers, next-best-action, .ics calendar
      vsi/            ← Person 4   sector heatmap, strategic scoring, ABM map, buying-committee graph
      crosssell/      ← Person 4   usage analytics, probability model, ranking, ROI tracking
      contracts/      ← Person 5   templates → versions → PDF → e-signature → renewals
      integrations/   ← Person 5   email / SMS / CTI, ERP + eSPF bridge, API keys
      api/            ← Person 5   REST /api/v1 (JWT + API keys), OpenAPI at /api/docs
      admin/                       audit-log viewer, data retention, settings, job runner
    static/           ← CSS, JS, images
    templates/        ← HTML templates (Jinja2)
    db.py             ← database helper (query_all, query_one, execute, transaction)
    utils.py          ← audit(), api_ok(), portable date helpers
    permissions.py    ← capability-based RBAC + field-level masking (money(), pii(), redact())
    apiauth.py        ← JWT (stdlib HS256) + API-key authentication
    jobs.py           ← scheduled jobs (renewal alerts, dormancy, health, cross-sell, retention …)
    pdf.py            ← dependency-free PDF writer (contracts, executive summary)
  db/
    schema.sql        ← Postgres/Supabase schema (source of truth)
    schema_sqlite.sql ← SQLite schema (local dev fallback)
    migrations/       ← 001_proposal_alignment.sql — for an EXISTING Supabase database
    seed.py           ← demo data (deterministic; runs the scheduled jobs afterwards)
    init_local.py     ← one-command local DB setup
  docs/               ← PROPOSAL_COMPLIANCE.md (requirement → code map), HOW_IT_WORKS.md, TASKS.md, WORKFLOW.md
  tests/              ← 88 tests: portability, RBAC, maturity model, triggers, VSI, cross-sell, contracts, API
  config.py           ← Flask config (reads from .env)
  run.py              ← entry point
  requirements.txt    ← Python dependencies
  .env.example        ← environment variable template (copy to .env)
```

---

## Database

The app works with **two backends** — no config change needed:

| Situation | What happens |
|---|---|
| `DATABASE_URL` not set in `.env` | Uses `db/nexus360_local.sqlite3` automatically |
| `DATABASE_URL=postgresql://...` in `.env` | Connects to Supabase/Postgres |

To set up the local SQLite database:
```bash
python db/init_local.py
```

To apply the Postgres schema on Supabase:
```
Supabase → SQL Editor → paste db/schema.sql → Run          (new project)
Supabase → SQL Editor → paste db/migrations/001_proposal_alignment.sql → Run   (existing project)
python db/seed.py                                          (optional demo data)
```

> **Postgres note:** the automated tests run on SQLite. All SQL is written to be portable (a test fails the
> build if SQLite-only functions creep in), values are normalised so both drivers return identical types,
> and `schema.sql` mirrors every change — but it has not been executed against a live Postgres in this repo's CI.
> Do a smoke run against Supabase before the demo.

---

## Daily Workflow

```bash
# Every time before you start working
git pull origin main

# Run the app
python run.py

# After making changes — test first, then commit and push
git add app/modules/<your-module>/
git commit -m "module: what you did"
git pull origin main        # pull again before pushing
git push origin main
```

Full workflow guide: [`docs/WORKFLOW.md`](docs/WORKFLOW.md)  
Task assignments: [`docs/ASSIGNMENTS.md`](docs/ASSIGNMENTS.md)  
How the system works: [`docs/HOW_IT_WORKS.md`](docs/HOW_IT_WORKS.md)

---

## Writing Routes

Every route must use `?` as the SQL placeholder and **portable SQL** (works for both SQLite and Postgres):
`CURRENT_TIMESTAMP` (not `datetime('now')`), booleans as `True/False`, `ON CONFLICT DO NOTHING`,
date maths in Python (`app/utils.py`). `weighted_amount` and `priority_score` are generated columns — never write them.

```python
from app.db import query_all, query_one, execute
from app.utils import api_ok, audit
from app.modules.auth.routes import login_required, role_required

@bp.route("/api/accounts")
@login_required
def api_accounts():
    rows = query_all("SELECT * FROM accounts WHERE status = ?", ("active",))
    return api_ok(rows)
```

---

## Tech Stack

- **Backend:** Python 3.12, Flask 3.0
- **Database:** PostgreSQL (Supabase) in production, SQLite for local dev
- **Frontend:** Jinja2 templates, vanilla JS, Chart.js
- **Auth:** Session-based with RBAC (role-based access control)
- **Deployment:** Render / Railway (gunicorn)
