# CRM-Agent

Lead enrichment pipeline built on top of Hubspot. A web form captures raw leads, HubSpot stores them as the queue, and orchestrator dictates multi-agent team to (i) ping for new leads at a constant interval, (ii) report relevant metrics (number processed, in-flight, throughput, latency, etc.), and (iii) pull new leads in batches to research firmographic data and write back to HubSpot, allowing downstream teams to consume now fully-enriched contacts. 

## Flow

```
  Browser form  ──►  Flask proxy  ──►  HubSpot Contact
  (frontend/)        (frontend/         hs_lead_status = NEW
                      server.py)        lifecyclestage  = lead
       ▲                                       │
       │                           ▼
  Lead simulator                         Orchestrator  (agent/orchestrator.py)
  (frontend/                               DISPATCHER thread
   lead_simulator.py)                        1. search NEW leads (createdate ASC = FIFO)
                                             2. batch-claim → IN_PROGRESS
                                             3. enqueue onto FIFO work queue
                                                    │
                                          ┌─────────┼─────────┐
                                          ▼         ▼         ▼
                                        [ W1 ]   [ W2 ] ... [ Wn ]   (N worker threads)
                                          │  each runs the LangGraph enrichment agent
                                          ▼  (agent/enrichment/) in parallel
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

HubSpot's field `hs_lead_status` is updated through the pipeline: `NEW` → `IN_PROGRESS` → `OPEN`. A lead in `OPEN` has completed enrichment and is ready for downstream use. HubSpot is the shared state between the form/simulator (which only writes `NEW`) and the orchestrator (which reads `NEW` and writes `IN_PROGRESS` → `OPEN`).

## Concurrent enrichment

The **orchestrator** ([agent/orchestrator.py](agent/orchestrator.py)) Enriches leads in parallel:

- **1 dispatcher thread** polls HubSpot every 5s, sorts `NEW` leads by `createdate` (FIFO), batch-claims them `IN_PROGRESS` in a single call, and enqueues them onto an in-memory `queue.Queue`. 
- **N worker threads** (default `NUM_WORKERS=10`) each pull FIFO from the queue and run the enrichment graph concurrently, writing each result back as `OPEN`.

**Why threads work here:** each enrichment is almost entirely network I/O (OpenAI, Tavily/DDG, HubSpot). Python releases the GIL during blocking I/O, so the waits overlap and 10 leads finish in roughly the time of one — real wall-clock concurrency, without the pickling/shared-state cost of `multiprocessing`. The compiled LangGraph is stateless between `.invoke()` calls (state is passed in per call; each node builds its own client), so it is safe to share across workers.

**Sizing the pool** (Little's Law): concurrency to keep the queue stable is `L = λ · W`, where `λ` is arrival rate (~0.67 leads/s with the simulator) and `W` is service time per lead (~15–25s). That's ~13 workers to break even; the default of 10 balances throughput against OpenAI/Tavily rate limits. Override with `NUM_WORKERS=14 python agent/orchestrator.py`.

Every log line is prefixed with its thread name (`[dispatch]`, `[W3]`, `[main]`) so concurrent work is traceable. The orchestrator prints a live `STATS` line every 10s (throughput, queue depth, in-flight, latency) and a shutdown summary on Ctrl-C, which drains the queue and finishes in-flight work before exiting.

> `agent/poller.py` is the original **single-threaded** version — simpler, processes leads sequentially. The orchestrator supersedes it for anything beyond low volume.

## Files

| Path | What it does |
| --- | --- |
| [frontend/index.html](frontend/index.html) | Minimal lead-capture form (name, email, company, title, phone, website). Posts JSON to `/submit`. |
| [frontend/server.py](frontend/server.py) | Flask server that serves the form and proxies submissions to the HubSpot Contacts API. Assigns attributes to each new contact with `hs_lead_status=NEW` / `lifecyclestage=lead`. |
| [frontend/lead_simulator.py](frontend/lead_simulator.py) | Load generator. Fabricates realistic leads (real company domains + plausible people) and POSTs them to the form at irregular bursts (~9–14 per 15s) to simulate real-world CRM activity. |
| [agent/orchestrator.py](agent/orchestrator.py) | **Concurrent** enrichment pool: 1 dispatcher thread (poll → batch-claim → FIFO enqueue) + `NUM_WORKERS` worker threads running the enrichment graph in parallel. Live metrics + queue drain on Ctrl-C. |
| [agent/poller.py](agent/poller.py) | Original **single-threaded** worker. Every `POLL_SECONDS` (default 15) it searches `NEW` contacts (up to 100), batch-claims them `IN_PROGRESS`, then enriches each sequentially. |
| [agent/enrichment/secrets.py](agent/enrichment/secrets.py) | **Gitignored.** Set `HUBSPOT_TOKEN`, `OPENAI_API_KEY`, `OPENAI_MODEL`, and optionally `TAVILY_API_KEY` here. See `.env.example` for the template. |
| [agent/enrichment/config.py](agent/enrichment/config.py) | Imports from `secrets.py`, pushes credentials into `os.environ`, and defines `HUBSPOT_FIELD_MAP` — the mapping from extracted field names to HubSpot contact property names. |
| [agent/enrichment/graph.py](agent/enrichment/graph.py) | Core LangGraph workflow. Defines `EnrichState`, `FirmographicData` (12-field Pydantic schema), and the node graph: `load_contact → research ⇄ tools → extract → write_back`. |
| [agent/enrichment/tools.py](agent/enrichment/tools.py) | `web_search` (Tavily, falls back to DuckDuckGo) and `get_domain_info` (Clearbit free API). |
| [agent/enrichment/prompts.py](agent/enrichment/prompts.py) | `RESEARCH_SYSTEM` and `EXTRACT_SYSTEM` prompt strings. |
| [agent/enrichment/hubspot_ops.py](agent/enrichment/hubspot_ops.py) | `fetch_contact` and `patch_contact` — HubSpot API helpers with structured logging. |
| [agent/enrichment/run.py](agent/enrichment/run.py) | `enrich_contact(contact_id)` entry point. Can also be run directly: `python -m agent.enrichment.run <contact_id>`. |
| [agent/enrichment/log.py](agent/enrichment/log.py) | `setup_logging()`: console at INFO, file at DEBUG (`logs/enrichment.log`, overwritten each run). Log lines carry the thread name for per-worker tracing. |
| [hub-test.py](hub-test.py) | Smoke test for HubSpot credentials and custom-property setup. |

## Enriched fields

The agent writes as many of the following contact properties as it can find back to HubSpot, after research:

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
- Create the six custom contact properties listed above 

### 2. Credentials

Copy `.env.example` to `agent/enrichment/secrets.py` and fill in your values:

```python
HUBSPOT_TOKEN  = "pat-..."
OPENAI_API_KEY = "sk-..."
OPENAI_MODEL   = "gpt-4o-mini"   # or gpt-4o, gpt-4-turbo, etc.
TAVILY_API_KEY = ""               # optional; leave blank to use free DuckDuckGo
```

### 3. Install dependencies

```bash
pip install -r requirements-enrichment.txt
```
in your venv/conda environment


## Running

### Manual (one lead at a time)

```bash
# terminal 1 — lead capture form
python frontend/server.py
# open http://localhost:5000, submit a lead

# terminal 2 — enrichment poller (single-threaded)
python agent/poller.py
```

Submit a lead through the form; within 15 seconds the poller picks it up, the agent researches the company, and all enriched fields appear on the HubSpot contact with `hs_lead_status = OPEN`.

### Concurrent load simulation (three terminals)

Simulates many prospects hitting the form in real time, enriched in parallel:

```bash
# terminal 1 — form backend
python frontend/server.py

# terminal 2 — concurrent enrichment pool
python agent/orchestrator.py         # or: NUM_WORKERS=14 python agent/orchestrator.py

# terminal 3 — fire realistic leads at the form (~9–14 / 15s)
python frontend/lead_simulator.py
```

The orchestrator's console shows interleaved workers (`[W1]…[Wn]`) and a periodic `STATS` line, e.g.:

```
STATS  done=42 failed=0 in-flight=6 queue=3 | 28.4 leads/min | latency min/avg/max = 11.2/18.7/31.0s
```

Ctrl-C the orchestrator to drain the queue, finish in-flight work, and print a shutdown summary.

### Single contact by ID (testing)

```bash
python -m agent.enrichment.run <hubspot_contact_id>
```

Logs are written to `logs/enrichment.log`, **overwritten on each run** of the poller or orchestrator.

