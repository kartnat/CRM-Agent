"""
Concurrent lead-enrichment orchestrator (multi-worker).

Replaces the single-threaded poller with a producer/consumer worker pool so
leads arriving in bursts get enriched in parallel instead of one-at-a-time.

ARCHITECTURE
    ┌────────────┐   search NEW (createdate ASC = FIFO)     ┌──────────────┐
    │ DISPATCHER │ ── batch claim NEW→IN_PROGRESS ────────▶ │  FIFO queue  │
    │  (1 thread)│                                          └──────┬───────┘
    └────────────┘                                                 │ get()
                                                       ┌───────────┼───────────┐
                                                       ▼           ▼           ▼
                                                    [ W1 ]      [ W2 ] ...  [ Wn ]
                                                       │ enrich_contact() runs the
                                                       │ LangGraph graph, writes back
                                                       ▼ hs_lead_status = OPEN
                                                   HubSpot

WHY THREADS (not processes)
    Each enrichment is almost entirely network I/O — OpenAI calls, Tavily/DDG
    web search, HubSpot reads/writes. The GIL is released during that I/O, so a
    thread pool gives real wall-clock concurrency here, with none of the
    pickling / shared-state pain of multiprocessing. The compiled LangGraph is
    stateless between .invoke() calls (state is passed in per call, and each
    node builds its own ChatOpenAI client), so it is safe to share across
    threads.

SIZING THE POOL (Little's Law)
    Concurrency needed to keep the queue stable  L = λ · W
      λ = arrival rate  (~10 leads / 15 s ≈ 0.67 leads/s with the simulator)
      W = service time per lead (~15-25 s: several LLM + search rounds)
      L ≈ 0.67 · 20 ≈ 13 workers to break even.
    Default is 10 (override with NUM_WORKERS env). Going higher risks OpenAI /
    Tavily rate limits — see the notes printed at shutdown.

RUN
    # 1. start the enrichment pool
    python agent/orchestrator.py
    # 2. (optionally) start the web form, then the simulator that feeds it
    python frontend/server.py
    python frontend/lead_simulator.py
"""

import logging
import os
import queue
import signal
import sys
import threading
import time
from dataclasses import dataclass, field

import requests

# Bootstrap path so the enrichment package imports, then load credentials.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import enrichment.config  # noqa: F401 — side-effect: populates os.environ with secrets
from enrichment.log import setup_logging

TOKEN = os.environ.get("HUBSPOT_TOKEN")
if not TOKEN:
    sys.exit("HUBSPOT_TOKEN not set — add it to agent/enrichment/secrets.py")

HUBSPOT = "https://api.hubapi.com"
HEADERS = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}

# ── Tunables ──────────────────────────────────────────────────────────────────
NUM_WORKERS   = int(os.environ.get("NUM_WORKERS", "10"))  # see "SIZING THE POOL"
POLL_SECONDS  = 5      # dispatcher poll cadence (cheap: 1 search + 1 batch/cycle)
STATS_SECONDS = 10     # how often to print the live metrics line
CLAIM_BATCH   = 100    # max NEW leads claimed per poll cycle
PROPERTIES = ["email", "firstname", "lastname", "company", "jobtitle",
              "phone", "website", "hs_lead_status", "createdate"]
# ──────────────────────────────────────────────────────────────────────────────

logger = logging.getLogger("orchestrator")


# ── Shared, thread-safe metrics ───────────────────────────────────────────────
@dataclass
class Metrics:
    lock:      threading.Lock = field(default_factory=threading.Lock)
    enqueued:  int = 0
    completed: int = 0
    failed:    int = 0
    latencies: list = field(default_factory=list)  # seconds per completed lead
    start_ts:  float = field(default_factory=time.monotonic)

    def mark_enqueued(self, n: int = 1):
        with self.lock:
            self.enqueued += n

    def mark_done(self, latency: float, ok: bool):
        with self.lock:
            if ok:
                self.completed += 1
                self.latencies.append(latency)
            else:
                self.failed += 1

    def snapshot(self) -> dict:
        with self.lock:
            done = self.completed
            lat  = list(self.latencies)
            elapsed = max(time.monotonic() - self.start_ts, 1e-9)
            return {
                "enqueued":  self.enqueued,
                "completed": done,
                "failed":    self.failed,
                "in_flight": self.enqueued - done - self.failed,
                "elapsed":   elapsed,
                "throughput_per_min": done / elapsed * 60,
                "lat_min": min(lat) if lat else 0.0,
                "lat_avg": (sum(lat) / len(lat)) if lat else 0.0,
                "lat_max": max(lat) if lat else 0.0,
            }


metrics    = Metrics()
work_q     = queue.Queue()          # FIFO
in_flight  = set()                  # contact ids currently queued or processing
in_flight_lock = threading.Lock()
stop_event = threading.Event()


# ── HubSpot helpers (dispatcher side) ─────────────────────────────────────────
def fetch_new_leads() -> list[dict]:
    body = {
        "filterGroups": [{"filters": [
            {"propertyName": "hs_lead_status", "operator": "EQ", "value": "NEW"}]}],
        "properties": PROPERTIES,
        "sorts": [{"propertyName": "createdate", "direction": "ASCENDING"}],
        "limit": CLAIM_BATCH,
    }
    r = requests.post(f"{HUBSPOT}/crm/v3/objects/contacts/search",
                      headers=HEADERS, json=body, timeout=10)
    r.raise_for_status()
    return r.json().get("results", [])


def claim_leads(ids: list[str]) -> None:
    """Flip NEW→IN_PROGRESS in one batch call so they drop out of the next poll."""
    if not ids:
        return
    body = {"inputs": [{"id": i, "properties": {"hs_lead_status": "IN_PROGRESS"}}
                       for i in ids]}
    r = requests.post(f"{HUBSPOT}/crm/v3/objects/contacts/batch/update",
                      headers=HEADERS, json=body, timeout=10)
    r.raise_for_status()


# ── Dispatcher (producer) ─────────────────────────────────────────────────────
def dispatcher_loop():
    logger.info("dispatcher up — polling every %ds (claim batch %d)", POLL_SECONDS, CLAIM_BATCH)
    while not stop_event.is_set():
        try:
            leads = fetch_new_leads()

            # Skip anything already queued/processing (guards against search-index lag).
            fresh = []
            with in_flight_lock:
                for l in leads:
                    if l["id"] not in in_flight:
                        in_flight.add(l["id"])
                        fresh.append(l)

            if fresh:
                claim_leads([l["id"] for l in fresh])       # NEW → IN_PROGRESS
                for l in fresh:                              # enqueue FIFO
                    work_q.put(l)
                metrics.mark_enqueued(len(fresh))
                logger.info("dispatched %d new lead(s)  (queue depth now ~%d)",
                            len(fresh), work_q.qsize())
            else:
                logger.debug("no new leads this cycle")
        except requests.HTTPError as e:
            logger.error("HubSpot API error: %d %s", e.response.status_code, e.response.text)
        except Exception:
            logger.exception("dispatcher error")

        stop_event.wait(POLL_SECONDS)
    logger.info("dispatcher stopping")


# ── Workers (consumers) ───────────────────────────────────────────────────────
def worker_loop():
    from enrichment.run import enrich_contact  # imported here so each thread shares the compiled graph

    while True:
        # Exit once we're told to stop AND the queue is drained.
        if stop_event.is_set() and work_q.empty():
            break
        try:
            lead = work_q.get(timeout=1)
        except queue.Empty:
            continue

        cid = lead["id"]
        p   = lead["properties"]
        name = f"{p.get('firstname','')} {p.get('lastname','')}".strip()
        t0 = time.monotonic()
        logger.info("claim id=%s  %s <%s> @ %s", cid, name or "?",
                    p.get("email", ""), p.get("company", "-"))
        try:
            enriched = enrich_contact(cid)          # runs graph, writes back OPEN
            latency = time.monotonic() - t0
            metrics.mark_done(latency, ok=True)
            logger.info("done  id=%s  %d field(s)  %.1fs", cid, len(enriched), latency)
        except Exception:
            latency = time.monotonic() - t0
            metrics.mark_done(latency, ok=False)
            logger.exception("FAILED id=%s  %.1fs", cid, latency)
        finally:
            with in_flight_lock:
                in_flight.discard(cid)
            work_q.task_done()
    logger.info("worker exiting")


# ── Metrics reporter ──────────────────────────────────────────────────────────
def reporter_loop():
    while not stop_event.is_set():
        stop_event.wait(STATS_SECONDS)
        s = metrics.snapshot()
        logger.info(
            "STATS  done=%d failed=%d in-flight=%d queue=%d | "
            "%.1f leads/min | latency min/avg/max = %.1f/%.1f/%.1fs",
            s["completed"], s["failed"], s["in_flight"], work_q.qsize(),
            s["throughput_per_min"], s["lat_min"], s["lat_avg"], s["lat_max"],
        )


# ── Lifecycle ─────────────────────────────────────────────────────────────────
def _handle_sigint(sig, frame):
    if not stop_event.is_set():
        logger.info("Ctrl-C — draining queue (%d left), finishing in-flight work…", work_q.qsize())
        stop_event.set()


def main():
    setup_logging()
    threading.current_thread().name = "main"
    signal.signal(signal.SIGINT, _handle_sigint)

    logger.info("Orchestrator starting — %d worker(s). Ctrl-C to drain & stop.", NUM_WORKERS)

    threads = []
    disp = threading.Thread(target=dispatcher_loop, name="dispatch", daemon=True)
    disp.start(); threads.append(disp)

    rep = threading.Thread(target=reporter_loop, name="reporter", daemon=True)
    rep.start(); threads.append(rep)

    workers = []
    for i in range(1, NUM_WORKERS + 1):
        w = threading.Thread(target=worker_loop, name=f"W{i}", daemon=True)
        w.start(); workers.append(w)

    # Idle main thread until Ctrl-C sets stop_event.
    try:
        while not stop_event.is_set():
            time.sleep(0.5)
    finally:
        stop_event.set()
        for w in workers:
            w.join(timeout=120)

        s = metrics.snapshot()
        logger.info("=" * 78)
        logger.info("SHUTDOWN SUMMARY")
        logger.info("  completed:   %d", s["completed"])
        logger.info("  failed:      %d", s["failed"])
        logger.info("  unfinished:  %d (still queued/in-flight at stop)", max(s["in_flight"], 0))
        logger.info("  wall time:   %.1fs", s["elapsed"])
        logger.info("  throughput:  %.1f leads/min", s["throughput_per_min"])
        logger.info("  latency:     min %.1fs / avg %.1fs / max %.1fs",
                    s["lat_min"], s["lat_avg"], s["lat_max"])
        logger.info("=" * 78)



if __name__ == "__main__":
    main()
