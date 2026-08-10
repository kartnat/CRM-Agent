"""Research tools available to the enrichment agent."""

import logging
import os
import requests as _requests
from langchain_core.tools import tool

logger = logging.getLogger(__name__)


@tool
def web_search(query: str) -> str:
    """Search the web for information about a company or person.
    Use targeted queries like: 'Acme Corp company overview employees revenue'
    or 'Jane Smith Acme Corp LinkedIn'.
    """
    tavily_key = os.environ.get("TAVILY_API_KEY", "")
    backend = "tavily" if tavily_key else "duckduckgo"
    logger.debug("web_search [%s] query=%r", backend, query)

    if tavily_key:
        from tavily import TavilyClient
        client = TavilyClient(api_key=tavily_key)
        resp     = client.search(query, max_results=5)
        results = resp.get("results", [])
        snippets = [
            f"[{r['title']}]\n{r['url']}\n{r.get('content', '')[:600]}"
            for r in results
        ]
        logger.debug("web_search got %d result(s)", len(results))
        return "\n\n---\n\n".join(snippets) or "No results."
    else:
        from duckduckgo_search import DDGS
        with DDGS() as ddgs:
            results = list(ddgs.text(query, max_results=5))
        snippets = [
            f"[{r['title']}]\n{r['href']}\n{r['body'][:600]}"
            for r in results
        ]
        logger.debug("web_search got %d result(s)", len(results))
        return "\n\n---\n\n".join(snippets) or "No results."


@tool
def get_domain_info(domain: str) -> str:
    """Look up basic company metadata from a domain name using Clearbit's free autocomplete API.
    Pass just the bare domain, e.g. 'acme.com' (no https:// or www).
    Returns name, domain, and logo URL when found.
    """
    domain = (
        domain.lower()
        .replace("https://", "")
        .replace("http://", "")
        .replace("www.", "")
        .split("/")[0]
        .strip()
    )
    logger.debug("get_domain_info domain=%r", domain)
    try:
        r = _requests.get(
            "https://autocomplete.clearbit.com/v1/companies/suggest",
            params={"query": domain},
            timeout=6,
        )
        if r.ok:
            hits = r.json()
            if hits:
                c = hits[0]
                result = (
                    f"Company: {c.get('name')}\n"
                    f"Domain: {c.get('domain')}\n"
                    f"Logo: {c.get('logo')}"
                )
                logger.debug("get_domain_info found: %s", c.get("name"))
                return result
    except Exception as exc:
        logger.warning("get_domain_info failed for %r: %s", domain, exc)
    return f"No Clearbit entry found for domain: {domain}"
