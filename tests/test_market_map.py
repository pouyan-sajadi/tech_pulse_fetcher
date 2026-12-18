from datetime import date, datetime, timezone
import os
import unittest
from unittest.mock import Mock, patch

from src import market_map as market


class MarketMapTests(unittest.TestCase):
    def test_same_trading_sessions_for_every_tile_and_no_raw_prices(self):
        days = [date.fromisoformat(day) for day in ["2026-01-30", "2026-02-20", "2026-02-26", "2026-02-27"]]
        current = days[-1]
        result = market._changes({
            "XLK": dict(zip(days, [100, 120, 105, 108])),
            "XLE": {days[1]: 50, current: 55},
            "XLI": {days[0]: 20, days[2]: 40},
        }, date(2026, 3, 1))
        self.assertEqual(result["as_of"], current.isoformat())
        self.assertNotIn("month", result["comparisons"])
        self.assertEqual(result["returns"]["XLK"], {"day": 2.86, "week": -10.0})
        self.assertEqual(result["returns"]["XLE"], {"week": 10.0})
        self.assertNotIn("XLI", result["returns"])
        self.assertEqual(set(result), {"as_of", "comparisons", "returns"})

    def test_month_end_clamps_and_holidays_roll_back(self):
        self.assertEqual(market._previous_month(date(2024, 3, 31)), date(2024, 2, 29))
        days = {date(2026, 2, 27): 80, date(2026, 3, 30): 100, date(2026, 3, 31): 120}
        result = market._changes({"XLE": days}, date(2026, 3, 31))
        self.assertEqual(result["returns"]["XLE"], {"month": 50.0, "day": 20.0})
        self.assertEqual(market._changes({"XLE": days}, date(2026, 4, 10)), {})

    @patch.object(market, "_get")
    def test_etf_pairs_and_index_objects_exclude_future_and_bad_quotes(self, get):
        def ms(day):
            return int(datetime(2026, 12, day, tzinfo=timezone.utc).timestamp()) * 1000

        rows = [[ms(13), 25], [ms(14), "NaN"], [ms(15), 0], [ms(16), 150], [ms(17), 165], [ms(18), 100]]
        get.return_value.json.side_effect = [
            rows, {"quotes": [{"timestamp": stamp, "price": price} for stamp, price in rows]},
        ]
        for symbol in ["XLK", "SP500"]:
            prices = market._quotes(symbol, "test", date(2026, 12, 17))
            self.assertEqual(prices, {date(2026, 12, 16): 150, date(2026, 12, 17): 165})
            self.assertEqual(get.call_args.kwargs["headers"]["Authorization"], "Bearer test")

    @patch.object(market, "_get")
    def test_cpi_compares_same_month_across_gaps_and_ignores_annual_average(self, get):
        rows = [
            {"year": "2026", "period": "M13", "value": "999"},
            {"year": "2026", "period": "M11", "value": "207.4"},
            {"year": "2026", "period": "M10", "value": "205"},
            {"year": "2025", "period": "M10", "value": "-"},
            {"year": "2025", "period": "M11", "value": "200"},
        ]
        get.return_value.json.return_value = {
            "status": "REQUEST_SUCCEEDED", "Results": {"series": [{"seriesID": "CUUR0000SA0", "data": rows}]},
        }
        self.assertEqual(market._bls("CUUR0000SA0", date(2026, 12, 12)), {"date": "2026-11-01", "value": 3.7})
        rows.pop()
        self.assertIsNone(market._bls("CUUR0000SA0", date(2026, 12, 12)))

    @patch.object(market, "_get")
    def test_treasury_year_boundary_and_null_observation(self, get):
        def xml(url, params):
            day, rate = ("2026-12-31", "4.56") if params["field_tdr_date_value"] == 2026 else ("2027-01-04", "4.51")
            return Mock(content=f"""<feed xmlns:m="metadata" xmlns:d="data">
                <m:properties><d:NEW_DATE>{day}T00:00:00</d:NEW_DATE>
                <d:BC_10YEAR>{rate}</d:BC_10YEAR></m:properties>
                <m:properties><d:BC_10YEAR/></m:properties></feed>""".encode())

        get.side_effect = xml
        self.assertEqual(market._treasury(date(2027, 1, 5)), {
            "date": "2027-01-04", "value": 4.51, "previous_date": "2026-12-31", "previous": 4.56,
        })

    @patch.dict(os.environ, {"EULERPOOL_API_KEY": ""})
    @patch.object(market, "_quotes")
    @patch.object(market, "_bls", side_effect=TimeoutError)
    @patch.object(market, "_treasury", return_value={"date": "2026-12-17", "value": 4.99})
    def test_no_key_still_publishes_available_readings(self, treasury, bls, quotes):
        with self.assertLogs(level="WARNING"):
            result = market.collect_market_map()
        self.assertEqual(result, {"macro": {"treasury": treasury.return_value}})
        quotes.assert_not_called()

    @patch.dict(os.environ, {"EULERPOOL_API_KEY": "test"})
    @patch.object(market, "_quotes")
    @patch.object(market, "_bls", return_value=None)
    @patch.object(market, "_treasury", return_value=None)
    def test_one_missing_symbol_preserves_other_sectors(self, treasury, bls, quotes):
        def history(symbol, key, cutoff):
            if symbol == "XLE":
                raise TimeoutError
            return {cutoff - market.DAY: 100, cutoff: 101}

        quotes.side_effect = history
        with self.assertLogs(level="WARNING"):
            result = market.collect_market_map()
        self.assertEqual(quotes.call_count, 14)
        self.assertEqual(len(result["returns"]), 13)
        self.assertEqual(result["returns"]["XLK"]["day"], 1)
        self.assertNotIn("XLE", result["returns"])
        self.assertNotIn("macro", result)
