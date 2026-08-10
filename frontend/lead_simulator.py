"""
Web-form lead simulator.

Mimics real prospects filling out the "Talk to sales" form: it generates
plausible people attached to REAL companies (real domains, so the enrichment
agent's web search actually returns genuine firmographic data) and POSTs them
to the Flask form backend at irregular intervals — comfortably more than 5
submissions per 15-second window.

The email address is built with a Hunter-style pattern guesser: given a real
first/last name and a company's real domain, it picks a common corporate email
pattern (first.last@, flast@, first@, …) — the same trick lead-gen tools use to
"suspect" a work email from a name + domain.

RUN
    # terminal 1 — the real form backend (must be up; simulator posts to it)
    export HUBSPOT_TOKEN="pat-..."        # or rely on frontend/server.py's own load
    python frontend/server.py
    # terminal 2 — start firing leads
    python frontend/lead_simulator.py
    # terminal 3 — the enrichment pool consumes them
    python agent/orchestrator.py

Stop with Ctrl-C.
"""

import random
import signal
import sys
import time

import requests

# ── Config ────────────────────────────────────────────────────────────────────
FORM_URL      = "http://127.0.0.1:5000/submit"   # the Flask web-form backend
MIN_GAP_S     = 0.6      # min seconds between posts
MAX_GAP_S     = 2.4      # max seconds between posts  (avg ~1.5s → ~10 leads / 15s)
BURST_CHANCE  = 0.25     # chance a "tick" fires 2-3 leads at once (traffic spikes)
# With these defaults you get ~9-14 submissions per 15s — well above the ≥5 floor.
# ──────────────────────────────────────────────────────────────────────────────

# Real companies with real domains — enrichment will find genuine data for these.
COMPANIES = [
    ("Stripe",        "stripe.com"),
    ("Datadog",       "datadoghq.com"),
    ("Snowflake",     "snowflake.com"),
    ("Databricks",    "databricks.com"),
    ("HashiCorp",     "hashicorp.com"),
    ("Cloudflare",    "cloudflare.com"),
    ("Twilio",        "twilio.com"),
    ("Atlassian",     "atlassian.com"),
    ("MongoDB",       "mongodb.com"),
    ("Elastic",       "elastic.co"),
    ("GitLab",        "gitlab.com"),
    ("Okta",          "okta.com"),
    ("PagerDuty",     "pagerduty.com"),
    ("Confluent",     "confluent.io"),
    ("Segment",       "segment.com"),
    ("Notion",        "notion.so"),
    ("Airtable",      "airtable.com"),
    ("Asana",         "asana.com"),
    ("DocuSign",      "docusign.com"),
    ("Zendesk",       "zendesk.com"),
    ("ServiceNow",    "servicenow.com"),
    ("Workday",       "workday.com"),
    ("Coupa",         "coupa.com"),
    ("Braze",         "braze.com"),
    ("Amplitude",     "amplitude.com"),
]

FIRST_NAMES = [
    "James", "Maria", "David", "Priya", "Michael", "Sofia", "Daniel", "Aisha",
    "Robert", "Elena", "John", "Mei", "William", "Fatima", "Chris", "Olivia",
    "Kevin", "Ana", "Brian", "Yuki", "Marcus", "Nina", "Raj", "Sara",
    "Thomas", "Leila", "Andrew", "Grace", "Samuel", "Zoe",
]
LAST_NAMES = [
    "Smith", "Patel", "Johnson", "Garcia", "Nguyen", "Muller", "Chen", "Khan",
    "Brown", "Rossi", "Kim", "Lopez", "Wilson", "Ali", "Anderson", "Silva",
    "Taylor", "Kumar", "Martin", "Tanaka", "Davis", "Costa", "Lee", "Hansen",
    "Clark", "Haddad", "Walker", "Novak", "Young", "Sato",
]
JOB_TITLES = [
    "VP of Engineering", "Head of Data", "Director of Marketing", "CTO",
    "Product Manager", "Sales Operations Lead", "Solutions Architect",
    "Chief of Staff", "Platform Engineer", "Growth Lead",
    "Director of IT", "Analytics Manager", "Engineering Manager",
    "Head of RevOps", "Procurement Manager",
]

# Corporate email patterns to "guess" a work address from name + domain.
EMAIL_PATTERNS = [
    lambda f, l, d: f"{f}.{l}@{d}",   # jane.doe@acme.com
    lambda f, l, d: f"{f}{l}@{d}",    # janedoe@acme.com
    lambda f, l, d: f"{f[0]}{l}@{d}", # jdoe@acme.com
    lambda f, l, d: f"{f}@{d}",       # jane@acme.com
    lambda f, l, d: f"{f}_{l}@{d}",   # jane_doe@acme.com
]

_stop = False


def _sigint(sig, frame):
    global _stop
    _stop = True
    print("\nStopping simulator after current post…")


signal.signal(signal.SIGINT, _sigint)


def guess_email(first: str, last: str, domain: str) -> str:
    """Hunter-style: pick a plausible corporate email pattern for this person."""
    pattern = random.choice(EMAIL_PATTERNS)
    return pattern(first.lower(), last.lower(), domain)


def make_lead() -> dict:
    first = random.choice(FIRST_NAMES)
    last  = random.choice(LAST_NAMES)
    company, domain = random.choice(COMPANIES)
    return {
        "firstname": first,
        "lastname":  last,
        "email":     guess_email(first, last, domain),
        "company":   company,
        "jobtitle":  random.choice(JOB_TITLES),
        "website":   f"https://{domain}",
    }


def post_lead(lead: dict) -> None:
    try:
        r = requests.post(FORM_URL, json=lead, timeout=10)
        if r.ok:
            lead_id = r.json().get("id", "?")
            print(f"  ✓ posted  {lead['firstname']:8s} {lead['lastname']:9s} "
                  f"<{lead['email']:34s}> {lead['company']:12s} → id={lead_id}")
        else:
            print(f"  ✗ form rejected {r.status_code}: {r.text[:120]}")
    except requests.RequestException as e:
        print(f"  ✗ post failed ({e}). Is frontend/server.py running at {FORM_URL}?")


def main():
    print(f"Lead simulator → {FORM_URL}")
    print(f"Firing irregular bursts (~9-14 leads / 15s). Ctrl-C to stop.\n")

    posted = 0
    window_start = time.monotonic()
    window_count = 0

    while not _stop:
        n = random.choice([2, 3]) if random.random() < BURST_CHANCE else 1
        for _ in range(n):
            post_lead(make_lead())
            posted += 1
            window_count += 1

        # Report the rolling 15s rate so you can see the ≥5 floor is met.
        now = time.monotonic()
        if now - window_start >= 15:
            print(f"  … {window_count} leads in last {now - window_start:.0f}s "
                  f"({posted} total)\n")
            window_start = now
            window_count = 0

        time.sleep(random.uniform(MIN_GAP_S, MAX_GAP_S))

    print(f"\nSimulator stopped. {posted} lead(s) posted total.")


if __name__ == "__main__":
    main()
