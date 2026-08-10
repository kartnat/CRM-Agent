"""
homeharvest_api.py — HTTP API wrapper around the pyzill for_rent search.

POST /query  with JSON payload:
  {
    "top_n":          10,                        # number of listings to return
    "search_address": "Castro Valley, CA 94546", # optional, falls back to default
    "radius_miles":   5,                         # optional
    "min_sqft":       2400,                      # optional
    "max_price":      7000,                      # optional
    "pop_new":        false                      # optional; true = only post listings not in cache
  }

Returns JSON:
  {
    "status":          "ok",
    "listings_count":  N,
    "webhook_status":  200,
    "listings":        [...]
  }

Run with:
  python homeharvest_api.py
Then send requests to http://<your-ip>:5050/query
"""

import math
import os
import time
import urllib.request
import urllib.parse
import json
from datetime import datetime
from flask import Flask, request, jsonify
import requests
import pyzill

app = Flask(__name__)

# ── DEFAULT CONFIG (overridable per-request via payload) ─────────────────────
DEFAULT_SEARCH_ADDRESS = "Castro Valley, CA 94546"
DEFAULT_RADIUS_MILES   = 10
DEFAULT_MIN_SQFT       = 2400
DEFAULT_MAX_PRICE      = 7000
DEFAULT_TOP_N          = 10
DEFAULT_POP_NEW        = False

CACHE_FILE  = "listings_cache.json"
WEBHOOK_URL = "https://hook.us2.make.com/e1j1412cfxwortikn5g6c2lx7uxvl3ba"
# ─────────────────────────────────────────────────────────────────────────────


def geocode(address: str) -> tuple[float, float]:
    params = urllib.parse.urlencode({"q": address, "format": "json", "limit": 1})
    url = f"https://nominatim.openstreetmap.org/search?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": "pyzill-api/1.0"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        results = json.loads(resp.read())
    if not results:
        raise ValueError(f"Could not geocode: {address!r}")
    return float(results[0]["lat"]), float(results[0]["lon"])


def radius_to_bbox(lat: float, lon: float, miles: float) -> tuple[float, float, float, float]:
    delta_lat = miles / 69.0
    delta_lon = miles / (69.0 * math.cos(math.radians(lat)))
    return lat + delta_lat, lon + delta_lon, lat - delta_lat, lon - delta_lon


def miles_to_zoom(miles: float) -> int:
    if miles <= 0.5:  return 15
    if miles <= 1:    return 14
    if miles <= 2:    return 13
    if miles <= 5:    return 12
    if miles <= 10:   return 11
    if miles <= 20:   return 10
    return 9


def load_cache() -> dict:
    if os.path.exists(CACHE_FILE):
        with open(CACHE_FILE) as f:
            return json.load(f)
    return {}


def save_cache(cache: dict) -> None:
    with open(CACHE_FILE, "w") as f:
        json.dump(cache, f, indent=2, default=str)


@app.route("/query", methods=["POST"])
def query():
    payload = request.get_json(silent=True) or {}

    search_address = payload.get("search_address", DEFAULT_SEARCH_ADDRESS)
    radius_miles   = float(payload.get("radius_miles", DEFAULT_RADIUS_MILES))
    min_sqft       = payload.get("min_sqft", DEFAULT_MIN_SQFT)
    max_price      = payload.get("max_price", DEFAULT_MAX_PRICE)
    top_n          = int(payload.get("top_n", DEFAULT_TOP_N))
    pop_new        = bool(payload.get("pop_new", DEFAULT_POP_NEW))

    today = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    try:
        lat, lon = geocode(search_address)
    except Exception as e:
        return jsonify({"status": "error", "message": f"Geocode failed: {e}"}), 400

    time.sleep(1)  # Nominatim rate-limit courtesy pause

    ne_lat, ne_lon, sw_lat, sw_lon = radius_to_bbox(lat, lon, radius_miles)
    zoom = miles_to_zoom(radius_miles)

    try:
        results = pyzill.for_rent(
            pagination=1,
            search_value=search_address,
            is_entire_place=True,
            is_room=False,
            min_beds=None,
            max_beds=None,
            min_bathrooms=None,
            max_bathrooms=None,
            min_price=None,
            max_price=max_price,
            ne_lat=ne_lat,
            ne_long=ne_lon,
            sw_lat=sw_lat,
            sw_long=sw_lon,
            zoom_value=zoom,
            min_sqft=min_sqft,
        )
    except Exception as e:
        return jsonify({"status": "error", "message": f"pyzill search failed: {e}"}), 500

    all_listings = [l for l in results.get("mapResults", []) if l.get("zpid")][:top_n]

    cache = load_cache()

    if pop_new:
        seen_zpids = set(cache.keys())
        listings_to_process = [l for l in all_listings if str(l["zpid"]) not in seen_zpids]
    else:
        listings_to_process = all_listings

    details = []

    for listing in listings_to_process:
        zpid       = str(listing.get("zpid"))
        address    = listing.get("address", "N/A")
        price      = listing.get("price", "N/A")
        sqft       = listing.get("area", listing.get("livingArea", "N/A"))
        detail_url = f"https://www.zillow.com/homedetails/any-title/{zpid}_zpid/"

        record = {
            "zpid":       zpid,
            "date_found": today,
            "address":    address,
            "price":      price,
            "sqft":       sqft,
            "url":        detail_url,
        }

        try:
            detail = pyzill.get_from_home_id(zpid)

            description   = detail.get("description", "").strip()
            whats_special = detail.get("whats_special", "").strip()
            facts         = detail.get("facts_and_features", {})

            image_urls = []
            for photo in detail.get("originalPhotos", []):
                jpegs = photo.get("mixedSources", {}).get("jpeg", [])
                if jpegs:
                    best = max(jpegs, key=lambda j: j.get("width", 0))
                    image_urls.append(best["url"])

            record["description"] = description
            record["image_urls"]  = image_urls
            if whats_special and whats_special != description:
                record["whats_special"] = whats_special
            record.update(facts)
        except Exception:
            pass

        details.append(record)
        cache[zpid] = record

    if not pop_new:
        save_cache({r["zpid"]: r for r in details})
    elif details:
        save_cache(cache)

    webhook_status = None
    if details:
        try:
            resp = requests.post(WEBHOOK_URL, json={"listings": details}, timeout=15)
            webhook_status = resp.status_code
        except Exception as e:
            webhook_status = f"error: {e}"

    return jsonify({
        "status":         "ok",
        "listings_count": len(details),
        "webhook_status": webhook_status,
        "listings":       details,
    })


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"})


if __name__ == "__main__":
    # 0.0.0.0 makes the server reachable from other machines on your network.
    # Your buddy should POST to http://<your-local-ip>:5050/query
    # To find your IP: run `ipconfig getifaddr en0` on Mac.
    # For internet access from outside your network, use ngrok: ngrok http 5050
    app.run(host="0.0.0.0", port=5050, debug=False)
