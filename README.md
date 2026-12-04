# GHL + n8n Lead Automation

**No lead goes cold.** When a new lead arrives, this system updates GoHighLevel,
sends a WhatsApp/SMS follow-up within minutes, moves the pipeline automatically,
logs everything to Google Sheets — and texts back missed calls. If anything
fails, it retries, logs the error, and alerts you instead of silently dropping
the lead.

Built for Warda Masood — AI Automation Expert (Python, n8n, GoHighLevel).
This is the project behind the Upwork catalog item
*GoHighLevel + n8n Lead Automation — WhatsApp Follow-up & Missed-Call Text*
($150 / $450 / $950).

> **No real accounts needed to try it.** A mock GoHighLevel server is included,
> so every flow can be tested locally for free — see [Testing](#testing).

## What it does

| Flow | Trigger | Result |
|---|---|---|
| **New lead** | Webhook `POST /new-lead` | Validate → GHL contact upsert → opportunity in "New" → WhatsApp follow-up → pipeline "Contacted" → Sheet log → wait 15 min → if no reply, reminder SMS |
| **Lead replies** | Inbound message found on re-check | Sheet log "replied" → pipeline "Qualified" |
| **Missed call** | Webhook `POST /missed-call` | Find/create contact → auto SMS text-back → follow-up task → Sheet log |
| **Bad lead** | Missing name or phone/email | Rejected, written to the dead-letter sheet — nothing half-created |
| **API failure** | Any GHL call fails | Retried 3×, then dead-letter row + Slack alert |

## Architecture

```
                ┌─────────────┐
  lead form /   │   n8n       │   ┌──────────────────┐
  funnel ──────►│  Workflow 1 │──►│ GoHighLevel API  │
  (webhook)     │  New Lead   │   │ contacts, opps,  │
                └──────┬──────┘   │ conversations    │
                       │          └──────────────────┘
                       ├─────────► Google Sheets (Leads log)
                       ├─────────► Slack webhook (failure alerts)
                       │
  missed call ──► Workflow 2: Missed-Call Text-Back
                       │
  any failure ──► Workflow 3: Error Handler (Error Trigger)
                       └─────────► dead-letter sheet + Slack alert
```

Full diagram with node lists: [`docs/architecture.md`](docs/architecture.md).

## Project layout

```
ghl-n8n-lead-automation/
├── README.md                    # this file
├── .env.example                 # copy to .env, fill in your keys
├── workflows/
│   ├── lead-automation.json     # Workflow 1 — new lead (22 nodes)
│   ├── missed-call-textback.json# Workflow 2 — missed call (9 nodes)
│   ├── error-handler.json       # Workflow 3 — error handler (5 nodes)
│   └── generate_workflows.py    # regenerates the JSONs above
├── mock-server/
│   ├── mock_ghl.py              # mock GHL API + mock Sheets + mock Slack
│   └── data/                    # CSV mirrors of the mock sheets
├── tests/
│   ├── run_tests.py             # validates workflows + simulates all flows
│   ├── test-report.md           # last test run (59/59 checks passed)
│   ├── test_payloads/           # new lead, missed call, no-reply, invalid…
│   └── output/                  # state snapshots + sheet CSVs from tests
├── docs/
│   └── architecture.md          # diagrams, node tables, env vars
└── demo/
    ├── demo-script.md           # 5-minute walkthrough
    └── sample-output/           # real outputs from a test run
```

## Setup (production, with a real GHL account)

1. **n8n** — any n8n instance (self-hosted or n8n Cloud). Free tier works.
2. **Import the workflows** — in n8n: Workflows → ⋯ → Import from File, pick
   the three JSONs in `workflows/`.
3. **Environment variables** — in n8n (Settings → Variables, or your
   hosting env), copy `.env.example` and fill in:
   - `GHL_API_BASE_URL` — `https://services.leadconnectorhq.com`
   - `GHL_API_KEY` — your GHL location API key
   - `GHL_LOCATION_ID` — your GHL location ID
   - `GOOGLE_SHEET_ID` — the log spreadsheet (create 3 tabs: `Leads`,
     `missed_calls`, `dead_letter` — headers are in `docs/architecture.md`)
   - `SLACK_WEBHOOK_URL` — incoming-webhook URL for failure alerts
   - `FOLLOW_UP_DELAY_MINUTES` — `15` by default
4. **Google Sheets** — connect your Google account in the Sheets nodes.
   On first import, open each Sheets node once and re-select the spreadsheet
   and tab (n8n needs to fetch the sheet schema; the column mapping is
   already defined).
5. **Error workflow** — in each of the two lead workflows: Settings →
   Error Workflow → select *Error Handler — GHL Lead Automation*.
6. **Activate** — toggle both lead workflows Active, and point your lead
   form / funnel at the production webhook URLs n8n shows
   (`https://<your-n8n>/webhook/new-lead` and `.../webhook/missed-call`).
   For missed calls, point your GHL workflow / phone provider's missed-call
   webhook at the same URL.

## Testing

Everything below runs locally with **no accounts and no cost**.

```bash
# 1. Start the mock GHL server (stdlib only — nothing to install)
python3 mock-server/mock_ghl.py --port 8765

# 2. In another terminal, run the full test suite
python3 tests/run_tests.py
# → 59/59 checks passed, report in tests/test-report.md
```

The suite validates the workflow JSONs (nodes, connections, webhooks,
retries, error workflow, no real secrets) and then simulates every path
against the mock: new lead → reminder, lead replies → Qualified, missed
call → text-back, duplicate lead → upsert, invalid lead → dead-letter,
transient failure → retry recovers, permanent failure → dead-letter + alert.

> All names, phone numbers and email addresses in the test payloads,
> demo outputs and docs are fictional test data (e.g. `+92 300 1234567`).
> No real person's contact details appear anywhere in this project.

Try it by hand:

```bash
# new lead (WhatsApp follow-up)
curl -X POST http://localhost:8765/v1/contacts/ \
  -H "Authorization: Bearer TEST" -H "Content-Type: application/json" \
  -d '{"firstName":"Ayesha","phone":"+92 300 1234567","email":"ayesha@example.com","source":"website-form"}'

# make the next 2 contact calls fail — watch the retry recover
curl -X POST http://localhost:8765/control/fail \
  -H "Content-Type: application/json" \
  -d '{"endpoint":"/v1/contacts/","times":2}'

# see everything that happened
curl -s http://localhost:8765/state | python3 -m json.tool
```

### Running the real n8n test

The suite above simulates the flows; it does not execute n8n itself.
To run the workflows for real:

1. Install n8n locally (`npm install -g n8n` or `npx n8n`) and start it.
2. Set the env vars above with `GHL_API_BASE_URL=http://localhost:8765`
   and `GHL_API_KEY=TEST`. Also set `N8N_BLOCK_ENV_ACCESS_IN_NODE=false`
   (the workflows read `$env.*`; without it the HTTP nodes fail).
3. Import the three workflows, activate them, and POST the payloads in
   `tests/test_payloads/` to the webhook URLs n8n shows.
   Note: the Google Sheets nodes need Google OAuth, so for a local test
   use the TEST variants built by `tests/make_real_n8n_variants.py`
   (Sheets nodes replaced by HTTP calls to the mock) — see
   `tests/real-n8n-test-report.md` for the exact import/publish steps.
4. Check the results at `http://localhost:8765/state`.

> Status: the real-n8n run is **DONE and passing** — n8n 2.50.6, all 7
> scenarios verified against the mock (new lead incl. the real 1-minute
> Wait + reminder, missed call, invalid lead, lead replies → Qualified,
> duplicate upsert, transient failure → retry recovers, persistent failure
> → dead-letter + Slack alert). Full report:
> `tests/real-n8n-test-report.md`. The run also caught and fixed 7 real
> bugs the simulation could not see (missing webhookIds, webhook `body`
> nesting, URL/template expression forms, a leading-space quirk in Set
> node values, and more) — all fixed in the shipped workflows and
> re-verified. What it did NOT verify: real GHL / Twilio / Google Sheets
> / Slack accounts — those are still mocked.

## Demo walkthrough

See [`demo/demo-script.md`](demo/demo-script.md) — a 5-minute script with
the exact commands and what to show on screen, plus real sample outputs in
`demo/sample-output/`.

## Error handling (the selling point)

- **Retries:** every HTTP/Sheets node retries 3 times, 5 seconds apart.
- **Validation:** leads without a name or contact detail are rejected
  *before* any API call, and written to the dead-letter sheet.
- **Failure branch:** if the GHL contact upsert still fails, the workflow
  logs the error to the dead-letter sheet and sends a Slack alert — no
  half-built contact or opportunity is left behind.
- **Error workflow:** anything that fails after retries lands in the
  Error Handler workflow (Error Trigger), which logs + alerts.
- **Dead-letter log:** every failure is a row in the `dead_letter` sheet
  with flow, reason, payload and error — so nothing is ever lost silently.

## What a client needs to provide

- GoHighLevel access (or login) for their sub-account
- Their follow-up message text (defaults are included and editable)
- WhatsApp Business account access via GoHighLevel, or Twilio SMS setup
- One or two example leads to test with

## License

MIT — free to use and adapt.
