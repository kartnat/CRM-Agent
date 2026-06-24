"""
HubSpot read/write demo — the smallest possible "it works" script.

What it does:
  1. Creates a new contact (you'll see it under CRM -> Contacts)
  2. Sets a custom property `lead_score` on that contact
  3. Reads the contact back and prints it, confirming the write landed

SETUP (one time):
  1. In HubSpot: Settings -> Integrations -> Private Apps -> Create a private app
  2. Scopes tab: add  crm.objects.contacts.read  and  crm.objects.contacts.write
  3. Create the app, copy the access token (starts with 'pat-')
  4. Create the custom property 'lead_score' (see note at bottom of this file),
     OR comment out the lead_score lines for your very first run.

RUN:
  export HUBSPOT_TOKEN="pat-xxxxxxxx"
  pip install requests
  python hubspot_demo.py
"""

import os
import sys
import requests

TOKEN = os.environ.get("HUBSPOT_TOKEN")
if not TOKEN:
    sys.exit("Set HUBSPOT_TOKEN env var first:  export HUBSPOT_TOKEN='pat-...'")

BASE = "https://api.hubapi.com"
HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Content-Type": "application/json",
}

def list_writable_contact_properties() -> None:
    resp = requests.get(f"{BASE}/crm/v3/properties/contacts", headers=HEADERS)
    resp.raise_for_status()
    for p in resp.json()["results"]:
        meta = p.get("modificationMetadata", {})
        if p.get("calculated") or meta.get("readOnlyValue"):
            continue
        print(f"{p['name']:40s} {p['type']:10s} {p.get('label','')}")

def create_contact(email: str, first: str, last: str, followercount: int, lead_score: int | None = None) -> str:
    """Create a contact and return its HubSpot ID."""
    properties = {
        "email": email,
        "firstname": first,
        "lastname": last,
        "followercount": followercount
    }
    # custom property — requires that you've created 'lead_score' in HubSpot first
    if lead_score is not None:
        properties["lead_score"] = str(lead_score)

    resp = requests.post(
        f"{BASE}/crm/v3/objects/contacts",
        headers=HEADERS,
        json={"properties": properties},
    )
    if not resp.ok:
        print(f"❌ HubSpot {resp.status_code}: {resp.text}")
        resp.raise_for_status()
    contact_id = resp.json()["id"]
    print(f"✅ Created contact id={contact_id}  ({first} {last}, {email})")
    return contact_id


def read_contact(contact_id: str, extra_props: list[str] | None = None) -> dict:
    """Read a contact back by ID and return its properties."""
    props = ["email", "firstname", "lastname"] + (extra_props or [])
    resp = requests.get(
        f"{BASE}/crm/v3/objects/contacts/{contact_id}",
        headers=HEADERS,
        params={"properties": ",".join(props)},
    )
    resp.raise_for_status()
    data = resp.json()["properties"]
    print(f"📖 Read contact id={contact_id}:")
    for k, v in data.items():
        print(f"     {k}: {v}")
    return data


if __name__ == "__main__":
    # 1 + 2: create a contact with a custom lead_score property
    #   (drop lead_score=... on your very first run if you haven't made the property yet)
    # list_writable_contact_properties()
    # sys.exit()

    # cid = create_contact(
    #     email="ada.lovelace@example.com",
    #     first="Ada",
    #     last="Lovelace",
    #     followercount = 150
    #     #lead_score=87,
    # )

    # 3: read it back to confirm the write landed
    read_contact(507669880543, extra_props=["followercount"])

    print("\nNow open HubSpot -> CRM -> Contacts and you should see Ada Lovelace.")
    print("Click her, and you'll see the properties (including lead_score) you just wrote.")

# ---------------------------------------------------------------------------
# Creating the custom 'lead_score' property (one time), if you want it:
#   Settings -> Data Management -> Properties -> Contact properties ->
#   Create property:  label "Lead Score", internal name "lead_score",
#   field type = Number.
# Until that property exists, HubSpot will reject writes to lead_score, so
# either create it or comment out the lead_score parts for the first run.
# ---------------------------------------------------------------------------