"""
Tiny Flask server: serves the lead-capture form and proxies submissions to HubSpot.

The HubSpot token stays server-side — never expose it to the browser.

RUN:
  export HUBSPOT_TOKEN="pat-..."
  pip install flask requests
  python frontend/server.py
  # open http://localhost:5000
"""

import os
import sys
import requests
from flask import Flask, jsonify, request, send_from_directory

# Prefer an explicit env var; otherwise fall back to agent/enrichment/secrets.py
# so the whole pipeline runs with no shell exports.
TOKEN = os.environ.get("HUBSPOT_TOKEN")
if not TOKEN:
    _AGENT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "agent")
    sys.path.insert(0, os.path.abspath(_AGENT))
    try:
        from enrichment import secrets
        TOKEN = secrets.HUBSPOT_TOKEN
    except Exception:
        TOKEN = None
if not TOKEN:
    sys.exit("No HubSpot token — set HUBSPOT_TOKEN env var or fill agent/enrichment/secrets.py")

HUBSPOT = "https://api.hubapi.com"
HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Content-Type": "application/json",
}

ALLOWED_FIELDS = {"firstname", "lastname", "email", "company", "jobtitle", "phone", "website"}

HERE = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__, static_folder=HERE)


@app.get("/")
def index():
    return send_from_directory(HERE, "index.html")


@app.post("/submit")
def submit():
    data = request.get_json(silent=True) or {}
    properties = {k: v.strip() for k, v in data.items() if k in ALLOWED_FIELDS and isinstance(v, str) and v.strip()}
    if "email" not in properties:
        return jsonify(error="email is required"), 400

    # Mark every fresh form submission as a NEW lead so the agent poller can find it.
    properties["hs_lead_status"] = "NEW"
    properties["lifecyclestage"] = "lead"

    r = requests.post(
        f"{HUBSPOT}/crm/v3/objects/contacts",
        headers=HEADERS,
        json={"properties": properties},
        timeout=10,
    )
    if not r.ok:
        return jsonify(error=f"HubSpot {r.status_code}: {r.text}"), 502
    return jsonify(id=r.json()["id"])


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)
