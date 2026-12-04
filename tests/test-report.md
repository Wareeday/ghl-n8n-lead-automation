# Test report — GHL + n8n Lead Automation

Run: 2026-12-04 00:05 UTC
Result: **59/59 checks passed**

## Checks

- [x] workflow JSON parses: lead-automation.json — 22 nodes
- [x] all nodes well-formed in lead-automation.json
- [x] all connections valid in lead-automation.json
- [x] webhook has path in lead-automation.json: Webhook — New Lead — new-lead
- [x] retryOnFail set on lead-automation.json: Log Invalid Lead — maxTries=3
- [x] retryOnFail set on lead-automation.json: GHL — Upsert Contact — maxTries=3
- [x] retryOnFail set on lead-automation.json: Log Error to Dead-Letter — maxTries=3
- [x] retryOnFail set on lead-automation.json: Send Failure Alert — maxTries=3
- [x] retryOnFail set on lead-automation.json: GHL — Create Opportunity — maxTries=3
- [x] retryOnFail set on lead-automation.json: Send WhatsApp Follow-up — maxTries=3
- [x] retryOnFail set on lead-automation.json: GHL — Move to Contacted — maxTries=3
- [x] retryOnFail set on lead-automation.json: Log Lead to Sheet — maxTries=3
- [x] retryOnFail set on lead-automation.json: Check for Reply — maxTries=3
- [x] retryOnFail set on lead-automation.json: Send Reminder SMS — maxTries=3
- [x] retryOnFail set on lead-automation.json: Log Reminder to Sheet — maxTries=3
- [x] retryOnFail set on lead-automation.json: Log Reply to Sheet — maxTries=3
- [x] retryOnFail set on lead-automation.json: GHL — Move to Qualified — maxTries=3
- [x] workflow JSON parses: missed-call-textback.json — 9 nodes
- [x] all nodes well-formed in missed-call-textback.json
- [x] all connections valid in missed-call-textback.json
- [x] webhook has path in missed-call-textback.json: Webhook — Missed Call — missed-call
- [x] retryOnFail set on missed-call-textback.json: Log Invalid Call — maxTries=3
- [x] retryOnFail set on missed-call-textback.json: GHL — Find or Create Contact — maxTries=3
- [x] retryOnFail set on missed-call-textback.json: Send Auto Text-Back — maxTries=3
- [x] retryOnFail set on missed-call-textback.json: Create Follow-up Task — maxTries=3
- [x] retryOnFail set on missed-call-textback.json: Log Missed Call to Sheet — maxTries=3
- [x] workflow JSON parses: error-handler.json — 5 nodes
- [x] all nodes well-formed in error-handler.json
- [x] all connections valid in error-handler.json
- [x] retryOnFail set on error-handler.json: Log to Dead-Letter Sheet — maxTries=3
- [x] retryOnFail set on error-handler.json: Send Failure Alert — maxTries=3
- [x] error-handler workflow has an Error Trigger
- [x] no real secrets in project files — only placeholders used
- [x] T1 new lead: contact created — contacts=1
- [x] T1 new lead: opportunity in Contacted — Contacted
- [x] T1 new lead: WhatsApp + reminder SMS sent — outbound=2
- [x] T1 new lead: 2 rows in Leads sheet — rows=2
- [x] T1 new lead: outcome is reminder — no reply -> reminder SMS sent
- [x] T2 replying lead: opportunity moved to Qualified — Qualified
- [x] T2 replying lead: inbound reply recorded
- [x] T2 replying lead: sheet shows replied
- [x] T3 missed call: contact created
- [x] T3 missed call: SMS text-back sent — messages=1
- [x] T3 missed call: follow-up task created
- [x] T3 missed call: row in missed_calls sheet
- [x] T4 duplicate lead: still 1 contact (upsert, not duplicate) — contacts=1
- [x] T4 duplicate lead: upsert reported created=False
- [x] T5 invalid lead: rejected as invalid
- [x] T5 invalid lead: no contact created
- [x] T5 invalid lead: dead-letter row written
- [x] T6 transient failure: retry succeeded on 3rd attempt — attempts=3
- [x] T6 transient failure: no dead-letter row
- [x] T7 persistent failure: 3 attempts, then gave up — attempts=3
- [x] T7 persistent failure: dead-letter row written
- [x] T7 persistent failure: failure alert recorded — GHL lead automation FAILED at contact upsert: {'error': 'Sim
- [x] T7 persistent failure: no half-built contact/opportunity
- [x] T8 missed call without phone: rejected
- [x] T8 missed call without phone: no SMS sent
- [x] T8 missed call without phone: dead-letter row written

## What was actually tested

- Workflow JSONs: parsed and structurally validated (nodes, connections, webhooks, retries, error workflow).
- Flow paths: simulated step-by-step against the mock GHL server, using the same order and retry policy as the n8n nodes (maxTries 3).
- Failure paths: transient 500s (retry recovers) and permanent 500s (dead-letter + alert).

## Honest limits

- These tests simulate the flows; they do NOT execute n8n itself. The same flows WERE executed in real n8n 2.50.6 against the mock — see `tests/real-n8n-test-report.md` (all 7 scenarios passed, including the 1-minute Wait).
- Google Sheets and Slack are mocked: the Sheets node writes are simulated by POST /sheets/append and alerts by POST /alerts. In production the real Sheets/Slack nodes run. The real-n8n run used TEST variants where the Sheets nodes were replaced by HTTP calls to the mock; the shipped Google Sheets nodes themselves were never executed against a real Google Sheet.
- The 15-minute Wait node is not waited out in tests; the no-reply check runs immediately after the follow-up. (The real-n8n run used FOLLOW_UP_DELAY_MINUTES=1, i.e. a real 1-minute Wait.)
- The in-workflow soft-failure branch ("Contact Saved OK?" false -> Log Error to Dead-Letter) was not triggered in real n8n: when GHL returns 500 the HTTP node throws after its retries, so the workflow-level error handler runs instead. That error-handler path WAS verified in real n8n.

## Evidence

- `tests/output/final-state-t8.json` — mock server state after the last scenario.
- `tests/output/*.csv` — the mock Sheet logs.
