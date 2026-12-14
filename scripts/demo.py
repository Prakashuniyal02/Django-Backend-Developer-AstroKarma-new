#!/usr/bin/env python3
"""End-to-end demo against a running server (stdlib only).

    python scripts/demo.py                       # http://localhost:8010, real clock (~65 s)
    BASE_URL=http://localhost:8010 WEBHOOK_SECRET=dev-webhook-secret python scripts/demo.py
"""

import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.request
import uuid

BASE = os.environ.get("BASE_URL", "http://localhost:8010")
SECRET = os.environ.get("WEBHOOK_SECRET", "dev-webhook-secret")


def call(method, path, body=None, token=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Token {token}")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as exc:
        return exc.code, json.load(exc)


def show(title, status, payload):
    print(f"\n### {title}\n[{status}] {json.dumps(payload, indent=2)}")


def webhook(reference, status="success"):
    body = json.dumps({"reference": reference, "status": status}).encode()
    sig = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    req = urllib.request.Request(BASE + "/api/wallet/recharge/webhook/", data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Webhook-Signature", sig)
    with urllib.request.urlopen(req) as resp:
        return resp.status, json.load(resp)


suffix = uuid.uuid4().hex[:6]
_, u = call("POST", "/api/auth/register/", {"username": f"user_{suffix}", "password": "S3cure-pass!"})
_, p = call("POST", "/api/auth/register/", {
    "username": f"astro_{suffix}", "password": "S3cure-pass!", "role": "PROVIDER", "per_minute_rate": "50"})
ut, pt = u["token"], p["token"]
print(f"registered user id={u['user']['id']} and provider id={p['user']['id']} (rate ₹50/min)")

s, r = call("POST", "/api/wallet/recharge/", {"amount": "1000"}, ut)
show("1. Initiate recharge of ₹1000 (pending)", s, r)
show("2. Mock gateway callback: success", *webhook(r["reference"]))
show("3. SAME callback again (duplicate) -> must not credit twice", *webhook(r["reference"]))
show("4. Wallet balance (expect 1000, not 2000)", *call("GET", "/api/wallet/", token=ut))

s, sess = call("POST", "/api/sessions/", {"provider_id": p["user"]["id"]}, ut)
show("5. Create session with provider (assigned, cost frozen at ₹50)", s, sess)
sid = sess["id"]
show("6. Invalid transition: end before start -> 400", *call("POST", f"/api/sessions/{sid}/end/", token=ut))
show("7. Provider accepts", *call("POST", f"/api/sessions/{sid}/accept/", token=pt))
show("8. User starts (needs >= 5 x ₹50 = ₹250)", *call("POST", f"/api/sessions/{sid}/start/", token=ut))

print("\n... talking for 65 seconds (real clock) ...")
time.sleep(65)
show("9. Billing trigger after 1 full minute", *call("POST", f"/api/sessions/{sid}/bill/", token=ut))
show("10. Billing trigger AGAIN for the same minute -> charged_minutes 0", *call("POST", f"/api/sessions/{sid}/bill/", token=ut))
show("11. User ends session (started 2nd minute is billed too)", *call("POST", f"/api/sessions/{sid}/end/", token=ut))
show("12. Final wallet balance (expect 900)", *call("GET", "/api/wallet/", token=ut))
show("13. Ledger", *call("GET", "/api/wallet/transactions/", token=ut))
