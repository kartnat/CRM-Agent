"""LangGraph enrichment workflow.

State flow:
  load_contact → research ⇄ tools (ReAct loop) → extract → write_back → END
"""

import logging
from typing import Annotated, Optional
from pydantic import BaseModel, Field
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage, AIMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import StateGraph, END
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from typing_extensions import TypedDict

from .config import OPENAI_MODEL, MAX_RESEARCH_STEPS, HUBSPOT_FIELD_MAP, ENRICHMENT_DONE_STATUS
from .tools import web_search, get_domain_info
from .prompts import RESEARCH_SYSTEM, EXTRACT_SYSTEM
from .hubspot_ops import fetch_contact, patch_contact

logger = logging.getLogger(__name__)

TOOLS = [web_search, get_domain_info]


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

class EnrichState(TypedDict):
    contact_id: str
    contact: dict
    messages: Annotated[list[BaseMessage], add_messages]
    enriched: dict
    error: Optional[str]


# ---------------------------------------------------------------------------
# Structured extraction schema
# ---------------------------------------------------------------------------

class FirmographicData(BaseModel):
    company_name: Optional[str] = Field(None, description="Official company name")
    website: Optional[str] = Field(None, description="Company website URL (with https://)")
    industry: Optional[str] = Field(None, description="Industry or sector, e.g. 'SaaS', 'Healthcare'")
    employee_count: Optional[str] = Field(None, description="Employee count or range, e.g. '50-200', '5000'")
    annual_revenue_usd: Optional[str] = Field(None, description="Annual revenue estimate, e.g. '$10M-$50M'")
    hq_city: Optional[str] = Field(None, description="Headquarters city")
    hq_state: Optional[str] = Field(None, description="Headquarters state or province")
    hq_country: Optional[str] = Field(None, description="Headquarters country")
    company_description: Optional[str] = Field(None, description="2-3 sentence company description")
    linkedin_company_url: Optional[str] = Field(None, description="LinkedIn company page URL")
    person_linkedin_url: Optional[str] = Field(None, description="Contact's personal LinkedIn URL")
    enrichment_notes: Optional[str] = Field(None, description="Brief summary of sources and confidence level")


# ---------------------------------------------------------------------------
# Nodes
# ---------------------------------------------------------------------------

def load_contact_node(state: EnrichState) -> dict:
    contact_id = state["contact_id"]
    logger.info("load_contact  id=%s", contact_id)
    props = fetch_contact(contact_id)
    email   = props.get("email", "")
    name    = f"{props.get('firstname', '')} {props.get('lastname', '')}".strip()
    company = props.get("company", "")
    domain  = email.split("@")[-1] if "@" in email else ""

    logger.info("load_contact  resolved: name=%r  company=%r  domain=%r", name, company, domain)

    user_msg = HumanMessage(content=(
        f"Research this lead:\n"
        f"  Name:        {name or 'unknown'}\n"
        f"  Email:       {email}\n"
        f"  Email domain:{domain}\n"
        f"  Company:     {company or 'unknown'}\n"
        f"  Job title:   {props.get('jobtitle', 'unknown')}\n\n"
        f"Find all firmographic information about their company. "
        f"When you have enough, summarize everything you found."
    ))
    return {
        "contact": props,
        "messages": [SystemMessage(content=RESEARCH_SYSTEM), user_msg],
        "enriched": {},
        "error": None,
    }


def research_node(state: EnrichState) -> dict:
    tool_rounds = sum(
        1 for m in state["messages"]
        if hasattr(m, "tool_calls") and m.tool_calls
    )
    logger.info("research  round=%d/%d", tool_rounds + 1, MAX_RESEARCH_STEPS)

    llm = ChatOpenAI(model=OPENAI_MODEL, temperature=0).bind_tools(TOOLS)
    response = llm.invoke(state["messages"])

    if isinstance(response, AIMessage) and response.tool_calls:
        calls = [f"{tc['name']}({tc['args']})" for tc in response.tool_calls]
        logger.info("research  LLM requested tools: %s", ", ".join(calls))
    else:
        preview = str(response.content)[:120].replace("\n", " ")
        logger.info("research  LLM final response (no tool calls): %s…", preview)

    return {"messages": [response]}


def extract_node(state: EnrichState) -> dict:
    logger.info("extract  compiling research into firmographic fields")
    research_text = "\n\n".join(
        str(m.content)
        for m in state["messages"]
        if not isinstance(m, SystemMessage) and getattr(m, "content", None)
    )
    logger.debug("extract  research_text length=%d chars", len(research_text))

    llm = ChatOpenAI(model=OPENAI_MODEL, temperature=0)
    data: FirmographicData = llm.with_structured_output(FirmographicData).invoke([
        SystemMessage(content=EXTRACT_SYSTEM),
        HumanMessage(content=f"Research notes:\n\n{research_text}"),
    ])

    raw_fields = data.model_dump(exclude_none=True)
    logger.debug("extract  raw fields: %s", raw_fields)

    hs_props: dict[str, str] = {}
    for src_key, hs_key in HUBSPOT_FIELD_MAP.items():
        val = raw_fields.get(src_key)
        if val is not None:
            hs_props[hs_key] = str(val)

    logger.info("extract  mapped %d HubSpot field(s): %s", len(hs_props), list(hs_props.keys()))
    return {"enriched": hs_props}


def write_back_node(state: EnrichState) -> dict:
    contact_id = state["contact_id"]
    props = dict(state["enriched"])
    props["hs_lead_status"] = ENRICHMENT_DONE_STATUS
    logger.info("write_back  id=%s  status→%s  fields=%s",
                contact_id, ENRICHMENT_DONE_STATUS, list(props.keys()))
    patch_contact(contact_id, props)
    logger.info("write_back  done  id=%s", contact_id)
    return {}


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------

def route_research(state: EnrichState) -> str:
    """Continue tool loop until the LLM stops calling tools or step limit is hit."""
    messages = state["messages"]
    tool_rounds = sum(
        1 for m in messages
        if hasattr(m, "tool_calls") and m.tool_calls
    )
    if tool_rounds >= MAX_RESEARCH_STEPS:
        logger.warning("route_research  step limit (%d) reached, forcing extract", MAX_RESEARCH_STEPS)
        return "extract"
    last = messages[-1]
    if hasattr(last, "tool_calls") and last.tool_calls:
        return "tools"
    return "extract"


# ---------------------------------------------------------------------------
# Graph assembly
# ---------------------------------------------------------------------------

def build_graph():
    g = StateGraph(EnrichState)

    g.add_node("load_contact", load_contact_node)
    g.add_node("research",     research_node)
    g.add_node("tools",        ToolNode(TOOLS))
    g.add_node("extract",      extract_node)
    g.add_node("write_back",   write_back_node)

    g.set_entry_point("load_contact")
    g.add_edge("load_contact", "research")
    g.add_conditional_edges("research", route_research, {
        "tools":   "tools",
        "extract": "extract",
    })
    g.add_edge("tools",      "research")
    g.add_edge("extract",    "write_back")
    g.add_edge("write_back", END)

    return g.compile()


_graph = None


def get_graph():
    global _graph
    if _graph is None:
        _graph = build_graph()
    return _graph
