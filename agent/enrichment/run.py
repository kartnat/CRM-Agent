"""
Entry point for lead enrichment.

CLI:
  python -m agent.enrichment.run <contact_id>

Programmatic:
  from agent.enrichment.run import enrich_contact
  enriched = enrich_contact("12345")
"""

import logging
import sys
import time

from .log import setup_logging
from .graph import get_graph

setup_logging()
logger = logging.getLogger(__name__)


def enrich_contact(contact_id: str) -> dict:
    """Run the full enrichment graph for one HubSpot contact.
    Writes enriched properties back to HubSpot and returns the final field dict.
    """
    logger.info("enrich_contact START  id=%s", contact_id)
    t0 = time.monotonic()
    graph = get_graph()
    try:
        result = graph.invoke({
            "contact_id": contact_id,
            "contact": {},
            "messages": [],
            "enriched": {},
            "error": None,
        })
        enriched = result.get("enriched", {})
        elapsed = time.monotonic() - t0
        logger.info("enrich_contact DONE   id=%s  fields=%d  elapsed=%.1fs",
                    contact_id, len(enriched), elapsed)
        return enriched
    except Exception:
        elapsed = time.monotonic() - t0
        logger.exception("enrich_contact FAILED id=%s  elapsed=%.1fs", contact_id, elapsed)
        raise


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python -m agent.enrichment.run <hubspot_contact_id>")
        sys.exit(1)

    contact_id = sys.argv[1]
    enriched = enrich_contact(contact_id)
    print("\nFields written to HubSpot:")
    for k, v in enriched.items():
        print(f"  {k}: {v}")
