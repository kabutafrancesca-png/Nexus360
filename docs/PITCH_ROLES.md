# Nexus 360 — Demo Script & Role Guide

## The short version
> Rep finds the lead → AM owns it from qualification to contract → Manager approves money and watches the forecast → NOC feeds usage data → Executive reads outcomes → Admin keeps the system running.

---

## Step-by-step in order

| Step | Login | Role | What they do |
|---|---|---|---|
| 1 | `rep@infratel.test` | Sales Rep | Logs the lead — fills in company name, contact, source (event/referral/website), vertical. Pricing is hidden from them. |
| 2 | `am@infratel.test` | Account Manager | Qualifies the lead, clicks Convert → creates the Account, primary contact, and opening Opportunity in one go. Moves the deal through the Kanban (qualification → proposal). |
| 3 | `am@infratel.test` | Account Manager | Logs a data centre tour in the Journey Tracker. System auto-bumps the deal from Bronze to Silver and creates a follow-up task with a deadline. |
| 4 | `manager@infratel.test` | Sales Manager | Gets notified of the tour. Reviews the pipeline, sees the weighted forecast, approves any discount on the contract. |
| 5 | `noc@infratel.test` | NOC Liaison | Pushes usage data — e.g. Acme is at 85% rack capacity. No pricing or customer PII visible to them. |
| 6 | `am@infratel.test` | Account Manager | Sees the cross-sell flag ("Recommend DRaaS – 78%"), turns it into a new Opportunity. Deal closes → contract generated → sent for e-signature. |
| 7 | `exec@infratel.test` | Executive | Reads the dashboard — pipeline value, forecast, renewals due. Gets the 30-day renewal escalation if the AM hasn't acted. Read-only, cannot edit anything. |
| 8 | `admin@infratel.test` | Admin | Sets up users, checks the audit log, runs scheduled jobs (dormancy check, renewal alerts). Never touches a deal directly. |

---

## Password for all demo accounts
```
nexus123
```

---

## What each role can and cannot do

| Role | Can | Cannot |
|---|---|---|
| Sales Rep | Log leads, log engagements | See pricing, manage pipeline, approve discounts |
| Account Manager | Full CRM — leads, accounts, pipeline, engagements, cross-sell, contracts | Approve discounts |
| Sales Manager | Everything AM can do + approve discounts + full financial view | — |
| NOC Liaison | Record usage data | See pricing, see personal info (PII) |
| Executive | Read reports, dashboard, audit log | Edit anything |
| Admin | Full system access including integrations and scheduled jobs | — |

---

## Live Demo Script — "Acme Mining"

> Use this word-for-word or as a guide while clicking through the app.
> Password for every account: **`nexus123`**

---

### STEP 1 — The lead comes in
**Login as:** `rep@infratel.test` *(Sales Rep)*

> *"So Acme Mining just met us at the Mining Indaba expo.
> Our sales rep is at the event — she pulls out her laptop and logs them right there."*

**Click:** Pipeline → Leads → **+ New Lead**
Fill in:
- Company Name: `Acme Mining`
- Contact Name: `John Banda`
- Contact Email: `j.banda@acmemining.zm`
- Contact Phone: `+260 97 123 4567`
- Source: `Event`
- Vertical: `Mining`
- Notes: `Met at Mining Indaba. Interested in colocation.`

Click **Save Lead.**

> *"Notice she can't see any pricing — that's intentional. Reps log leads, they don't quote deals."*

---

### STEP 2 — The account manager qualifies and converts
**Login as:** `am@infratel.test` *(Account Manager)*

> *"Back at the office, the account manager opens the leads list and sees Acme Mining sitting there with a score already calculated — the system scored it 55 out of 100 because we have an email, a phone number, and it came from an event."*

**Click:** Pipeline → Leads → find Acme Mining → change status to `Qualified`

> *"He's happy with what he sees. One click and the lead becomes a real account."*

**Click:** **Convert** on Acme Mining
- Opportunity Name: `Acme Mining — Colocation`
- Amount: `200000`
- Stage: `Qualification`

Click **Convert.**

> *"That just created three things at once — the company record, John Banda as the primary contact, and the opening deal. No copy-pasting between spreadsheets."*

---

### STEP 3 — The site tour happens
**Login as:** `am@infratel.test` *(Account Manager)*

> *"Two weeks later, Acme's CTO comes in for a data centre tour. The AM logs it immediately."*

**Click:** Journey Tracker → **Log Engagement**
Fill in:
- Account: `Acme Mining`
- Opportunity: `Acme Mining — Colocation`
- Type: `Data Centre Tour`
- Date: today
- Outcome Notes: `CTO impressed with Tier III certification and power redundancy.`
- Mark as qualifying: ✅

Click **Save.**

> *"Watch the deal — it just jumped from Bronze to Silver. Win probability went from 15% to 40%. The system also created a follow-up task for the AM automatically."*

---

### STEP 4 — The sales manager reviews
**Login as:** `manager@infratel.test` *(Sales Manager)*

> *"The sales manager doesn't have to chase anyone for updates. She opens the dashboard and it's all there."*

**Click:** Dashboard

> *"Acme Mining is sitting in the pipeline at K200,000 weighted at K80,000 — that's amount times probability. The forecast is honest, not wishful thinking."*

**Click:** Pipeline → Opportunities → Acme Mining → move stage to `Negotiation`

> *"She's also the only one who can approve a discount — that button doesn't even appear for the rep or the AM."*

---

### STEP 5 — NOC feeds usage data
**Login as:** `noc@infratel.test` *(NOC Liaison)*

> *"Meanwhile our NOC team is monitoring infrastructure. They push usage data into the system — but notice: no customer names, no pricing, nothing sensitive."*

**Click:** Cross-Sell → Usage Metrics

> *"They can see rack utilisation numbers. That's it. Everything else is locked."*

---

### STEP 6 — Cross-sell fires
**Login as:** `am@infratel.test` *(Account Manager)*

> *"The AM logs back in and gets a flag — the cross-sell engine has been watching Acme's usage. Acme is at 85% rack capacity and has no disaster recovery product."*

**Click:** Cross-Sell → Recommendations → find Acme Mining

> *"'Recommend DRaaS — 78% likelihood.' It even shows why: high utilisation, single-site risk, similar customers in Mining have adopted it. One click turns this into a new opportunity."*

**Click:** **Create Opportunity** from the recommendation.

---

### STEP 7 — Deal closes, contract goes out
**Login as:** `am@infratel.test` *(Account Manager)*

> *"Back on the original colocation deal — negotiations are done. Verbal yes from Acme."*

**Click:** Contracts → **New Contract** → select Acme Mining
- Template: `Colocation Services Agreement`
- Generate → review → **Send for Signature**

> *"The contract is generated from a template using Acme's details. It goes out for e-signature. When all parties sign, the deal moves to Active automatically."*

---

### STEP 8 — Executive checks in
**Login as:** `exec@infratel.test` *(Executive)*

> *"The executive sponsor doesn't need a meeting to know what's happening."*

**Click:** Dashboard

> *"Pipeline value, forecast, deals by maturity, renewals coming up. And at 30 days before Acme's contract expires, she gets an alert — so no renewal ever gets missed."*

---

### STEP 9 — Admin in the background
**Login as:** `admin@infratel.test` *(Admin)*

> *"And behind all of it — every single action is logged. Admin can see who viewed what, who changed what, and when."*

**Click:** Admin → Audit Log

> *"If anything ever goes wrong, we know exactly what happened. Nothing in the system is anonymous."*

---

## One-line close
> *"One system. One customer view. Every person sees exactly what their job needs — nothing more, nothing less."*
