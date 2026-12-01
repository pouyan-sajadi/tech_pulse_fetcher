"""Collect contract-level Polymarket moves from PredictionScan's public MCP."""

import asyncio
import logging
import math
import re
from time import monotonic
from urllib.parse import urlsplit

from mcp import Client


MCP_URL = "https://mcp.predictionscan.org/mcp"
CATEGORIES = {
    "tech": ("Technology (General)", 6),
    "science": ("Science/Research", 4),
    "crypto": ("Blockchain/Crypto", 3),
}


def _number(value, low, high=math.inf):
    return type(value) in (int, float) and low <= value < math.inf and value <= high


def _market(row, category):
    if not isinstance(row, dict):
        return None
    question, outcome, slug, url = (row.get(key) for key in ("title", "outcome_label", "market_slug", "url"))
    if not all(isinstance(value, str) and value.strip() for value in (question, outcome, slug, url)):
        return None
    if not re.fullmatch(r"[a-z0-9-]+", slug):
        return None
    try:
        link = urlsplit(url)
    except ValueError:
        return None
    if (link.scheme != "https" or link.netloc != "predictionscan.org"
            or link.path != f"/market/{slug}"):
        return None

    probability = row.get("probability")
    change = row.get("change_24h_pts")
    volume = row.get("volume_24h_usd")
    if not (_number(probability, 0, 1) and _number(change, -100, 100) and _number(volume, 0)):
        return None
    return {
        "question": question.strip(),
        "outcome": outcome.strip(),
        "probability": probability,
        "change_24h_points": change,
        "volume_24h_usd": volume,
        "category": CATEGORIES[category][0],
        "url": f"https://predictionscan.org/market/{slug}",
    }


async def _fetch_category(client, category):
    try:
        async with asyncio.timeout(8):
            result = await client.call_tool("get_market_movers", {"category": category, "limit": 10})
    except Exception as error:
        logging.warning("predictionscan category=%s error=%s", category, type(error).__name__)
        return []

    payload = result.structured_content
    if (result.is_error or not isinstance(payload, dict) or payload.get("kind") != "movers"
            or payload.get("category") != category or not isinstance(payload.get("items"), list)):
        logging.warning("predictionscan category=%s invalid_tool_result", category)
        return []

    rows = payload["items"]
    # The provider orders by absolute move and may return several thresholds for one event.
    _, limit = CATEGORIES[category]
    by_event = {}
    for row in rows:
        if market := _market(row, category):
            title = row.get("event_title")
            event = title.strip() if isinstance(title, str) and title.strip() else market["question"]
            by_event.setdefault(event, market)
    markets = list(by_event.values())[:limit]
    logging.info("predictionscan category=%s returned=%d usable=%d", category, len(rows), len(markets))
    return markets


async def collect_prediction_markets(limit=10):
    started = monotonic()
    try:
        async with asyncio.timeout(15), Client(MCP_URL) as client:
            batches = await asyncio.gather(*(_fetch_category(client, category) for category in CATEGORIES))
    except Exception as error:
        logging.warning("predictionscan unavailable error=%s", type(error).__name__)
        return []

    by_url = {}
    for batch in batches:
        for market in batch:
            by_url.setdefault(market["url"], market)
    markets = sorted(by_url.values(), key=lambda market: abs(market["change_24h_points"]), reverse=True)[:limit]
    logging.info("predictionscan selected=%d elapsed_ms=%d", len(markets), (monotonic() - started) * 1000)
    return markets
