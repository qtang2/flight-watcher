"""
Flight price watcher: MEL → KMG.

Runs daily on GitHub Actions. Queries the Amadeus Self-Service API for a
rolling window of departure dates, records the cheapest round-trip per
departure date, and appends the overall daily minimum to a history file.

The data.json produced here is consumed by docs/index.html (the page mom reads).

Environment variables required:
    AMADEUS_CLIENT_ID
    AMADEUS_CLIENT_SECRET

Optional:
    ORIGIN              (default MEL)
    DESTINATION         (default KMG)
    TRIP_LENGTH_DAYS    (default 21)
    SCAN_DAYS_AHEAD     (default 90)
    SCAN_STEP_DAYS      (default 3)
"""

from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass, asdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import requests

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

AMADEUS_BASE = "https://test.api.amadeus.com"  # swap to api.amadeus.com in prod
DATA_PATH = Path(__file__).parent / "docs" / "data.json"

ORIGIN = os.getenv("ORIGIN", "MEL")
DESTINATION = os.getenv("DESTINATION", "KMG")
TRIP_LENGTH_DAYS = int(os.getenv("TRIP_LENGTH_DAYS", "21"))
SCAN_DAYS_AHEAD = int(os.getenv("SCAN_DAYS_AHEAD", "90"))
SCAN_STEP_DAYS = int(os.getenv("SCAN_STEP_DAYS", "3"))
ADULTS = 1
CURRENCY = "AUD"
HISTORY_CAP = 365  # keep at most a year of daily history

# Friendly Chinese names for the carriers most likely to fly MEL<->KMG
AIRLINE_NAMES_ZH = {
    "CA": "中国国航",
    "MU": "中国东方航空",
    "CZ": "中国南方航空",
    "3U": "四川航空",
    "MF": "厦门航空",
    "HU": "海南航空",
    "HX": "香港航空",
    "CX": "国泰航空",
    "SQ": "新加坡航空",
    "MH": "马来西亚航空",
    "AK": "亚洲航空",
    "TR": "酷航",
    "QF": "澳洲航空",
    "JQ": "捷星航空",
    "VA": "维珍澳洲",
    "TG": "泰国国际航空",
    "VN": "越南航空",
}


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class Offer:
    depart_date: str
    return_date: str
    price_aud: float
    airline: str
    airline_name_zh: str
    stops_out: int
    duration_out: str  # ISO 8601 duration, e.g. PT15H30M


# ---------------------------------------------------------------------------
# Amadeus client
# ---------------------------------------------------------------------------

class Amadeus:
    def __init__(self, client_id: str, client_secret: str) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self._token: Optional[str] = None
        self._token_expiry: float = 0.0
        self.session = requests.Session()

    def _auth(self) -> str:
        if self._token and time.time() < self._token_expiry - 30:
            return self._token
        resp = self.session.post(
            f"{AMADEUS_BASE}/v1/security/oauth2/token",
            data={
                "grant_type": "client_credentials",
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            },
            timeout=15,
        )
        resp.raise_for_status()
        payload = resp.json()
        self._token = payload["access_token"]
        self._token_expiry = time.time() + payload.get("expires_in", 1700)
        return self._token

    def flight_offers(
        self,
        origin: str,
        destination: str,
        depart: date,
        ret: date,
    ) -> list[dict]:
        params = {
            "originLocationCode": origin,
            "destinationLocationCode": destination,
            "departureDate": depart.isoformat(),
            "returnDate": ret.isoformat(),
            "adults": ADULTS,
            "currencyCode": CURRENCY,
            "max": 5,
            "nonStop": "false",
        }
        headers = {"Authorization": f"Bearer {self._auth()}"}

        for attempt in range(3):
            resp = self.session.get(
                f"{AMADEUS_BASE}/v2/shopping/flight-offers",
                params=params,
                headers=headers,
                timeout=30,
            )
            if resp.status_code == 429:
                wait = 2 ** attempt
                print(f"  rate-limited, sleeping {wait}s", file=sys.stderr)
                time.sleep(wait)
                continue
            if resp.status_code == 401:
                self._token = None
                headers = {"Authorization": f"Bearer {self._auth()}"}
                continue
            if not resp.ok:
                print(f"  API error {resp.status_code}: {resp.text[:200]}", file=sys.stderr)
                return []
            return resp.json().get("data", [])
        return []


# ---------------------------------------------------------------------------
# Offer parsing
# ---------------------------------------------------------------------------

def parse_cheapest(raw_offers: list[dict], depart: date, ret: date) -> Optional[Offer]:
    best: Optional[Offer] = None
    for o in raw_offers:
        try:
            price = float(o["price"]["grandTotal"])
            itineraries = o["itineraries"]
            outbound = itineraries[0]
            segments = outbound["segments"]
            airline = segments[0]["carrierCode"]
            stops_out = len(segments) - 1
            duration_out = outbound.get("duration", "")
        except (KeyError, IndexError, ValueError):
            continue

        if best is None or price < best.price_aud:
            best = Offer(
                depart_date=depart.isoformat(),
                return_date=ret.isoformat(),
                price_aud=round(price, 2),
                airline=airline,
                airline_name_zh=AIRLINE_NAMES_ZH.get(airline, airline),
                stops_out=stops_out,
                duration_out=duration_out,
            )
    return best


# ---------------------------------------------------------------------------
# Currency
# ---------------------------------------------------------------------------

def fetch_aud_to_cny() -> float:
    """Free, no-key FX API. Falls back to a sensible constant."""
    try:
        r = requests.get("https://open.er-api.com/v6/latest/AUD", timeout=10)
        r.raise_for_status()
        return float(r.json()["rates"]["CNY"])
    except Exception as exc:
        print(f"  FX fetch failed ({exc}), using fallback 4.7", file=sys.stderr)
        return 4.7


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

def load_existing() -> dict:
    if DATA_PATH.exists():
        try:
            return json.loads(DATA_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"history": []}


def save(data: dict) -> None:
    DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
    DATA_PATH.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# Verdict logic
# ---------------------------------------------------------------------------

def compute_verdict(today_min: float, history: list[dict]) -> dict:
    recent = [h["min_price_aud"] for h in history[-30:] if h.get("min_price_aud")]
    if len(recent) < 5:
        return {
            "level": "unknown",
            "label_zh": "数据还在收集中",
            "detail_zh": "再等几天就能判断价格是高是低了",
            "avg_30d": None,
        }
    avg = sum(recent) / len(recent)
    ratio = today_min / avg

    if ratio <= 0.90:
        level, label, detail = "good", "好价格，建议购买！", "今天的价格明显低于最近平均水平"
    elif ratio <= 1.10:
        level, label, detail = "okay", "价格适中，可以再观察", "今天的价格在最近平均水平附近"
    else:
        level, label, detail = "high", "价格偏高，建议再等等", "今天的价格高于最近平均水平"

    return {
        "level": level,
        "label_zh": label,
        "detail_zh": detail,
        "avg_30d": round(avg, 2),
    }


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    client_id = os.getenv("AMADEUS_CLIENT_ID")
    client_secret = os.getenv("AMADEUS_CLIENT_SECRET")
    if not client_id or not client_secret:
        print("ERROR: AMADEUS_CLIENT_ID and AMADEUS_CLIENT_SECRET must be set", file=sys.stderr)
        return 1

    amadeus = Amadeus(client_id, client_secret)

    today = date.today()
    start = today + timedelta(days=7)  # skip very-near-term (usually expensive and unhelpful)
    scan_dates = [
        start + timedelta(days=i)
        for i in range(0, SCAN_DAYS_AHEAD, SCAN_STEP_DAYS)
    ]

    print(f"Scanning {len(scan_dates)} departure dates for {ORIGIN} → {DESTINATION}")
    print(f"Round-trip length: {TRIP_LENGTH_DAYS} days\n")

    offers: list[Offer] = []
    for d in scan_dates:
        r = d + timedelta(days=TRIP_LENGTH_DAYS)
        print(f"  {d} → {r}", end=" ... ", flush=True)
        raw = amadeus.flight_offers(ORIGIN, DESTINATION, d, r)
        best = parse_cheapest(raw, d, r)
        if best:
            print(f"AUD ${best.price_aud:.0f} ({best.airline_name_zh}, {best.stops_out} 转机)")
            offers.append(best)
        else:
            print("no offers")
        time.sleep(0.25)  # polite spacing

    if not offers:
        print("\nNo offers returned at all. Aborting without updating data.json.", file=sys.stderr)
        return 2

    offers.sort(key=lambda o: o.price_aud)
    today_min_price = offers[0].price_aud

    existing = load_existing()
    history = existing.get("history", [])
    today_iso = today.isoformat()
    # replace today's entry if the job ran twice in one day, otherwise append
    history = [h for h in history if h.get("date") != today_iso]
    history.append({"date": today_iso, "min_price_aud": today_min_price})
    history = history[-HISTORY_CAP:]

    verdict = compute_verdict(today_min_price, history)
    fx = fetch_aud_to_cny()

    data = {
        "last_updated": datetime.now(timezone.utc).isoformat(),
        "origin": ORIGIN,
        "destination": DESTINATION,
        "currency": CURRENCY,
        "aud_to_cny": round(fx, 4),
        "trip_length_days": TRIP_LENGTH_DAYS,
        "cheapest_today": asdict(offers[0]),
        "today_results": [asdict(o) for o in offers],
        "verdict": verdict,
        "history": history,
    }

    save(data)
    print(f"\nWrote {DATA_PATH}")
    print(f"Cheapest today: AUD ${today_min_price:.2f} on {offers[0].depart_date}")
    print(f"Verdict: {verdict['label_zh']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
