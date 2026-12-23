from datetime import date
import unittest
from unittest.mock import Mock, patch

from src import market_map as market


class MarketMapTests(unittest.TestCase):
    def test_trend_contains_the_latest_twelve_observations_in_order(self):
        values = {date(2026, 1, i): i / 10 for i in range(16, 0, -1)}
        result = market._reading(values, date(2026, 1, 15))
        self.assertEqual(result["history"], [
            {"date": f"2026-01-{i:02d}", "value": i / 10} for i in range(5, 17)
        ])
        self.assertEqual(result["previous"], 1.5)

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

    @patch.object(market, "_bls", side_effect=TimeoutError)
    @patch.object(market, "_treasury", return_value={"date": "2026-12-17", "value": 4.99})
    def test_one_failed_source_preserves_other_readings(self, treasury, bls):
        with self.assertLogs(level="WARNING"):
            result = market.collect_market_map()
        self.assertEqual(result, {"macro": {"treasury": treasury.return_value}})

    @patch.object(market, "_bls", return_value=None)
    @patch.object(market, "_treasury", return_value=None)
    def test_no_readings_omits_optional_panel_data(self, treasury, bls):
        self.assertEqual(market.collect_market_map(), {})
