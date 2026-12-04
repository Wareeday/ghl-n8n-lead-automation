# Architecture — GHL + n8n Lead Automation

## System diagram (mermaid)

```mermaid
flowchart LR
    subgraph Sources
        FORM[Lead form / funnel]
        PHONE[Phone system / GHL]
    end
    subgraph n8n
        W1[Workflow 1<br/>New Lead]
        W2[Workflow 2<br/>Missed-Call Text-Back]
        W3[Workflow 3<br/>Error Handler]
    end
    subgraph GHL["GoHighLevel"]
        CONTACTS[(Contacts)]
        OPPS[(Opportunities<br/>Lead Pipeline)]
        CONV[(Conversations<br/>SMS / WhatsApp)]
        TASKS[(Tasks)]
    end
    SHEETS[(Google Sheets<br/>Leads / missed_calls<br/>dead_letter)]
    SLACK[Slack<br/>#alerts]

    FORM -->|POST /webhook/new-lead| W1
    PHONE -->|POST /webhook/missed-call| W2
    W1 --> CONTACTS
    W1 --> OPPS
    W1 --> CONV
    W1 --> SHEETS
    W2 --> CONTACTS
    W2 --> CONV
    W2 --> TASKS
    W2 --> SHEETS
    W1 -.->|on failure| W3
    W2 -.->|on failure| W3
    W3 --> SHEETS
    W3 --> SLACK
    W1 -->|failure branch| SLACK
```

## ASCII diagram

```
  Lead form / funnel                Phone system / GHL
         │                                  │
         ▼ POST /webhook/new-lead           ▼ POST /webhook/missed-call
  ┌──────────────────────────┐     ┌──────────────────────────────┐
  │ Workflow 1: New Lead     │     │ Workflow 2: Missed Call      │
  │ validate → upsert → opp  │     │ validate → upsert → SMS      │
  │ → WhatsApp → Contacted   │     │ → task → sheet log           │
  │ → sheet → wait 15 min    │     └──────────────┬───────────────┘
  │ → reply? Qualified :     │                    │
  │   reminder SMS           │                    ▼
  └──────┬───────────────────┘     ┌──────────────────────────────┐
         │                         │ Workflow 3: Error Handler    │
         ▼                         │ Error Trigger → dead-letter  │
  ┌──────────────┐                 │ sheet → Slack alert          │
  │ GHL API      │                 └──────────────────────────────┘
  │ contacts,    │
  │ opportunities│   ┌────────────────────┐    ┌──────────────┐
  │ conversations│   │ Google Sheets      │    │ Slack #alerts│
  │ tasks        │   │ Leads, missed_calls│    │ failure msgs │
  └──────────────┘   │ dead_letter        │    └──────────────┘
                     └────────────────────┘
```

## Workflow 1 — New Lead (`workflows/lead-automation.json`, 22 nodes)

| # | Node | Type | What it does |
|---|---|---|---|
| 1 | Webhook — New Lead | Webhook (POST `/new-lead`) | Entry point; answers 200 immediately so the caller never waits on the 15-min Wait |
| 2 | Validate Lead | Code | Needs firstName + phone or email, else `valid=false` |
| 3 | Is Lead Valid? | IF | False → Log Invalid Lead (dead-letter); true → continue |
| 4 | Normalize Lead | Set | Trims, lowercases email, strips phone formatting |
| 5 | GHL — Upsert Contact | HTTP POST `/v1/contacts/` | Creates or updates the contact (dedupes by phone/email) |
| 6 | Contact Saved OK? | IF | Contact id present? False → dead-letter + Slack alert |
| 7 | GHL — Create Opportunity | HTTP POST `/v1/opportunities/` | Opportunity in "Lead Pipeline", stage "New" |
| 8 | Send WhatsApp Follow-up | HTTP POST `/v1/conversations/messages` | First follow-up, in the lead's channel (WhatsApp/SMS) |
| 9 | GHL — Move to Contacted | HTTP PUT `/v1/opportunities/{id}` | Stage → "Contacted" |
| 10 | Log Lead to Sheet | Google Sheets | Row in `Leads`, status "follow-up sent" |
| 11 | Wait 15 Minutes | Wait | `FOLLOW_UP_DELAY_MINUTES` env var (default 15) |
| 12 | Check for Reply | HTTP GET `/v1/conversations/{contactId}/messages` | Fetches the conversation |
| 13 | Has the Lead Replied? + Replied? | Code + IF | Any inbound message? |
| 14a | Send Reminder SMS | HTTP POST messages | Reminder SMS (no-reply branch) |
| 14b | Log Reminder to Sheet | Google Sheets | Row, status "reminder sent (no reply)" |
| 15a | Log Reply to Sheet | Google Sheets | Row, status "replied" |
| 15b | GHL — Move to Qualified | HTTP PUT | Stage → "Qualified" |

## Workflow 2 — Missed Call (`workflows/missed-call-textback.json`, 9 nodes)

| # | Node | Type | What it does |
|---|---|---|---|
| 1 | Webhook — Missed Call | Webhook (POST `/missed-call`) | Entry point |
| 2 | Validate Caller | Code | Needs a phone number |
| 3 | Has Phone Number? | IF | False → dead-letter; true → continue |
| 4 | GHL — Find or Create Contact | HTTP POST `/v1/contacts/` | Upsert, source "missed-call" |
| 5 | Send Auto Text-Back | HTTP POST messages (SMS) | "Sorry we missed your call…" |
| 6 | Create Follow-up Task | HTTP POST `/v1/tasks` | "Call back missed call", due in 1 hour |
| 7 | Log Missed Call to Sheet | Google Sheets | Row in `missed_calls` |

## Workflow 3 — Error Handler (`workflows/error-handler.json`, 5 nodes)

| # | Node | Type | What it does |
|---|---|---|---|
| 1 | Error Trigger | Error Trigger | Runs when a workflow with this as its Error Workflow fails |
| 2 | Format Error | Code | Extracts workflow, node, message, timestamp |
| 3 | Log to Dead-Letter Sheet | Google Sheets | Row in `dead_letter` |
| 4 | Send Failure Alert | HTTP POST (Slack webhook) | Alert with workflow + node + error |

Set it as the Error Workflow in the Settings of workflows 1 and 2.

## Google Sheets layout

Three tabs. Create them once; the workflows append rows.

**Leads** — `timestamp | contact_id | first_name | phone | email | source | stage | status | notes`

**missed_calls** — `timestamp | contact_id | caller_name | phone | called_number | text_sent | task_created`

**dead_letter** — `timestamp | flow | reason | payload | error`

## Environment variables

| Variable | Example | Used by |
|---|---|---|
| `GHL_API_BASE_URL` | `https://services.leadconnectorhq.com` (or `http://localhost:8765` for the mock) | All GHL HTTP nodes |
| `GHL_API_KEY` | `YOUR_GHL_API_KEY` | Authorization header on GHL calls |
| `GHL_LOCATION_ID` | `YOUR_GHL_LOCATION_ID` | (reserved — location-scoped calls) |
| `GOOGLE_SHEET_ID` | `YOUR_GOOGLE_SHEET_ID` | All Google Sheets nodes |
| `SLACK_WEBHOOK_URL` | `https://hooks.slack.com/services/…` | Failure-alert nodes |
| `FOLLOW_UP_DELAY_MINUTES` | `15` | Wait node in Workflow 1 |

## Mock server API (for local testing)

The mock (`mock-server/mock_ghl.py`, stdlib only) implements the GHL
endpoints the workflows call, plus test helpers:

- `POST /v1/contacts/` — upsert (dedupe by phone/email)
- `GET /v1/pipelines` — the Lead Pipeline and its stages
- `POST /v1/opportunities/`, `PUT /v1/opportunities/<id>` — stages
- `POST /v1/conversations/messages` — send SMS/WhatsApp
- `GET /v1/conversations/<contactId>/messages` — read a conversation
- `POST /v1/conversations/messages/inbound` — simulate a reply
- `POST /v1/calls/missed`, `POST /v1/tasks`
- `POST /sheets/append`, `GET /sheets/<name>` — mock Google Sheets
  (also mirrored to CSV files in `mock-server/data/`)
- `POST /alerts`, `GET /alerts` — mock Slack
- `POST /control/fail` `{"endpoint": "/v1/contacts/", "times": 2}` —
  make the next N calls to an endpoint return HTTP 500 (retry testing)
- `POST /control/fail-always` / `POST /control/clear`
- `GET /state`, `POST /state/reset`

All `/v1/*` endpoints require `Authorization: Bearer <token>` (any
non-empty token is accepted), mirroring the real GHL API.
