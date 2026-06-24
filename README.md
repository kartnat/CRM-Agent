# CRM-Agent

Lead enrichment pipeline built on HubSpot as the system of record. A web form captures raw leads, HubSpot stores them as the queue, and an agent worker pulls them in batches to enrich and write back — leaving downstream teams (sales, business dev, etc.) to consume contacts that have already been researched.

## Flow

```
  Browser form  ──►  Flask proxy  ──►  HubSpot Contact
  (frontend/)        (frontend/         hs_lead_status = NEW
                      server.py)        lifecyclestage  = lead
                                              │
                                              ▼
                                        Poller  (agent/poller.py)
                                          1. search NEW leads (batch ≤ 100)
                                          2. claim → IN_PROGRESS
                                          3. hand to agent for enrichment
                                              │
                                              ▼
                                        Write enriched properties back
                                        to the same HubSpot contact
                                              │
                                              ▼
                                        Downstream consumers
                                        (sales, BD, scoring, outreach…)
```

HubSpot itself is the queue. The `hs_lead_status` field is the work state — `NEW` means unclaimed, `IN_PROGRESS` means the poller has it, and the agent is free to set whatever terminal state fits the downstream workflow once enrichment finishes.

## Files

| Path | What it does |
| --- | --- |
| [frontend/index.html](frontend/index.html) | Minimal lead-capture form (name, email, company, title, phone, website). Posts JSON to `/submit`. |
| [frontend/server.py](frontend/server.py) | Flask server that serves the form and proxies submissions to the HubSpot Contacts API. Holds the private-app token server-side and stamps each new contact with `hs_lead_status=NEW` / `lifecyclestage=lead` so the poller can find it. |
| [agent/poller.py](agent/poller.py) | Long-running worker. Every `POLL_SECONDS` it issues one search for `NEW` contacts (up to 100), processes them, then issues one batch update to flip them all to `IN_PROGRESS` so they drop out of the next poll. `process_lead` is the hand-off point for the actual enrichment agent. |
| [hub-test.py](hub-test.py) | Standalone smoke test for the HubSpot credentials and custom-property setup — creates a contact, writes a custom `lead_score`, reads it back. Useful when first wiring up a private app. |

## Setup

1. In HubSpot, create a Private App with scopes `crm.objects.contacts.read` and `crm.objects.contacts.write`. Copy the `pat-…` token.
2. Export it once per shell:
   ```bash
   export HUBSPOT_TOKEN="pat-..."
   ```
3. Install deps:
   ```bash
   pip install flask requests
   ```

## Running

Two processes, two terminals:

```bash
# terminal 1 — form + HubSpot proxy
python frontend/server.py
# open http://localhost:5000, submit a lead

# terminal 2 — agent poller
python agent/poller.py
```

Submit through the form; within `POLL_SECONDS` (default 15) the poller will pick it up, log it, and claim it.

## Extending

The enrichment itself is intentionally stubbed. To plug in a real agent, replace the body of `process_lead` in [agent/poller.py:60](agent/poller.py:60):

- call your LLM / research pipeline,
- write the resulting properties back via `PATCH /crm/v3/objects/contacts/{id}` (or extend the existing batch-update call),
- set `hs_lead_status` to whatever terminal value your downstream consumers expect.

The claim step (`NEW → IN_PROGRESS`) is what keeps a lead from being processed twice; keep that semantics intact if you parallelize workers.
