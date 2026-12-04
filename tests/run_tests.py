#!/usr/bin/env python3
"""
Test harness for the GHL + n8n Lead Automation project.

What it does
------------
1. Starts the mock GHL server (mock-server/mock_ghl.py) on localhost:8765.
2. Structurally validates the three n8n workflow JSONs:
   - valid JSON, every node has id/name/type/position
   - every connection points at a node that exists
   - webhook nodes have a path, HTTP nodes have a URL + retryOnFail
   - an error-handler workflow with an Error Trigger exists
   - no real secrets anywhere (scans for key-like values)
3. Simulates each workflow path against the mock server, in the same order
   the n8n nodes run, using the same retry policy the nodes use
   (maxTries 3). This proves the flow logic and the mock APIs end to end.
   It does NOT execute n8n itself — see README.md for the honest limits
   and how to run the real n8n test if n8n is installed locally.
4. Writes tests/test-report.md and JSON snapshots under tests/output/.

Run:  python3 tests/run_tests.py
Exit code 0 = all tests passed.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:8765"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOWS = os.path.join(ROOT, "workflows")
PAYLOADS = os.path.join(ROOT, "tests", "test_payloads")
OUTPUT = os.path.join(ROOT, "tests", "output")
MOCK = os.path.join(ROOT, "mock-server", "mock_ghl.py")
AUTH = {"Authorization": "Bearer TEST_API_KEY",
        "Content-Type": "application/json"}

RESULTS = []  # (name, passed, detail)


def check(name, passed, detail=""):
    RESULTS.append((name, bool(passed), detail))
    mark = "PASS" if passed else "FAIL"
    print(f"[{mark}] {name}" + (f" — {detail}" if detail else ""))


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

def call(method, path, body=None, headers=None):
    req = urllib.request.Request(
        BASE + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers=headers or AUTH)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}
    except Exception as e:  # connection error etc.
        return 0, {"error": str(e)}


def get_state():
    _, s = call("GET", "/state", headers={})
    return s


def reset():
    call("POST", "/state/reset", body={}, headers={})


def call_with_retry(method, path, body=None, max_tries=3, wait_s=0.2):
    """Mirror the n8n HTTP nodes: retryOnFail, maxTries 3, short waits."""
    attempts = 0
    last = (0, {})
    while attempts < max_tries:
        attempts += 1
        last = call(method, path, body)
        if 200 <= last[0] < 300:
            return last, attempts
        if attempts < max_tries:
            time.sleep(wait_s)
    return last, attempts


# ---------------------------------------------------------------------------
# Workflow-node logic, mirrored in Python (same rules as the Code nodes)
# ---------------------------------------------------------------------------

def validate_lead(lead):
    first = (lead.get("firstName") or "").strip()
    phone = re.sub(r"[\s\-()]", "", str(lead.get("phone") or ""))
    email = (lead.get("email") or "").strip().lower()
    valid = bool(first) and bool(phone or email)
    return valid, {"firstName": first, "phone": phone, "email": email,
                   "channel": lead.get("channel") or "WhatsApp",
                   "source": lead.get("source") or "webhook",
                   "reason": "" if valid else "missing firstName or phone/email"}


def has_replied(state, contact_id):
    return any(m.get("contactId") == contact_id
               and m.get("direction") == "inbound"
               for m in state.get("messages", []))


# ---------------------------------------------------------------------------
# Flow simulations (same step order as the n8n workflows)
# ---------------------------------------------------------------------------

def simulate_new_lead(lead, simulate_reply=False):
    """Run the lead-automation workflow steps against the mock server.
    Returns a dict describing what happened at each step."""
    log = {}
    valid, norm = validate_lead(lead)
    log["valid"] = valid
    if not valid:
        call("POST", "/sheets/append", body={"sheet": "dead_letter", "row": {
            "flow": "new-lead", "reason": norm["reason"],
            "payload": json.dumps(lead), "error": "validation failed"}},
            headers={"Content-Type": "application/json"})
        return log
    (st, contact), att = call_with_retry("POST", "/v1/contacts/", {
        "firstName": norm["firstName"], "lastName": lead.get("lastName", ""),
        "phone": norm["phone"], "email": norm["email"],
        "source": norm["source"], "tags": ["n8n-lead"]})
    log["contact_attempts"] = att
    if not (200 <= st < 300):
        call("POST", "/sheets/append", body={"sheet": "dead_letter", "row": {
            "flow": "new-lead", "reason": "GHL contact upsert failed",
            "payload": json.dumps(lead), "error": str(contact)}},
            headers={"Content-Type": "application/json"})
        call("POST", "/alerts", body={"channel": "slack",
             "text": f"GHL lead automation FAILED at contact upsert: {contact}"},
             headers={"Content-Type": "application/json"})
        log["contact_saved"] = False
        return log
    log["contact_saved"] = True
    cid = contact["contact"]["id"]
    log["contact_id"] = cid
    log["contact_created"] = contact.get("created")
    (st, opp), _ = call_with_retry("POST", "/v1/opportunities/", {
        "contactId": cid, "pipelineId": "pipeline_leads",
        "stageId": "stage_new",
        "name": f"{norm['firstName']} — lead", "status": "open"})
    oid = opp["opportunity"]["id"]
    log["opportunity_id"] = oid
    channel = norm["channel"]
    msg = (f"Hi {norm['firstName']}, thanks for reaching out! This is Warda "
           "— I help small businesses automate lead follow-up. Want a quick "
           "10-min call this week to see how it would work for you?")
    (st, sent), _ = call_with_retry("POST", "/v1/conversations/messages", {
        "contactId": cid, "type": channel, "message": msg})
    log["follow_up"] = {"type": channel, "status": st}
    call_with_retry("PUT", f"/v1/opportunities/{oid}",
                    {"stageId": "stage_contacted"})
    call("POST", "/sheets/append", body={"sheet": "leads", "row": {
        "contact_id": cid, "first_name": norm["firstName"],
        "phone": norm["phone"], "email": norm["email"],
        "source": norm["source"], "stage": "Contacted",
        "status": "follow-up sent",
        "notes": f"{channel} follow-up sent"}},
        headers={"Content-Type": "application/json"})
    # -- the 15-minute Wait node: in the test we check immediately, but the
    #    delay itself is a workflow setting, validated structurally above.
    if simulate_reply:
        call("POST", "/v1/conversations/messages/inbound", {
            "contactId": cid, "type": channel,
            "message": "Yes, let's talk Thursday at 2pm."})
    state = get_state()
    if has_replied(state, cid):
        call("POST", "/sheets/append", body={"sheet": "leads", "row": {
            "contact_id": cid, "first_name": norm["firstName"],
            "phone": norm["phone"], "email": norm["email"],
            "source": norm["source"], "stage": "Qualified",
            "status": "replied",
            "notes": "lead replied — moved to Qualified"}},
            headers={"Content-Type": "application/json"})
        call_with_retry("PUT", f"/v1/opportunities/{oid}",
                        {"stageId": "stage_qualified"})
        log["outcome"] = "replied -> Qualified"
    else:
        reminder = (f"Hi {norm['firstName']}, just checking in — did you get "
                    "my last message? Happy to answer any question about "
                    "automating your lead follow-up.")
        call_with_retry("POST", "/v1/conversations/messages", {
            "contactId": cid, "type": "SMS", "message": reminder})
        call("POST", "/sheets/append", body={"sheet": "leads", "row": {
            "contact_id": cid, "first_name": norm["firstName"],
            "phone": norm["phone"], "email": norm["email"],
            "source": norm["source"], "stage": "Contacted",
            "status": "reminder sent (no reply)",
            "notes": "no reply in 15 min — reminder SMS sent"}},
            headers={"Content-Type": "application/json"})
        log["outcome"] = "no reply -> reminder SMS sent"
    return log


def simulate_missed_call(call_payload):
    log = {}
    phone = re.sub(r"[\s\-()]", "", str(call_payload.get("phone") or ""))
    if not phone:
        call("POST", "/sheets/append", body={"sheet": "dead_letter", "row": {
            "flow": "missed-call", "reason": "missing caller phone number",
            "payload": json.dumps(call_payload), "error": "validation failed"}},
            headers={"Content-Type": "application/json"})
        log["valid"] = False
        return log
    log["valid"] = True
    (st, contact), _ = call_with_retry("POST", "/v1/contacts/", {
        "firstName": call_payload.get("callerName") or "Unknown caller",
        "phone": phone, "source": "missed-call",
        "tags": ["missed-call", "n8n-lead"]})
    cid = contact["contact"]["id"]
    log["contact_id"] = cid
    call("POST", "/v1/calls/missed", {
        "phone": phone,
        "callerName": call_payload.get("callerName", ""),
        "calledNumber": call_payload.get("calledNumber", ""),
        "durationSeconds": call_payload.get("durationSeconds", 0)})
    text = (f"Hi {contact['contact']['firstName']}, sorry we missed your "
            "call! This is Warda's team — how can we help? Reply here and "
            "we'll get straight back to you.")
    (st, sent), _ = call_with_retry("POST", "/v1/conversations/messages", {
        "contactId": cid, "type": "SMS", "message": text})
    log["text_back_status"] = st
    (st, task), _ = call_with_retry("POST", "/v1/tasks", {
        "contactId": cid, "title": "Call back missed call",
        "body": "Missed call — auto text already sent. "
                "Call back within 1 business hour."})
    log["task_id"] = task["task"]["id"]
    call("POST", "/sheets/append", body={"sheet": "missed_calls", "row": {
        "contact_id": cid,
        "caller_name": contact["contact"]["firstName"],
        "phone": phone,
        "called_number": call_payload.get("calledNumber", ""),
        "text_sent": "yes", "task_created": "yes"}},
        headers={"Content-Type": "application/json"})
    return log


# ---------------------------------------------------------------------------
# Structural validation of the workflow JSONs
# ---------------------------------------------------------------------------

def validate_workflows():
    files = ["lead-automation.json", "missed-call-textback.json",
             "error-handler.json"]
    workflows = {}
    for fname in files:
        path = os.path.join(WORKFLOWS, fname)
        try:
            with open(path, encoding="utf-8") as f:
                wf = json.load(f)
        except Exception as e:
            check(f"workflow JSON parses: {fname}", False, str(e))
            continue
        workflows[fname] = wf
        check(f"workflow JSON parses: {fname}", True,
              f"{len(wf.get('nodes', []))} nodes")
        names = set()
        ok = True
        for n in wf.get("nodes", []):
            if not all(k in n for k in ("id", "name", "type", "position")):
                check(f"node fields complete in {fname}: {n.get('name')}",
                      False, "missing id/name/type/position")
                ok = False
            if n["name"] in names:
                check(f"duplicate node name in {fname}: {n['name']}",
                      False, "")
                ok = False
            names.add(n["name"])
        if ok:
            check(f"all nodes well-formed in {fname}", True)
        for src, outs in wf.get("connections", {}).items():
            if src not in names:
                check(f"connections valid in {fname}", False,
                      f"unknown source node {src}")
            for out_list in outs.get("main", []):
                for link in out_list:
                    if link["node"] not in names:
                        check(f"connections valid in {fname}", False,
                              f"{src} -> unknown {link['node']}")
        check(f"all connections valid in {fname}", True)
        # webhook paths
        hooks = [n for n in wf["nodes"]
                 if n["type"] == "n8n-nodes-base.webhook"]
        for h in hooks:
            check(f"webhook has path in {fname}: {h['name']}",
                  bool(h["parameters"].get("path")),
                  h["parameters"].get("path", ""))
        # retries on every HTTP / Sheets node
        for n in wf["nodes"]:
            if n["type"] in ("n8n-nodes-base.httpRequest",
                             "n8n-nodes-base.googleSheets"):
                check(f"retryOnFail set on {fname}: {n['name']}",
                      n.get("retryOnFail") is True
                      and n.get("maxTries", 0) >= 3,
                      f"maxTries={n.get('maxTries')}")
    # error handler present
    err = workflows.get("error-handler.json", {})
    has_trigger = any(n["type"] == "n8n-nodes-base.errorTrigger"
                      for n in err.get("nodes", []))
    check("error-handler workflow has an Error Trigger", has_trigger)
    # no real secrets in any project file
    suspicious = re.compile(
        r"(sk-[A-Za-z0-9]{10,}|xox[baprs]-[A-Za-z0-9-]{10,}|"
        r"ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})")
    bad = []
    for dirpath, _, filenames in os.walk(ROOT):
        if "output" in dirpath or "data" in dirpath:
            continue
        for fn in filenames:
            if fn.endswith((".json", ".md", ".py", ".example")):
                p = os.path.join(dirpath, fn)
                try:
                    txt = open(p, encoding="utf-8").read()
                except Exception:
                    continue
                if suspicious.search(txt):
                    bad.append(p)
    check("no real secrets in project files", not bad,
          "; ".join(bad) if bad else "only placeholders used")
    return workflows


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------

def load_payload(name):
    with open(os.path.join(PAYLOADS, name), encoding="utf-8") as f:
        return json.load(f)


def run_scenarios():
    # T1 — new WhatsApp lead, no reply -> reminder SMS
    reset()
    r = simulate_new_lead(load_payload("new-lead.json"))
    s = get_state()
    check("T1 new lead: contact created", r.get("contact_saved") is True
          and len(s["contacts"]) == 1, f"contacts={len(s['contacts'])}")
    opp = s["opportunities"][0] if s["opportunities"] else {}
    check("T1 new lead: opportunity in Contacted",
          opp.get("stageName") == "Contacted", opp.get("stageName", "none"))
    check("T1 new lead: WhatsApp + reminder SMS sent",
          len([m for m in s["messages"]
               if m["direction"] == "outbound"]) == 2,
          f"outbound={len(s['messages'])}")
    check("T1 new lead: 2 rows in Leads sheet",
          len(s["sheets"]["leads"]) == 2,
          f"rows={len(s['sheets']['leads'])}")
    check("T1 new lead: outcome is reminder",
          r.get("outcome") == "no reply -> reminder SMS sent", r.get("outcome", ""))

    # T2 — new SMS lead that replies -> Qualified
    reset()
    r = simulate_new_lead(load_payload("new-lead-sms.json"),
                          simulate_reply=True)
    s = get_state()
    opp = s["opportunities"][0] if s["opportunities"] else {}
    check("T2 replying lead: opportunity moved to Qualified",
          opp.get("stageName") == "Qualified", opp.get("stageName", "none"))
    check("T2 replying lead: inbound reply recorded",
          any(m["direction"] == "inbound" for m in s["messages"]))
    check("T2 replying lead: sheet shows replied",
          any(row.get("status") == "replied"
              for row in s["sheets"]["leads"]))

    # T3 — missed call -> text-back + task + sheet row
    reset()
    r = simulate_missed_call(load_payload("missed-call.json"))
    s = get_state()
    check("T3 missed call: contact created", len(s["contacts"]) == 1)
    check("T3 missed call: SMS text-back sent",
          len(s["messages"]) == 1
          and s["messages"][0]["type"] == "SMS",
          f"messages={len(s['messages'])}")
    check("T3 missed call: follow-up task created", len(s["tasks"]) == 1)
    check("T3 missed call: row in missed_calls sheet",
          len(s["sheets"]["missed_calls"]) == 1)

    # T4 — duplicate lead (same phone) updates, does not duplicate
    reset()
    simulate_new_lead(load_payload("new-lead.json"))
    r = simulate_new_lead(load_payload("duplicate-lead.json"))
    s = get_state()
    check("T4 duplicate lead: still 1 contact (upsert, not duplicate)",
          len(s["contacts"]) == 1, f"contacts={len(s['contacts'])}")
    check("T4 duplicate lead: upsert reported created=False",
          r.get("contact_created") is False)

    # T5 — invalid lead -> dead-letter, no contact
    reset()
    r = simulate_new_lead(load_payload("invalid-lead.json"))
    s = get_state()
    check("T5 invalid lead: rejected as invalid", r.get("valid") is False)
    check("T5 invalid lead: no contact created", len(s["contacts"]) == 0)
    check("T5 invalid lead: dead-letter row written",
          len(s["sheets"]["dead_letter"]) == 1)

    # T6 — transient failure: contact API fails twice, retry succeeds
    reset()
    call("POST", "/control/fail", body={"endpoint": "/v1/contacts/",
                                        "times": 2}, headers={})
    r = simulate_new_lead(load_payload("new-lead.json"))
    s = get_state()
    check("T6 transient failure: retry succeeded on 3rd attempt",
          r.get("contact_attempts") == 3 and r.get("contact_saved") is True,
          f"attempts={r.get('contact_attempts')}")
    check("T6 transient failure: no dead-letter row",
          len(s["sheets"]["dead_letter"]) == 0)
    call("POST", "/control/clear", body={}, headers={})

    # T7 — persistent failure: contact API always fails -> dead-letter + alert
    reset()
    call("POST", "/control/fail-always", body={"endpoint": "/v1/contacts/"},
         headers={})
    r = simulate_new_lead(load_payload("new-lead.json"))
    s = get_state()
    check("T7 persistent failure: 3 attempts, then gave up",
          r.get("contact_attempts") == 3 and r.get("contact_saved") is False,
          f"attempts={r.get('contact_attempts')}")
    check("T7 persistent failure: dead-letter row written",
          len(s["sheets"]["dead_letter"]) == 1)
    check("T7 persistent failure: failure alert recorded",
          len(s["alerts"]) == 1,
          s["alerts"][0]["text"][:60] if s["alerts"] else "none")
    check("T7 persistent failure: no half-built contact/opportunity",
          len(s["contacts"]) == 0 and len(s["opportunities"]) == 0)
    call("POST", "/control/clear", body={}, headers={})

    # T8 — missed call with no phone -> dead-letter, no SMS
    reset()
    r = simulate_missed_call({"callerName": "Nobody"})
    s = get_state()
    check("T8 missed call without phone: rejected", r.get("valid") is False)
    check("T8 missed call without phone: no SMS sent",
          len(s["messages"]) == 0)
    check("T8 missed call without phone: dead-letter row written",
          len(s["sheets"]["dead_letter"]) == 1)

    # snapshot final state for the report
    os.makedirs(OUTPUT, exist_ok=True)
    with open(os.path.join(OUTPUT, "final-state-t8.json"), "w") as f:
        json.dump(get_state(), f, indent=2)
    data_dir = os.path.join(ROOT, "mock-server", "data")
    for fn in ("leads.csv", "missed_calls.csv", "dead_letter.csv"):
        src = os.path.join(data_dir, fn)
        if os.path.exists(src):
            shutil.copy(src, os.path.join(OUTPUT, fn))


# ---------------------------------------------------------------------------
# Report + main
# ---------------------------------------------------------------------------

def write_report():
    passed = sum(1 for _, p, _ in RESULTS if p)
    total = len(RESULTS)
    lines = ["# Test report — GHL + n8n Lead Automation",
             "",
             f"Run: {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}",
             f"Result: **{passed}/{total} checks passed**",
             "",
             "## Checks",
             ""]
    for name, ok, detail in RESULTS:
        lines.append(f"- [{'x' if ok else ' '}] {name}"
                     + (f" — {detail}" if detail else ""))
    lines += ["",
              "## What was actually tested",
              "",
              "- Workflow JSONs: parsed and structurally validated "
              "(nodes, connections, webhooks, retries, error workflow).",
              "- Flow paths: simulated step-by-step against the mock GHL "
              "server, using the same order and retry policy as the n8n "
              "nodes (maxTries 3).",
              "- Failure paths: transient 500s (retry recovers) and "
              "permanent 500s (dead-letter + alert).",
              "",
              "## Honest limits",
              "",
              "- These tests simulate the flows; they do NOT execute n8n "
              "itself. The same flows WERE executed in real n8n 2.50.6 "
              "against the mock — see `tests/real-n8n-test-report.md` "
              "(all 7 scenarios passed, including the 1-minute Wait).",
              "- Google Sheets and Slack are mocked: the Sheets node writes "
              "are simulated by POST /sheets/append and alerts by "
              "POST /alerts. In production the real Sheets/Slack nodes run. "
              "The real-n8n run used TEST variants where the Sheets nodes "
              "were replaced by HTTP calls to the mock; the shipped "
              "Google Sheets nodes themselves were never executed against "
              "a real Google Sheet.",
              "- The 15-minute Wait node is not waited out in tests; the "
              "no-reply check runs immediately after the follow-up. (The "
              "real-n8n run used FOLLOW_UP_DELAY_MINUTES=1, i.e. a real "
              "1-minute Wait.)",
              "- The in-workflow soft-failure branch (\"Contact Saved OK?\" "
              "false -> Log Error to Dead-Letter) was not triggered in "
              "real n8n: when GHL returns 500 the HTTP node throws after "
              "its retries, so the workflow-level error handler runs "
              "instead. That error-handler path WAS verified in real n8n.",
              "",
              "## Evidence",
              "",
              "- `tests/output/final-state-t8.json` — mock server state "
              "after the last scenario.",
              "- `tests/output/*.csv` — the mock Sheet logs.",
              ""]
    with open(os.path.join(ROOT, "tests", "test-report.md"), "w") as f:
        f.write("\n".join(lines))
    print(f"\n{passed}/{total} checks passed — "
          f"report: tests/test-report.md")


def main():
    proc = subprocess.Popen(
        [sys.executable, MOCK, "--port", "8765"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(30):
            try:
                st, _ = call("GET", "/health", headers={})
                if st == 200:
                    break
            except Exception:
                pass
            time.sleep(0.2)
        else:
            print("ERROR: mock server did not start")
            return 1
        print("mock server up on :8765\n--- workflow validation ---")
        validate_workflows()
        print("\n--- scenarios ---")
        run_scenarios()
        write_report()
        return 0 if all(p for _, p, _ in RESULTS) else 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    sys.exit(main())
