"""Public data sources: SEMOpx day-ahead prices, GB gas price, SEMO capacity.

All three are open and need no API key.

- SEMOpx day-ahead market results (EA-001) through the SEMO reports API.
  Semicolon-separated, decimal commas, one block per market. The header also
  carries the EUR/GBP rate used in the auction.
- National Gas System Average Price, "SAP, Actual Day" (PUBOB603), p/kWh.
- SEMO monthly Registered Capacity report (BM-003, PUB_MnlyRegisteredCapacity).
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from datetime import date
from datetime import timedelta
from urllib.parse import urlencode
from urllib.request import Request
from urllib.request import urlopen

import pandas as pd

SEMO_LIST_URL = "https://reports.sem-o.com/api/v1/documents/static-reports"
SEMO_DOCUMENTS_URL = "https://reports.sem-o.com/documents"
DA_RESULTS_PREFIX = "MarketResult_SEM-DA_PWR-MRC-D+1"
NATIONAL_GAS_URL = "https://api.nationalgas.com/operationaldata/v1/publications/gasday"
SAP_PUBLICATION_ID = "PUBOB603"
CAPACITY_ROW_TAG = "PUB_MnlyRegisteredCapacity"
ZONES = ("ROI-DA", "NI-DA")
IRISH_TIME = "Europe/Dublin"
USER_AGENT = "isem-day-ahead-demo"


def http_get(url: str, body: bytes | None = None) -> bytes:
    headers = {"User-Agent": USER_AGENT}
    if body is not None:
        headers["Content-Type"] = "application/json"
    with urlopen(Request(url, data=body, headers=headers), timeout=120) as response:
        return response.read()


def semo_listing(**params) -> dict:
    return json.loads(http_get(f"{SEMO_LIST_URL}?{urlencode(params)}"))


def _document_url(listing: dict, resource_name: str) -> str:
    base = listing.get("resourceBaseUri") or SEMO_DOCUMENTS_URL
    return f"{base.rstrip('/')}/{resource_name}"


# ------------------------------------------------------ SEMOpx day-ahead prices


def find_day_ahead_results(delivery: date | None = None) -> str:
    """URL of the SEMOpx day-ahead results file for a delivery day (default: latest)."""
    params = {
        "DPuG_ID": "EA-001",
        "sort_by": "PublishTime",
        "order_by": "DESC",
        "page_size": 50,
    }
    if delivery is not None:
        params["Date"] = f">={delivery.isoformat()}<{(delivery + timedelta(days=1)).isoformat()}"
    listing = semo_listing(**params)
    for item in listing.get("items", []):
        if item["ResourceName"].startswith(DA_RESULTS_PREFIX):
            return _document_url(listing, item["ResourceName"])
    when = delivery.isoformat() if delivery else "the latest day"
    raise RuntimeError(f"No SEMOpx day-ahead results found for {when}")


def _cells(line: str) -> list[str]:
    return line.strip().rstrip(";").split(";")


def _number(text: str) -> float:
    text = text.strip()
    return float(text.replace(",", ".")) if text else float("nan")


def parse_day_ahead_results(text: str) -> tuple[pd.DataFrame, float]:
    """Index prices in EUR for each zone, and the auction's GBP-per-EUR rate.

    Returns a frame with columns zone, start_utc, minutes, price_eur_mwh.
    Only the first EUR index-price block of each market is read, which skips
    the member trade and portfolio sections later in the file.
    """
    lines = text.splitlines()
    gbp_per_eur = None
    market = None
    seen: set[str] = set()
    frames = []
    for i, line in enumerate(lines):
        cells = _cells(line)
        if not cells or not cells[0]:
            continue
        if cells[0] == "EUR" and len(cells) >= 3 and cells[1] == "GBP" and gbp_per_eur is None:
            gbp_per_eur = _number(cells[2])
        elif cells[0] == "Market" and len(cells) > 1:
            market = cells[1]
        elif (
            cells[0] == "Index prices"
            and cells[-1] == "EUR"
            and market in ZONES
            and market not in seen
        ):
            minutes = int(cells[1])
            times = _cells(lines[i + 1])
            prices = [_number(value) for value in _cells(lines[i + 2])]
            if len(times) != len(prices):
                raise ValueError(f"{market}: {len(times)} timestamps but {len(prices)} prices")
            frames.append(
                pd.DataFrame(
                    {
                        "zone": market,
                        "start_utc": pd.to_datetime(times, utc=True),
                        "minutes": minutes,
                        "price_eur_mwh": prices,
                    }
                )
            )
            seen.add(market)
    missing = set(ZONES) - seen
    if missing:
        raise ValueError(f"No EUR index prices for {sorted(missing)}")
    if gbp_per_eur is None:
        raise ValueError("No EUR/GBP rate in the file header")
    return pd.concat(frames, ignore_index=True), gbp_per_eur


def delivery_day(prices: pd.DataFrame) -> date:
    """The SEM trading day the prices cover.

    A SEM trading day runs from 23:00 the evening before to 23:00 on the day,
    Irish time, so the first period starts at 23:00 on the previous date.
    """
    first = prices["start_utc"].min().tz_convert(IRISH_TIME)
    return (first + pd.Timedelta(hours=1)).date()


# --------------------------------------------------------------- GB gas price


def fetch_sap(delivery: date) -> tuple[date, float]:
    """Latest SAP (p/kWh) for a gas day on or before the delivery day.

    SAP is published after each gas day, so for a day-ahead decision the most
    recent settled day is the best public proxy for the gas cost.
    """
    body = json.dumps(
        {
            "fromDate": (delivery - timedelta(days=10)).isoformat(),
            "toDate": delivery.isoformat(),
            "publicationIds": [SAP_PUBLICATION_ID],
            "latestValue": "Y",
        }
    ).encode()
    return parse_sap(http_get(NATIONAL_GAS_URL, body), delivery)


def parse_sap(payload: bytes, delivery: date) -> tuple[date, float]:
    data = json.loads(payload)
    rows = next(
        item["publications"] for item in data if item["publicationId"] == SAP_PUBLICATION_ID
    )
    frame = pd.DataFrame(rows)
    frame["gas_day"] = pd.to_datetime(frame["applicableFor"]).dt.date
    frame["value"] = pd.to_numeric(frame["value"], errors="coerce")
    frame = frame.dropna(subset=["value"])
    frame = frame[frame["gas_day"] <= delivery].sort_values("gas_day")
    if frame.empty:
        raise RuntimeError(f"No SAP published on or before {delivery}")
    latest = frame.iloc[-1]
    return latest["gas_day"], float(latest["value"])


# ------------------------------------------------------- SEMO registered capacity


def fetch_registered_capacity(on_or_before: date | None = None) -> tuple[pd.DataFrame, str]:
    params = {"DPuG_ID": "BM-003", "sort_by": "PublishTime", "order_by": "DESC", "page_size": 1}
    if on_or_before is not None:
        params["Date"] = f"<={on_or_before.isoformat()}"
    listing = semo_listing(**params)
    items = listing.get("items", [])
    if not items:
        raise RuntimeError("SEMO returned no Registered Capacity reports")
    xml_bytes = http_get(_document_url(listing, items[0]["ResourceName"]))
    return parse_registered_capacity(xml_bytes), items[0]["Date"]


def parse_registered_capacity(xml_bytes: bytes) -> pd.DataFrame:
    root = ET.fromstring(xml_bytes)
    frame = pd.DataFrame([row.attrib for row in root.iter(CAPACITY_ROW_TAG)])
    frame["RegisteredCapacity"] = pd.to_numeric(frame["RegisteredCapacity"], errors="coerce")
    return frame
