#!/usr/bin/env python3
"""
Mock GoHighLevel (GHL) API server + mock Google Sheets + mock Slack alert sink.

Purpose
-------
Lets you run and test the n8n workflows in this project WITHOUT a real
GoHighLevel account, Twilio account, Google account or Slack workspace.
The n8n workflows point their HTTP Request nodes at this server by setting
GHL_API_BASE_URL to http://localhost:8765 (see .env.example).

Only the Python standard library is used — no pip installs needed:
    python3 mock-server/mock_ghl.py --port 8765

Endpoints (all JSON)
--------------------
  GET  /health                                   -> {"status": "ok", ...}
  POST /v1/contacts/                             -> upsert contact (by phone/email)
  GET  /v1/contacts/<id>
  GET  /v1/contacts/search?phone=... / ?email=...
  GET  /v1/pipelines                             -> pipelines + stages
  POST /v1/opportunities/                        -> create opportunity
  PUT  /v1/opportunities/<id>                    -> move stage / change status
  GET  /v1/opportunities/<id>
  POST /v1/conversations/messages                -> send SMS / WhatsApp message
  GET  /v1/conversations/<contactId>/messages    -> messages for a contact
  POST /v1/conversations/messages/inbound        -> simulate an inbound reply
  POST /v1/calls/missed                         -> record a missed call
  POST /v1/tasks                                 -> create a follow-up task
  POST /sheets/append                            -> append a row (mock Google Sheets)
  GET  /sheets/<name>                            -> rows of a sheet
  POST /alerts                                   -> record an alert (mock Slack)
  GET  /alerts
  POST /control/fail                             -> {"endpoint": "/v1/contacts/", "times": 2}
                                                    next N calls to that endpoint return HTTP 500
  POST /control/fail-always                      -> {"endpoint": "..."} permanent 500 until cleared
  POST /control/clear                            -> clear all failure rules
  GET  /state                                    -> full server state (for tests)
  POST /state/reset                              -> wipe all state

Auth: every /v1/* endpoint expects an `Authorization: Bearer <token>` header,
like the real GHL API. Any non-empty token is accepted; a missing one gets
HTTP 401. Use a placeholder such as YOUR_GHL_API_KEY.

Sheet rows are also written to CSV files under mock-server/data/ so you can
inspect them like a real spreadsheet: leads.csv, missed_calls.csv,
dead_letter.csv.
"""

import argparse
import csv
import json
import os
import re
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

# ---------------------------------------------------------------------------
# In-memory state (plus CSV mirrors for the "sheets")
# ---------------------------------------------------------------------------

DEFAULT_PIPELINE = {
    "id": "pipeline_leads",
    "name": "Lead Pipeline",
    "stages": [
        {"id": "stage_new", "name": "New"},
        {"id": "stage_contacted", "name": "Contacted"},
        {"id": "stage_qualified", "name": "Qualified"},
        {"id": "stage_booked", "name": "Booked"},
        {"id": "stage_won", "name": "Won"},
        {"id": "stage_lost", "name": "Lost"},
    ],
}

STATE = {
    "contacts": {},        # id -> contact dict
    "opportunities": {},   # id -> opportunity dict
    "messages": [],        # list of message dicts
    "calls": [],           # missed-call records
    "tasks": [],           # follow-up tasks
    "sheets": {"leads": [], "missed_calls": [], "dead_letter": []},
    "alerts": [],
    "fail_rules": [],      # [{"endpoint": str, "times": int|None}]
    "counters": {"contact": 0, "opportunity": 0, "message": 0},
}

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
SHEET_COLUMNS = {
    "leads": ["timestamp", "contact_id", "first_name", "phone", "email",
              "source", "stage", "status", "notes"],
    "missed_calls": ["timestamp", "contact_id", "caller_name", "phone",
                     "called_number", "text_sent", "task_created"],
    "dead_letter": ["timestamp", "flow", "reason", "payload", "error"],
}


def new_id(prefix):
    STATE["counters"][prefix] = STATE["counters"].get(prefix, 0) + 1
    return f"{prefix}_{STATE['counters'][prefix]:04d}_{uuid.uuid4().hex[:6]}"


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def normalise_phone(phone):
    """Keep the main number and normalise international prefixes."""
    if not phone:
        return ""
    phone = str(phone).strip()
    phone = re.sub(r"(?i)(?:ext(?:ension)?\.?|x)\s*\d+$", "", phone)
    digits = re.sub(r"[^0-9]", "", phone)
    if not digits:
        return ""
    if phone.startswith("+"):
        return "+" + digits
    if digits.startswith("00"):
        return "+" + digits[2:] if digits[2:] else ""
    return digits


def append_sheet(name, row):
    """Append a row to an in-memory sheet and mirror it to a CSV file."""
    sheet = STATE["sheets"].setdefault(name, [])
    full = {"timestamp": now_iso()}
    for col in SHEET_COLUMNS.get(name, []):
        if col != "timestamp":
            full[col] = row.get(col, "")
    # Keep any extra keys too, so nothing is silently dropped.
    for k, v in row.items():
        if k not in full:
            full[k] = v
    sheet.append(full)
    path = os.path.join(DATA_DIR, f"{name}.csv")
    os.makedirs(DATA_DIR, exist_ok=True)
    write_header = not os.path.exists(path)
    cols = SHEET_COLUMNS.get(name, list(full.keys()))
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        if write_header:
            w.writeheader()
        w.writerow({c: full.get(c, "") for c in cols})
    return full


def find_contact(phone=None, email=None):
    phone = normalise_phone(phone) if phone else ""
    email = (email or "").strip().lower()
    for c in STATE["contacts"].values():
        if phone and c.get("phone") == phone:
            return c
        if email and c.get("email", "").lower() == email:
            return c
    return None


def should_fail(path):
    """Return True if a failure rule matches this path (and consume one use)."""
    for rule in list(STATE["fail_rules"]):
        if path.startswith(rule["endpoint"]):
            if rule.get("times") is None:
                return True  # fail forever until cleared
            if rule["times"] > 0:
                rule["times"] -= 1
                return True
    return False


# ---------------------------------------------------------------------------
# HTTP handler
# ---------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    # -- helpers ------------------------------------------------------------
    def log_message(self, fmt, *args):
        sys.stderr.write("[mock-ghl] %s %s\n" % (self.command, self.path))

    def _send(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            return {"_raw": raw.decode("utf-8", "replace")}

    def _auth_ok(self):
        auth = self.headers.get("Authorization", "")
        return auth.startswith("Bearer ") and len(auth) > 7

    def _check_failure(self, path):
        if should_fail(path):
            self._send(500, {"error": "Simulated upstream failure",
                             "message": "Mock GHL is failing this endpoint on purpose "
                                        "(see POST /control/fail)."})
            return True
        return False

    # -- routing ------------------------------------------------------------
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/health":
            return self._send(200, {"status": "ok", "service": "mock-ghl",
                                    "time": now_iso()})

        if path == "/state":
            return self._send(200, {
                "contacts": list(STATE["contacts"].values()),
                "opportunities": list(STATE["opportunities"].values()),
                "messages": STATE["messages"],
                "calls": STATE["calls"],
                "tasks": STATE["tasks"],
                "sheets": STATE["sheets"],
                "alerts": STATE["alerts"],
            })

        if path == "/alerts":
            return self._send(200, {"alerts": STATE["alerts"]})

        if path == "/v1/pipelines":
            return self._send(200, {"pipelines": [DEFAULT_PIPELINE]})

        if path.startswith("/v1/contacts/search"):
            phone = (query.get("phone") or [""])[0]
            email = (query.get("email") or [""])[0]
            c = find_contact(phone, email)
            return self._send(200, {"contact": c})

        m = re.match(r"^/v1/contacts/([^/]+)$", path)
        if m:
            c = STATE["contacts"].get(m.group(1))
            if not c:
                return self._send(404, {"error": "Contact not found"})
            return self._send(200, {"contact": c})

        m = re.match(r"^/v1/opportunities/([^/]+)$", path)
        if m:
            o = STATE["opportunities"].get(m.group(1))
            if not o:
                return self._send(404, {"error": "Opportunity not found"})
            return self._send(200, {"opportunity": o})

        m = re.match(r"^/v1/conversations/([^/]+)/messages$", path)
        if m:
            contact_id = m.group(1)
            msgs = [x for x in STATE["messages"]
                    if x.get("contactId") == contact_id]
            return self._send(200, {"messages": msgs})

        m = re.match(r"^/sheets/([^/]+)$", path)
        if m:
            name = m.group(1)
            return self._send(200, {"sheet": name,
                                    "rows": STATE["sheets"].get(name, [])})

        return self._send(404, {"error": "Unknown endpoint", "path": path})

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        body = self._read_json()

        # -- test-control endpoints (no auth needed) ------------------------
        if path == "/control/fail":
            STATE["fail_rules"].append({
                "endpoint": body.get("endpoint", ""),
                "times": body.get("times", 1),
            })
            return self._send(200, {"ok": True, "fail_rules": STATE["fail_rules"]})

        if path == "/control/fail-always":
            STATE["fail_rules"].append({
                "endpoint": body.get("endpoint", ""), "times": None})
            return self._send(200, {"ok": True, "fail_rules": STATE["fail_rules"]})

        if path == "/control/clear":
            STATE["fail_rules"] = []
            return self._send(200, {"ok": True})

        if path == "/state/reset":
            STATE["contacts"] = {}
            STATE["opportunities"] = {}
            STATE["messages"] = []
            STATE["calls"] = []
            STATE["tasks"] = []
            STATE["sheets"] = {"leads": [], "missed_calls": [], "dead_letter": []}
            STATE["alerts"] = []
            STATE["fail_rules"] = []
            STATE["counters"] = {"contact": 0, "opportunity": 0, "message": 0}
            for name in SHEET_COLUMNS:
                p = os.path.join(DATA_DIR, f"{name}.csv")
                if os.path.exists(p):
                    os.remove(p)
            return self._send(200, {"ok": True, "state": "reset"})

        # -- everything under /v1 needs a Bearer token, like real GHL ------
        if path.startswith("/v1/") and not self._auth_ok():
            return self._send(401, {"error": "Unauthorized",
                                    "message": "Missing or invalid Bearer token. "
                                               "Send Authorization: Bearer YOUR_GHL_API_KEY"})

        if self._check_failure(path):
            return None  # response already sent by _check_failure

        # -- contacts: upsert ----------------------------------------------
        if path == "/v1/contacts/":
            first = (body.get("firstName") or "").strip()
            phone = normalise_phone(body.get("phone"))
            email = (body.get("email") or "").strip().lower()
            if not first or (not phone and not email):
                return self._send(400, {"error": "firstName and phone or email "
                                                 "are required"})
            existing = find_contact(phone, email)
            if existing:
                existing.update({
                    "firstName": first,
                    "lastName": (body.get("lastName") or "").strip(),
                    "phone": phone or existing.get("phone", ""),
                    "email": email or existing.get("email", ""),
                    "source": body.get("source", existing.get("source", "")),
                    "tags": sorted(set(existing.get("tags", []) +
                                       (body.get("tags") or []))),
                    "updatedAt": now_iso(),
                })
                return self._send(200, {"contact": existing, "created": False})
            contact = {
                "id": new_id("contact"),
                "firstName": first,
                "lastName": (body.get("lastName") or "").strip(),
                "phone": phone,
                "email": email,
                "source": body.get("source", ""),
                "tags": body.get("tags") or [],
                "createdAt": now_iso(),
                "updatedAt": now_iso(),
            }
            STATE["contacts"][contact["id"]] = contact
            return self._send(201, {"contact": contact, "created": True})

        # -- opportunities ---------------------------------------------------
        if path == "/v1/opportunities/":
            contact_id = body.get("contactId")
            if contact_id not in STATE["contacts"]:
                return self._send(404, {"error": "Contact not found",
                                        "contactId": contact_id})
            stage_id = body.get("stageId", "stage_new")
            stage = next((s for s in DEFAULT_PIPELINE["stages"]
                          if s["id"] == stage_id), None)
            if not stage:
                return self._send(400, {"error": f"Unknown stage {stage_id}"})
            opp = {
                "id": new_id("opportunity"),
                "contactId": contact_id,
                "pipelineId": body.get("pipelineId", DEFAULT_PIPELINE["id"]),
                "stageId": stage_id,
                "stageName": stage["name"],
                "name": body.get("name") or
                        f"{STATE['contacts'][contact_id]['firstName']} — lead",
                "status": body.get("status", "open"),
                "createdAt": now_iso(),
                "updatedAt": now_iso(),
            }
            STATE["opportunities"][opp["id"]] = opp
            return self._send(201, {"opportunity": opp})

        # -- conversations: send a message -----------------------------------
        if path == "/v1/conversations/messages":
            contact_id = body.get("contactId")
            if contact_id not in STATE["contacts"]:
                return self._send(404, {"error": "Contact not found",
                                        "contactId": contact_id})
            msg_type = body.get("type", "SMS")
            if msg_type not in ("SMS", "WhatsApp"):
                return self._send(400, {"error": "type must be SMS or WhatsApp"})
            if not body.get("message"):
                return self._send(400, {"error": "message text is required"})
            msg = {
                "id": new_id("message"),
                "contactId": contact_id,
                "type": msg_type,
                "direction": "outbound",
                "message": body["message"],
                "status": "delivered",
                "createdAt": now_iso(),
            }
            STATE["messages"].append(msg)
            return self._send(201, {"messageId": msg["id"], "message": msg})

        if path == "/v1/conversations/messages/inbound":
            contact_id = body.get("contactId")
            if contact_id not in STATE["contacts"]:
                return self._send(404, {"error": "Contact not found"})
            msg = {
                "id": new_id("message"),
                "contactId": contact_id,
                "type": body.get("type", "SMS"),
                "direction": "inbound",
                "message": body.get("message", ""),
                "status": "received",
                "createdAt": now_iso(),
            }
            STATE["messages"].append(msg)
            return self._send(201, {"message": msg})

        # -- missed calls -----------------------------------------------------
        if path == "/v1/calls/missed":
            phone = normalise_phone(body.get("phone"))
            if not phone:
                return self._send(400, {"error": "phone is required"})
            call = {
                "id": f"call_{uuid.uuid4().hex[:8]}",
                "phone": phone,
                "callerName": body.get("callerName", ""),
                "calledNumber": normalise_phone(body.get("calledNumber")),
                "durationSeconds": body.get("durationSeconds", 0),
                "createdAt": body.get("timestamp") or now_iso(),
            }
            STATE["calls"].append(call)
            return self._send(201, {"call": call})

        # -- tasks ------------------------------------------------------------
        if path == "/v1/tasks":
            contact_id = body.get("contactId")
            if contact_id not in STATE["contacts"]:
                return self._send(404, {"error": "Contact not found"})
            task = {
                "id": f"task_{uuid.uuid4().hex[:8]}",
                "contactId": contact_id,
                "title": body.get("title", "Follow up"),
                "body": body.get("body", ""),
                "dueDate": body.get("dueDate", ""),
                "completed": False,
                "createdAt": now_iso(),
            }
            STATE["tasks"].append(task)
            return self._send(201, {"task": task})

        # -- sheets + alerts (no auth, like a service-account call) ----------
        if path == "/sheets/append":
            # Sheet names are case-insensitive here (the workflows use
            # "Leads"; the mock stores it as "leads").
            name = (body.get("sheet") or "").strip().lower()
            row = body.get("row") or {}
            if name not in SHEET_COLUMNS:
                return self._send(400, {"error": f"Unknown sheet {name}",
                                        "known": list(SHEET_COLUMNS)})
            saved = append_sheet(name, row)
            return self._send(201, {"row": saved})

        if path == "/alerts":
            alert = {"id": f"alert_{uuid.uuid4().hex[:8]}",
                     "channel": body.get("channel", "slack"),
                     "text": body.get("text", ""),
                     "createdAt": now_iso()}
            STATE["alerts"].append(alert)
            return self._send(201, {"alert": alert})

        return self._send(404, {"error": "Unknown endpoint", "path": path})

    def do_PUT(self):
        parsed = urlparse(self.path)
        path = parsed.path
        body = self._read_json()

        if path.startswith("/v1/") and not self._auth_ok():
            return self._send(401, {"error": "Unauthorized",
                                    "message": "Missing or invalid Bearer token."})
        if self._check_failure(path):
            return None

        m = re.match(r"^/v1/opportunities/([^/]+)$", path)
        if m:
            opp = STATE["opportunities"].get(m.group(1))
            if not opp:
                return self._send(404, {"error": "Opportunity not found"})
            stage_id = body.get("stageId")
            if stage_id:
                stage = next((s for s in DEFAULT_PIPELINE["stages"]
                              if s["id"] == stage_id), None)
                if not stage:
                    return self._send(400, {"error": f"Unknown stage {stage_id}"})
                opp["stageId"] = stage_id
                opp["stageName"] = stage["name"]
            if body.get("status"):
                opp["status"] = body["status"]
            opp["updatedAt"] = now_iso()
            return self._send(200, {"opportunity": opp})

        return self._send(404, {"error": "Unknown endpoint", "path": path})


def main():
    parser = argparse.ArgumentParser(description="Mock GHL API server")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    os.makedirs(DATA_DIR, exist_ok=True)
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"[mock-ghl] listening on http://{args.host}:{args.port} "
          f"(data dir: {DATA_DIR})", flush=True)
    print("[mock-ghl] GET /health to check, POST /state/reset to wipe state.",
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[mock-ghl] stopped.", flush=True)


if __name__ == "__main__":
    main()
