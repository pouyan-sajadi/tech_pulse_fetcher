from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from src.prediction_scan import collect_prediction_markets


MARKET = {
    "title": "Will the new chip ship this year?",
    "event_title": "When will the chip ship?",
    "outcome_label": "This year",
    "market_slug": "chip-ships-this-year",
    "url": "https://predictionscan.org/market/chip-ships-this-year?ref=mcp",
    "probability": 0.42,
    "change_24h_pts": -5.5,
    "volume_24h_usd": 12000,
}


def tool_result(category, items):
    return SimpleNamespace(is_error=False, structured_content={
        "kind": "movers", "category": category, "items": items,
    })


class PredictionScanTests(unittest.IsolatedAsyncioTestCase):
    async def test_usable_contract_survives_a_tool_error_and_invalid_evidence(self):
        same_event = {
            **MARKET,
            "market_slug": "chip-ships-next-year",
            "url": "https://predictionscan.org/market/chip-ships-next-year",
        }
        invalid = [
            {**MARKET, "probability": None},
            {**MARKET, "probability": True},
            {**MARKET, "volume_24h_usd": float("inf")},
            {**MARKET, "change_24h_pts": None},
            {**MARKET, "url": "https://other.test/market/chip-ships-this-year"},
        ]

        async def fetch(name, params):
            self.assertEqual(name, "get_market_movers")
            category = params["category"]
            if category == "science":
                raise TimeoutError
            if category == "crypto":
                return tool_result(category, [MARKET])
            return tool_result(category, [*invalid, MARKET, same_event])

        with patch("src.prediction_scan.Client") as connection, self.assertLogs(level="INFO") as logs:
            client = connection.return_value.__aenter__.return_value
            client.call_tool = AsyncMock(side_effect=fetch)
            markets = await collect_prediction_markets()

        self.assertEqual(client.call_tool.await_count, 3)
        self.assertEqual(markets, [{
            "question": "Will the new chip ship this year?",
            "outcome": "This year",
            "probability": 0.42,
            "change_24h_points": -5.5,
            "volume_24h_usd": 12000,
            "category": "Technology (General)",
            "url": "https://predictionscan.org/market/chip-ships-this-year",
        }])
        self.assertIn("category=science error=TimeoutError", "\n".join(logs.output))

    async def test_connection_error_yields_no_markets(self):
        with patch("src.prediction_scan.Client") as connection, self.assertLogs(level="WARNING"):
            connection.return_value.__aenter__.side_effect = RuntimeError("upstream failed")
            self.assertEqual(await collect_prediction_markets(), [])
