"""
Lead poller: pulls fresh form submissions from HubSpot and hands them off for processing.

Design (request-light):
  * One search call per poll cycle returns up to 100 NEW leads.
  * One batch-update call per cycle flips them all to IN_PROGRESS so they
    drop out of the next poll's result set — this is the "claim" that keeps
    us from re-processing the same lead.
  * If no new leads exist, only the single search request goes out.

The "process" step here just prints + hands the lead to your agent. Replace
`process_lead` with whatever real work belongs there (LLM call, enrichment,
Slack notification, etc.).

RUN:
  export HUBSPOT_TOKEN="pat-..."
  python agent/poller.py
"""

import os
import sys
import time
import requests

TOKEN = os.environ.get("HUBSPOT_TOKEN")
if not TOKEN:
    sys.exit("Set HUBSPOT_TOKEN env var first:  export HUBSPOT_TOKEN='pat-...'")

HUBSPOT = "https://api.hubapi.com"
HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Content-Type": "application/json",
}

POLL_SECONDS = 15
PROPERTIES = ["email", "firstname", "lastname", "company", "jobtitle", "phone", "website", "hs_lead_status", "createdate"]


def fetch_new_leads() -> list[dict]:
    body = {
        "filterGroups": [{"filters": [{"propertyName": "hs_lead_status", "operator": "EQ", "value": "NEW"}]}],
        "properties": PROPERTIES,
        "sorts": [{"propertyName": "createdate", "direction": "ASCENDING"}],
        "limit": 100,
    }
    r = requests.post(f"{HUBSPOT}/crm/v3/objects/contacts/search", headers=HEADERS, json=body, timeout=10)
    r.raise_for_status()
    return r.json().get("results", [])


def claim_leads(ids: list[str]) -> None:
    """Mark leads as IN_PROGRESS in a single batch call so they don't get picked up again."""
    if not ids:
        return
    body = {"inputs": [{"id": i, "properties": {"hs_lead_status": "IN_PROGRESS"}} for i in ids]}
    r = requests.post(f"{HUBSPOT}/crm/v3/objects/contacts/batch/update", headers=HEADERS, json=body, timeout=10)
    r.raise_for_status()


def process_lead(lead: dict) -> None:
    p = lead["properties"]
    print(f"  → lead {lead['id']}: {p.get('firstname','')} {p.get('lastname','')} <{p.get('email','')}> @ {p.get('company','-')}")
    # TODO: hand off to your real agent here (LLM enrichment, scoring, outreach draft, etc.)


def poll_once() -> int:
    leads = fetch_new_leads()
    if not leads:
        return 0
    for lead in leads:
        process_lead(lead)
    claim_leads([l["id"] for l in leads])
    return len(leads)


if __name__ == "__main__":
    print(f"Polling HubSpot every {POLL_SECONDS}s for NEW leads. Ctrl-C to stop.")
    while True:
        try:
            n = poll_once()
            if n:
                print(f"Processed {n} lead(s).")
        except requests.HTTPError as e:
            print(f"HubSpot error: {e.response.status_code} {e.response.text}")
        except Exception as e:
            print(f"Poller error: {e}")
        time.sleep(POLL_SECONDS)
