# Proposal compliance — requirement → implementation

Source: *Infratel Nexus 360 — Hackathon Application Proposal (June 2026)*.
Status key: ✅ implemented and covered by tests · 🟡 implemented, runs in *simulation mode* until an external system is configured · ⚠️ implemented differently from the proposal (see “Deliberate differences”).

Tests: `python -m unittest discover -s tests -t .` — 88 tests (portability, RBAC, audit, maturity model, triggers, VSI, cross-sell, contracts, API, jobs).

---

## Module 1 — Customer Information Management System (CIMS)

| Proposal requirement | Status | Where |
|---|---|---|
| Unified profile: company, industry, tier, region, revenue | ✅ | `cims/routes.py`, `templates/cims/*` |
| Contact hierarchy (operational / technical / C-suite) | ✅ | `contacts.reports_to_id`; tree on the customer view; edit/add modal |
| Historical engagement timeline (meetings, demos, proposals, contracts) | ✅ | `cims/service.timeline()` merges events, comms, contracts, deal-stage history, completed actions |
| Single Customer View: health, opportunities, contract status, renewal dates, services, outstanding actions | ✅ | `cims/account_detail.html` |
| Status flags Active / At Risk / Renewal Due / Expansion Ready / Churned | ✅ | **Computed**, not typed in: `cims/service.derive_status()` from health score, contract expiry and cross-sell signals; Churned is manual and sticky; prospects are never “at risk” |
| Account health score (explainable) | ✅ | 5 weighted components stored in `accounts.score_detail`, shown as “Why this health score?” |
| RBAC — six roles | ✅ | `permissions.py` capability matrix |
| **Field-level** access (contract pricing, discount approvals) | ✅ | `money()` / `pii()` template masks, `redact()` for APIs; discount needs `approve_discount` before signature; body text, PDF and search are redacted too |
| Immutable audit trail with timestamp, user, change delta | ✅ | `audit_logs` rejects UPDATE/DELETE via DB trigger (SQLite + Postgres); updates record `{field: [old, new]}`; viewer + CSV at `/admin/audit` |
| Data classification tagging | ✅ | `accounts.data_class` / `contacts.data_class`, badge on every record, editable by managers |
| Configurable retention policies | ✅ | `retention_policies`, `/admin/retention`, enforced by `jobs.apply_retention()` (audit log excluded by design) |
| REST API for ERP / billing / eSPF | ✅ / 🟡 | `/api/v1/*`, OpenAPI at `/api/docs` |

## Module 2 — Experiential Journey Tracker

| Requirement | Status | Where |
|---|---|---|
| Structured tour / demo logging: attendees, account, **seniority**, tour type, date, facilitator, follow-ups | ✅ | `journey/service.log_engagement`, `event_form.html` |
| Calendar integration + post-event prompts | ✅ ⚠️ | Future-dated events are *scheduled*, export as **.ics** (single event or whole calendar), create an “log outcome” task, and appear under “Post-event prompts” once the date passes. No Outlook/Google OAuth sync (see below) |
| Four-tier Opportunity Maturity Model with the proposal's weights | ✅ | `pipeline/service.score_to_maturity` — Bronze 10–20 %, Silver 30–50 %, Gold 60–75 %, Platinum 80–95 % (test asserts every score 0-100 lands in range) |
| Dynamic recalculation as engagements are logged | ✅ | `recalculate_maturity()`; “Why Gold?” breakdown on the opportunity page |
| Automatic degradation of dormant deals, configurable threshold | ✅ | `degrade_dormant_opportunities()`; thresholds in *Settings & Jobs* |
| Trigger → elevate maturity | ✅ | |
| Trigger → follow-up task with SLA to the account manager | ✅ | `tasks.sla_hours`, `due_at` |
| Trigger → notify the sales manager of the new pipeline position | ✅ | in-app notification bell with unread count |
| Trigger → next-best-action | ✅ | `journey/service.suggest_next_actions` (engagement pattern, committee gaps, blockers, product-interest signals, deal stage) |

## Module 3 — VSI & ABM Engine

| Requirement | Status | Where |
|---|---|---|
| Segmentation across the six verticals | ✅ | seeded; `vsi/service.sector_metrics` |
| Revenue contribution ranking, growing / stable / declining | ✅ | share-of-total + trend vs sector snapshots (`sector_snapshots`, taken by the job pass) |
| **Sector heatmap on four dimensions** (Revenue, Pipeline Velocity, Churn Risk, Expansion Potential) | ✅ | `vsi/index.html` — previously a two-series bar chart |
| Top-account ranking by strategic value (revenue, growth, multi-product adoption, engagement depth) | ✅ | 40/20/20/20 score with per-account breakdown |
| Account maps: structure, subsidiaries, footprint, penetration depth | ✅ | `vsi/service.account_group` |
| White-space analysis | ✅ | auto-detects uncovered subsidiaries and products peers already buy; track / close |
| **Interactive** buying-committee relationship graph: contact details, engagement history, sentiment, last interaction, objective per role | ✅ | SVG graph on `vsi/account_map.html`; coverage-gap and un-engaged-executive warnings |

## Module 4 — Intelligent Cross-Sell & Upsell Engine

| Requirement | Status | Where |
|---|---|---|
| Real-time usage ingestion (rack, compute, bandwidth, backup) | ✅ | `POST /api/v1/usage` (single or batch, API key or JWT) + manual form for NOC liaison |
| Trend analysis & capacity-threshold detection | ✅ | slope-based “approaching capacity”, alert to the account manager (deduplicated per day) |
| The five signal rules from the proposal table | ✅ | `crosssell/engine.RULES` (+ managed backup) |
| Probability from historical conversion data, with confidence | ⚠️ | Bayesian cohort model, see below |
| Rank by Probability × Revenue Impact | ✅ | `priority_score` generated column |
| Transparent signals shown per recommendation | ✅ | signals + the model working (“prior 78 %; 2 adopters, 1 lost deal → 72 %”) |
| Systematic tracking of expansion revenue → platform ROI | ✅ | recommendation → opportunity (`recommendations.opportunity_id`) → closed-won revenue on the Cross-sell dashboard |

## Module 5 — Contract Management Lifecycle

| Requirement | Status | Where |
|---|---|---|
| Template builder: MSA, SLA, Addendum, NDA; fields pulled from CIMS | ✅ | `contracts/templates_default.py`, `service.render_body` (values HTML-escaped) |
| Version control: author, timestamp, change summary | ✅ | `contract_versions`; executed contracts are immutable |
| PDF storage + repository with metadata tags | ✅ | upload (magic-byte checked), generated PDF export, tags on the detail page |
| **Full-text clause search** | ✅ | searches the current version's text with highlighted snippet (generated text only — uploaded PDFs are stored, not text-extracted) |
| Renewal pipeline at 180 / 90 / 60 / 30 days with **escalating alerts** AM → sales manager → executive sponsor | ✅ | `contracts/service.run_renewal_scan` — alerts are sent once; SMS reminder to the client at 60/30 |
| Renewal health dashboard: due / at risk / renegotiation / renewed | ✅ | `/contracts/renewals` |
| E-signature: sequential **or** parallel routing, status Pending / Signed / Declined / Expired | ✅ | `sign_order` groups; only the active group can sign; decline returns the contract to review; links expire |
| SLA visibility | ✅ | `contracts.sla_terms`, shown on the contract and written into the generated text |
| ERP sync on activation (prevents billing leakage) | 🟡 | event-driven push with field mapping; `erp_ref` stored; inbound billing webhook |

## §4.3 Integrations & API governance

| Requirement | Status | Notes |
|---|---|---|
| Email integration + template library | 🟡 | SMTP send when `SMTP_HOST` set; inbound webhook associates mail to account/contact; 4 seeded templates with merge fields |
| SMS gateway | 🟡 | HTTP gateway when `SMS_GATEWAY_URL` set; used for signature and renewal reminders |
| CTI: click-to-dial, auto call logging, inbound screen-pop | 🟡 | `tel:` links, call log, `/integrations/cti/screenpop?number=`, `/api/v1/inbound/call` |
| ERP bridge | 🟡 | real HTTP when base URL set, otherwise payload is built and logged as *simulated* |
| eSPF Bridge: field mapping, event-driven sync | 🟡 | `integration_configs.field_mapping` is honoured; pushes on opportunity create/stage change; inbound upsert endpoint |
| API key for system-to-system **and** JWT bearer for user context | ✅ | `apiauth.py`; JWT = HS256 implemented with the standard library |
| OpenAPI documentation auto-generated | ✅ | `/api/openapi.json`, `/api/docs` — built from the routes, cannot drift |
| Background job processing | ✅ ⚠️ | `jobs.py` (cron-friendly CLI + opportunistic runner) instead of a queue |

Dashboard extras from §5: forecast **variance analysis** (frozen monthly forecast vs delivered revenue), executive PDF and CSV exports.

---

## Deliberate differences from the proposal

1. **Tech stack unchanged (your instruction).** Flask + Jinja + vanilla JS + Chart.js on Postgres/SQLite — not Vite/React/Node/Mongo/Redis/S3. Equivalents: audit/event data live in Postgres JSONB; caching isn't needed at this scale; PDFs go to `UPLOAD_DIR` (swap for S3-compatible storage in production); relationship graph is hand-drawn SVG rather than D3.
2. **“Machine learning model”** is an explainable Bayesian cohort model (expert prior updated by similar-account adoption, lost deals and dismissals). It improves as data accumulates but is not a trained ML pipeline — say so when presenting. Revenue impact is the average yearly value of that product in the base.
3. **Integrations run in simulation mode until configured.** Nothing is faked silently: simulated actions are labelled `simulated` in the communications and sync logs.
4. **No Microsoft 365 / Google OAuth mailbox sync, no OAuth 2.0 SSO.** Email association is by webhook; authentication is session + JWT.
5. **E-signature is click-to-sign** (typed name + optional drawn mark, IP/time in the audit trail), not a certified PKI signature — confirm legal acceptability for Zambian contracts before relying on it commercially.
6. **Uploaded PDFs are not text-indexed** (no OCR/extraction dependency); search covers generated contract text and all metadata.
7. **Postgres was not available to run here.** The SQLite suite passes; the Postgres schema and migration were reviewed against the code and a test blocks SQLite-only SQL, but do one smoke run on Supabase.

## Defects found and fixed during the audit

* Person 3's engine (maturity model, dormancy, API, tests) had been overwritten in the merge, leaving `pipeline.js` / `journey.js` and 20 tests pointing at endpoints that no longer existed → engine restored and extended; orphaned files archived in `docs/legacy_person3/`.
* Postgres incompatibilities: `datetime('now')`, `INSERT OR IGNORE`, `is_active = 1`, writing generated columns (`weighted_amount`, `priority_score`) — all removed; both schemas now use generated columns.
* Cross-sell read the *oldest* usage reading instead of the newest.
* Contract text embedded pricing, bypassing field-level access control (body, PDF export and search) — now redacted per role.
* No flash messages were rendered by the shared layout; notifications were created but never shown.
* State-changing POSTs had no CSRF defence → Origin check + `SameSite=Lax`.
* Contract status, renewal alerts and signature links existed in the schema but nothing sent or enforced them.
