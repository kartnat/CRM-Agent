# CRM-Agent

Lead enrichment pipeline built on HubSpot as the system of record. A web form captures raw leads, HubSpot stores them as the queue, and an agentic worker pulls them in batches to research firmographic data and write it back — leaving downstream teams (sales, BD, scoring) to consume contacts that are already fully enriched.

## Flow

```
  Browser form  ──►  Flask proxy  ──►  HubSpot Contact
  (frontend/)        (frontend/         hs_lead_status = NEW
                      server.py)        lifecyclestage  = lead
                                              │
                                              ▼
                                        Poller  (agent/poller.py)
                                          1. search NEW leads (batch ≤ 100)
                                          2. claim → IN_PROGRESS  (prevents double-processing)
                                          3. hand each lead to enrichment agent
                                              │
                                              ▼
                                        LangGraph enrichment agent
                                        (agent/enrichment/)
                                          • load contact from HubSpot
                                          • ReAct research loop (web search + domain lookup)
                                          • structured extraction → FirmographicData
                                          • write 12 enriched fields back to HubSpot
                                          • set hs_lead_status = OPEN
                                              │
                                              ▼
                                        Downstream consumers
                                        (sales, BD, scoring, outreach…)
```

HubSpot is the durable work queue. `hs_lead_status` is the state machine: `NEW` → `IN_PROGRESS` → `OPEN`. A lead in `OPEN` has been fully enriched and is ready for downstream use.

## Files

| Path | What it does |
| --- | --- |
| [frontend/index.html](frontend/index.html) | Minimal lead-capture form (name, email, company, title, phone, website). Posts JSON to `/submit`. |
| [frontend/server.py](frontend/server.py) | Flask server that serves the form and proxies submissions to the HubSpot Contacts API. Stamps each new contact with `hs_lead_status=NEW` / `lifecyclestage=lead`. |
| [agent/poller.py](agent/poller.py) | Long-running worker. Every `POLL_SECONDS` (default 15) it issues one search for `NEW` contacts (up to 100), batch-claims them `IN_PROGRESS`, then hands each to the enrichment agent. |
| [agent/enrichment/secrets.py](agent/enrichment/secrets.py) | **Gitignored.** Set `HUBSPOT_TOKEN`, `OPENAI_API_KEY`, `OPENAI_MODEL`, and optionally `TAVILY_API_KEY` here. See `.env.example` for the template. |
| [agent/enrichment/config.py](agent/enrichment/config.py) | Imports from `secrets.py`, pushes credentials into `os.environ`, and defines `HUBSPOT_FIELD_MAP` — the mapping from extracted field names to HubSpot contact property names. |
| [agent/enrichment/graph.py](agent/enrichment/graph.py) | Core LangGraph workflow. Defines `EnrichState`, `FirmographicData` (12-field Pydantic schema), and the node graph: `load_contact → research ⇄ tools → extract → write_back`. |
| [agent/enrichment/tools.py](agent/enrichment/tools.py) | `web_search` (Tavily, falls back to DuckDuckGo) and `get_domain_info` (Clearbit free API). |
| [agent/enrichment/prompts.py](agent/enrichment/prompts.py) | `RESEARCH_SYSTEM` and `EXTRACT_SYSTEM` prompt strings. |
| [agent/enrichment/hubspot_ops.py](agent/enrichment/hubspot_ops.py) | `fetch_contact` and `patch_contact` — thin HubSpot API helpers with structured logging. |
| [agent/enrichment/run.py](agent/enrichment/run.py) | `enrich_contact(contact_id)` entry point. Can also be run directly: `python -m agent.enrichment.run <contact_id>`. |
| [agent/enrichment/log.py](agent/enrichment/log.py) | `setup_logging()`: console at INFO, rotating file at DEBUG (`logs/enrichment.log`, 5 MB × 3). |
| [hub-test.py](hub-test.py) | Smoke test for HubSpot credentials and custom-property setup. |

## Enriched fields

The agent writes the following contact properties back to HubSpot after research:

| HubSpot property | Content |
| --- | --- |
| `company` | Official company name |
| `website` | Company website URL |
| `industry` | Industry / sector |
| `employee_count` | Headcount or range (e.g. `50-200`) |
| `annual_revenue_usd` | Revenue estimate (e.g. `$10M-$50M`) |
| `city` | HQ city |
| `state` | HQ state / province |
| `country` | HQ country |
| `company_description` | 2–3 sentence company description |
| `linkedin_company_url` | LinkedIn company page URL |
| `person_linkedin_url` | Contact's personal LinkedIn URL |
| `enrichment_notes` | Source summary and confidence notes |

`employee_count`, `annual_revenue_usd`, `company_description`, `linkedin_company_url`, `person_linkedin_url`, and `enrichment_notes` are custom contact properties — create them in HubSpot Settings → Properties → Contacts before running.

## Setup

### 1. HubSpot

- Create a Private App with scopes `crm.objects.contacts.read` and `crm.objects.contacts.write`.
- Create the six custom contact properties listed above (all **Single-line text**, except `company_description` which should be **Multi-line text**).

### 2. Credentials

Copy `.env.example` to `agent/enrichment/secrets.py` and fill in your values:

```python
HUBSPOT_TOKEN  = "pat-..."
OPENAI_API_KEY = "sk-..."
OPENAI_MODEL   = "gpt-4o-mini"   # or gpt-4o, gpt-4-turbo, etc.
TAVILY_API_KEY = ""               # optional; leave blank to use free DuckDuckGo fallback
```

### 3. Install dependencies

```bash
conda activate fqchatagent
pip install -r requirements-enrichment.txt
```

## Running

```bash
# terminal 1 — lead capture form
python frontend/server.py
# open http://localhost:5000, submit a lead

# terminal 2 — enrichment poller
python agent/poller.py
```

Submit a lead through the form; within 15 seconds the poller picks it up, the agent researches the company, and all enriched fields appear on the HubSpot contact with `hs_lead_status = OPEN`.

To enrich a single contact by ID (useful for testing):

```bash
python -m agent.enrichment.run <hubspot_contact_id>
```

Logs are written to `logs/enrichment.log`.

## Token cost estimate (gpt-4o-mini)

A typical enrichment run uses **7,000–10,000 tokens** (~$0.002 per lead). The research loop runs 3–4 rounds by default; the hard cap is `MAX_RESEARCH_STEPS = 8` in `config.py`. At 1,000 leads that's roughly $2–4 total.
