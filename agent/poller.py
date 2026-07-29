"""
Lead poller: pulls fresh form submissions from HubSpot and hands them to the enrichment agent.

Design (request-light):
  * One search call per poll cycle returns up to 100 NEW leads.
  * One batch-update call per cycle flips them all to IN_PROGRESS so they
    drop out of the next poll's result set — prevents double-processing.
  * Each lead is then passed to the enrichment agent, which researches the
    company, writes back firmographic fields, and sets hs_lead_status = OPEN.

RUN:
  python agent/poller.py
  (credentials are read from agent/enrichment/secrets.py)
"""

import logging
import os
import sys
import time
import requests

# Bootstrap path so enrichment package is importable, then load credentials.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import enrichment.config  # noqa: F401 — side-effect: populates os.environ with secrets

TOKEN = os.environ.get("HUBSPOT_TOKEN")
if not TOKEN:
    sys.exit("HUBSPOT_TOKEN not set — add it to agent/enrichment/secrets.py")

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
    """Mark leads IN_PROGRESS in a single batch call so they don't re-enter the next poll."""
    if not ids: 
        return
    body = {"inputs": [{"id": i, "properties": {"hs_lead_status": "IN_PROGRESS"}} for i in ids]}
    r = requests.post(f"{HUBSPOT}/crm/v3/objects/contacts/batch/update", headers=HEADERS, json=body, timeout=10)
    r.raise_for_status()


def process_lead(lead: dict) -> None:
    from enrichment.run import enrich_contact

    p = lead["properties"]
    contact_id = lead["id"]
    name = f"{p.get('firstname', '')} {p.get('lastname', '')}".strip()
    _log = logging.getLogger(__name__)
    _log.info("process_lead id=%s  %s <%s> @ %s", contact_id, name, p.get("email", ""), p.get("company", "-"))
    try:
        enriched = enrich_contact(contact_id)
        _log.info("process_lead id=%s  enrichment OK — %d field(s) written", contact_id, len(enriched))
    except Exception:
        _log.exception("process_lead id=%s  enrichment FAILED", contact_id)


def poll_once() -> int:
    leads = fetch_new_leads()
    if not leads:
        return 0
    claim_leads([l["id"] for l in leads])
    for lead in leads:
        process_lead(lead)
    return len(leads)


if __name__ == "__main__":
    from enrichment.log import setup_logging
    setup_logging()

    logger = logging.getLogger(__name__)
    logger.info("Poller starting — checking HubSpot every %ds for NEW leads. Ctrl-C to stop.", POLL_SECONDS)

    while True:
        try:
            n = poll_once()
            if n:
                logger.info("Poll cycle complete — processed %d lead(s).", n)
            else:
                logger.debug("Poll cycle — no new leads.")
        except requests.HTTPError as e:
            logger.error("HubSpot API error: %d %s", e.response.status_code, e.response.text)
        except Exception:
            logger.exception("Poller error")
        time.sleep(POLL_SECONDS)
