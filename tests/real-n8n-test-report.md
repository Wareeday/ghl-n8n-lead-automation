# Real-n8n test report

**Date:** 4 Dec 2026 (PKT, overnight) · **n8n version:** 2.50.6 (local, `npm install n8n`)
**Mock GHL server:** `mock-server/mock_ghl.py` on `http://127.0.0.1:8765`
**Result: all 7 scenarios passed in real n8n** (plus the 59/59 simulated checks in
`tests/test-report.md`, which still pass).

## Environment

- n8n installed at `~/.local/share/n8n-test/` (`npm install n8n`, stdlib-only
  mock, no paid accounts). Data dir `~/.local/share/n8n-data`
  (fresh SQLite DB per round), encryption key `test-local-n8n-key-0123456789abcdef`.
- n8n started with:
  `N8N_HOST=127.0.0.1 N8N_PORT=5678 N8N_WEBHOOK_URL=http://127.0.0.1:5678/`,
  `N8N_BASIC_AUTH_ACTIVE=false`, `N8N_BLOCK_ENV_ACCESS_IN_NODE=false`
  (needed — the workflows read `$env.GHL_API_BASE_URL` etc.; without it the
  HTTP nodes fail with "access to env vars denied").
- Workflow env: `GHL_API_BASE_URL=http://127.0.0.1:8765`,
  `GHL_API_KEY=TEST_API_KEY`, `GOOGLE_SHEET_ID=test-sheet-id`,
  `SLACK_WEBHOOK_URL=http://127.0.0.1:8765/alerts`, `FOLLOW_UP_DELAY_MINUTES=1`
  (so the production 15-minute Wait runs as a real 1-minute Wait).
- The shipped workflows were imported with `n8n import:workflow` and
  published/activated with `n8n publish:workflow`. The Google Sheets nodes
  cannot run without Google OAuth, so the test used the TEST variants built
  by `tests/make_real_n8n_variants.py` (same nodes, names, positions and
  connections; Sheets nodes replaced by HTTP POSTs to the mock
  `/sheets/append` endpoint). The shipped `workflows/*.json` files are untouched.

## How to reproduce

```bash
# 1. Start the mock
python3 mock-server/mock_ghl.py --port 8765

# 2. Build the TEST variants (needs the error-handler workflow id first)
export N8N_USER_FOLDER=$HOME/.local/share/n8n-data
export N8N_ENCRYPTION_KEY=test-local-n8n-key-0123456789abcdef
python3 tests/make_real_n8n_variants.py PLACEHOLDER
n8n import:workflow --input tests/real-n8n/error-handler.json
# ...note its id, rebuild with it, import the other two, publish all three...
python3 tests/make_real_n8n_variants.py <error-handler-id>
n8n import:workflow --input tests/real-n8n/lead-automation.json
n8n import:workflow --input tests/real-n8n/missed-call-textback.json
n8n publish:workflow --id=<each id>

# 3. Start n8n with the env vars above, then POST the payloads:
curl -X POST http://127.0.0.1:5678/webhook/new-lead \
  -H 'Content-Type: application/json' -d @tests/test_payloads/new-lead.json
curl -X POST http://127.0.0.1:5678/webhook/missed-call \
  -H 'Content-Type: application/json' -d @tests/test_payloads/missed-call.json

# 4. Inspect the mock state
curl -s http://127.0.0.1:8765/state | python3 -m json.tool
```

## Scenarios verified (all in real n8n, against the mock)

| # | Scenario | Trigger | Observed result |
|---|----------|---------|-----------------|
| 1 | New lead, no reply | `new-lead.json` (Ayesha, WhatsApp) | Contact created; opportunity created → stage `Contacted`; WhatsApp follow-up sent ("Hi Ayesha, thanks for reaching out!…"); lead logged to sheet; after the real 1-minute Wait, no reply → reminder SMS sent + second sheet row. Execution: **success** |
| 2 | Missed call | `missed-call.json` (Sara) | Contact created; auto SMS text-back sent ("Hi Sara, sorry we missed your call!…"); follow-up task created ("Call back missed call"); missed_calls sheet row. Execution: **success** |
| 3 | Invalid lead | `invalid-lead.json` (no name/phone/email) | No contact created; dead-letter row with reason `missing firstName or phone/email`. Execution: **success** |
| 4 | Lead replies | `new-lead-sms.json` (Bilal, SMS) + `POST /v1/conversations/messages/inbound` | SMS follow-up sent; inbound reply detected after the Wait; opportunity moved to `Qualified`; reply logged to sheet. Execution: **success** |
| 5 | Duplicate lead | `duplicate-lead.json` (same phone as Ayesha) | Contact upserted — still 3 contacts, no duplicate; new opportunity created. Execution: **success** |
| 6 | Transient failure | `POST /control/fail {endpoint: /v1/contacts/, times: 2}` + `no-reply-lead.json` (Omar) | Contact creation failed twice (500), retry recovered on 3rd attempt; flow completed (opp `Contacted`, WhatsApp sent). Execution: **success** |
| 7 | Persistent failure | `POST /control/fail-always {endpoint: /v1/contacts/}` + `new-lead.json` | Upsert failed all 3 attempts; lead workflow errored as designed; error-handler workflow ran: dead-letter row (`GHL — Upsert Contact failed` / `The service was not able to process your request`) + Slack alert with the full text (`GHL automation error in TEST — GHL Lead Automation — New Lead at node GHL — Upsert Contact: The service was not able to process your request`). Error-handler execution: **success** |

Evidence: `tests/real-n8n/evidence-state.json` — mock state after the final
smoke run (2 contacts, 1 opportunity at `Contacted`, WhatsApp + SMS sent,
1 task, 2 leads-sheet rows, 1 missed_calls row, 0 dead-letter rows).
Final-round executions in the n8n DB: missed-call **success**, new-lead
**success** (after the 1-minute Wait + reminder), error-handler **success**.

## Bugs found by the real-n8n run (all fixed in the shipped files)

The simulation suite passed 59/59 throughout, but real n8n caught 7 real bugs
that simulation cannot see. Each was fixed in `workflows/generate_workflows.py`
(or the mock / variant builder) and re-verified:

1. **Webhook nodes had no `webhookId`.** Without one, n8n 2.50 registers the
   production webhook as `<workflowId>/<node-name>/<path>` (node name URL-encoded),
   and the URL never matches. Fix: deterministic `webhookId` (uuid5) on both
   Webhook nodes, so the production URL is the plain `/webhook/new-lead` and
   `/webhook/missed-call`. (`generate_workflows.py: webhook_id()`)
2. **Code nodes read the webhook body at the top level.** The Webhook node
   nests the posted JSON under `body`, so Validate Lead / Validate Caller saw
   no name/phone and rejected every lead. Fix: merge `input.body` over the
   top-level fields before validating.
3. **HTTP URLs built as `= {{ $env.X }} + '/v1/...'`.** n8n does not evaluate
   `+ '...'` outside a `{{ }}` block, so the URL was literally
   `http://… + '/v1/contacts/'` → "Invalid URL". Fix: everything inside one
   `{{ }}` — `= {{ $env.GHL_API_BASE_URL + '/v1/contacts/' }}`.
4. **String-typed expression values written as `"= {{ … }}"`.** In the Set
   node (and the Sheets node sheet-id and Wait amount), the space after `=`
   becomes a literal leading space: every normalized field came out as
   `" Ayesha"`, `" WhatsApp"` — which the mock rejected with
   `type must be SMS or WhatsApp`. Fix: `"={{ … }}"` (no space after `=`).
5. **JSON-body string concatenation outside `{{ }}`.** `"message": "Hi " +
   $('Normalize Lead')…` is left literal by n8n's template evaluation, so
   the body was not valid JSON. Fix: pure templates —
   `"Hi {{ $('Normalize Lead').first().json.firstName }}, …"`.
6. **Slack `text` unquoted in the JSON body.** After fix 5 the alert text
   was a bare template string, not valid JSON. Fix: `slack_node()` now quotes
   the text into the body.
7. **Error-handler alert read `$json.*` from the wrong node.** The Slack
   node runs after the sheet-log node, whose output is `{row: …}`, so
   workflow/node/message were empty. Fix: reference
   `$('Format Error').first().json.*` explicitly.
8. **Variant builder: mixed template in a sheet mapping** (`"={{ $json.node }}
   failed"`) was pasted raw into the `JSON.stringify` expression → n8n
   "invalid syntax". Fix: `expr_of()` now converts mixed templates to JS
   concatenation (`($json.node) + " failed"`).
9. **Mock sheet names were case-sensitive** (`Leads` vs `leads` → 400
   `Unknown sheet Leads`). Fix: the mock lower-cases sheet names on
   `/sheets/append`. (Mock-only change; shipped workflows unchanged.)

Also found: `publish:workflow` refuses workflows whose nodes need missing
credentials, and `import:workflow --activeState fromJson` is rejected in
regular mode — hence the import → publish flow used here. And the n8n
server needs a few seconds after start before webhook routes register
(an early request gets a plain Express 404).

## Honest limits — what the real-n8n run did NOT verify

- **No real GoHighLevel, Twilio/WhatsApp, Google Sheets or Slack.** All of
  those are the mock. The shipped Google Sheets nodes were never executed
  against a real Google Sheet (the test variants replace them with HTTP
  calls). A real GHL account + real Sheet is still needed before a client
  demo on live accounts.
- **The in-workflow soft-failure branch** ("Contact Saved OK?" false →
  Log Error to Dead-Letter + alert) was not triggered in real n8n: when GHL
  returns 500 the HTTP node throws after its retries, so the workflow-level
  error handler runs instead. That handler path WAS verified (scenario 7).
  The soft branch only fires on a 2xx response with no contact id.
- **The 15-minute Wait was tested as 1 minute** (`FOLLOW_UP_DELAY_MINUTES=1`).
  The Wait node itself is proven to work; the 15-minute value is a config
  change, not a different code path.
- **No real WhatsApp/SMS was sent.** Messages are mock records.
- Webhook URLs in the report are for the local test instance; after import
  into a client's n8n, the Webhook node shows the production URL to use.
