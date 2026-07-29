"""Thin HubSpot API helpers for the enrichment agent."""

import logging
import os
import requests

logger = logging.getLogger(__name__)

HUBSPOT = "https://api.hubapi.com"

CONTACT_PROPERTIES = [
    "email", "firstname", "lastname", "company",
    "jobtitle", "phone", "website", "hs_lead_status", "createdate",
]


def _headers() -> dict:
    token = os.environ.get("HUBSPOT_TOKEN", "")
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }


def fetch_contact(contact_id: str) -> dict:
    """Return the properties dict for a HubSpot contact."""
    logger.debug("fetch_contact id=%s", contact_id)
    r = requests.get(
        f"{HUBSPOT}/crm/v3/objects/contacts/{contact_id}",
        headers=_headers(),
        params={"properties": ",".join(CONTACT_PROPERTIES)},
        timeout=10,
    )
    r.raise_for_status()
    props = r.json()["properties"]
    logger.debug(
        "fetch_contact got: %s %s <%s> @ %s",
        props.get("firstname"), props.get("lastname"),
        props.get("email"), props.get("company"),
    )
    return props


def patch_contact(contact_id: str, properties: dict) -> None:
    """Write a partial update to a HubSpot contact."""
    logger.debug("patch_contact id=%s fields=%s", contact_id, list(properties.keys()))
    r = requests.patch(
        f"{HUBSPOT}/crm/v3/objects/contacts/{contact_id}",
        headers=_headers(),
        json={"properties": properties},
        timeout=10,
    )
    if not r.ok:
        logger.error("patch_contact id=%s → HTTP %d  body=%s", contact_id, r.status_code, r.text)
    r.raise_for_status()
    logger.info("patch_contact id=%s → HTTP %d (%d field(s) written)",
                contact_id, r.status_code, len(properties))
