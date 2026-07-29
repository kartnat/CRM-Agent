import os
from . import secrets

OPENAI_API_KEY = secrets.OPENAI_API_KEY
OPENAI_MODEL   = secrets.OPENAI_MODEL
HUBSPOT_TOKEN  = secrets.HUBSPOT_TOKEN
TAVILY_API_KEY = secrets.TAVILY_API_KEY

# Push into env so third-party clients (openai, tavily, requests) pick them up
os.environ["OPENAI_API_KEY"] = OPENAI_API_KEY
os.environ["HUBSPOT_TOKEN"]  = HUBSPOT_TOKEN
if TAVILY_API_KEY:
    os.environ["TAVILY_API_KEY"] = TAVILY_API_KEY

MAX_RESEARCH_STEPS     = 8
ENRICHMENT_DONE_STATUS = "OPEN"

# Maps FirmographicData field names → HubSpot contact property names
HUBSPOT_FIELD_MAP: dict[str, str] = {
    "company_name":         "company",
    "website":              "website",
    "industry":             "industry",
    "employee_count":       "employee_count",
    "annual_revenue_usd":   "annual_revenue_usd",
    "hq_city":              "city",
    "hq_state":             "state",
    "hq_country":           "country",
    "company_description":  "company_description",
    "linkedin_company_url": "linkedin_company_url",
    "person_linkedin_url":  "person_linkedin_url",
    "enrichment_notes":     "enrichment_notes",
}
