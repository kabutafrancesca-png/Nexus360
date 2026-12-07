# Nexus 360 — Who Does What (Demo Accounts)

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
