# Demo script — GHL + n8n Lead Automation (5 minutes)

Audience: a prospective client on a call, or a screen recording for the
Upwork portfolio. No real GHL account needed — everything below runs
against the included mock server.

## 0. Before you start (30 seconds)

```bash
cd ghl-n8n-lead-automation
python3 mock-server/mock_ghl.py --port 8765
# in a second terminal:
python3 tests/run_tests.py        # proves it works: 59/59 checks passed
```

Show `tests/test-report.md` on screen for 5 seconds — it is the proof.

## 1. A new lead arrives (1 minute)

Show the payload (`tests/test_payloads/new-lead.json`):

```json
{"firstName": "Ayesha", "phone": "+92 300 1234567",
 "email": "ayesha@example.com", "source": "website-form"}
```

Say: *"Ayesha fills in the website form. In n8n, the webhook fires."*
Walk the workflow on screen (Workflow 1): validate → GHL contact upsert →
opportunity in "New" → WhatsApp follow-up → pipeline "Contacted" → Sheet log.

Then show the result in the mock state:

```bash
curl -s http://localhost:8765/state | python3 -m json.tool
```

Point at: 1 contact, 1 opportunity in **Contacted**, 1 outbound WhatsApp
message, 1 row in the Leads sheet. (Real run: see
`demo/sample-output/demo-state.json`.)

## 2. She doesn't reply — the reminder fires (1 minute)

Say: *"15 minutes pass, no reply. The workflow checks the conversation,
finds nothing inbound, and sends a reminder SMS — automatically."*

Show the second outbound message and the second Sheet row with status
`reminder sent (no reply)`.

## 3. A lead who DOES reply (1 minute)

Run the SMS lead and simulate her reply:

```bash
# (covered by test T2 — show the test output instead of re-running)
python3 tests/run_tests.py 2>&1 | grep -A0 "T2 replying lead"
```

Say: *"When a lead replies, the opportunity moves to Qualified on its own —
no one has to drag cards around in the CRM."*

## 4. A missed call (1 minute)

Show the payload (`tests/test_payloads/missed-call.json`) and say:
*"Someone calls while you're busy. The system texts them back in seconds
and creates a call-back task, so the lead never thinks you ignored them."*

Show: 1 SMS text-back, 1 follow-up task, 1 row in `missed_calls`.

## 5. When things break (1 minute — the selling point)

```bash
# make the GHL contact API fail twice, then watch the retry recover
curl -X POST http://localhost:8765/control/fail \
  -H "Content-Type: application/json" \
  -d '{"endpoint":"/v1/contacts/","times":2}'
python3 tests/run_tests.py 2>&1 | grep "T6"
```

Say: *"The API failed twice. The workflow retried and the lead still went
through — nothing was lost. And if it fails for good, it lands in the
dead-letter sheet and I get a Slack alert."* Show test T7's result.

## Close (15 seconds)

*"That's the whole system: every lead answered in minutes, every missed
call texted back, every failure logged and alerted. It runs on your own
GoHighLevel account — you own the workflows, the data, and the sheets."*
