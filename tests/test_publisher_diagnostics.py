import json
import os
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import mock_open, patch

import main as publisher


class PublisherDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.summary = Path(self.enterContext(TemporaryDirectory())) / "summary.md"
        self.enterContext(patch.dict(os.environ, {
            "GITHUB_RUN_ID": "321",
            "GITHUB_ACTIONS": "true",
            "GITHUB_STEP_SUMMARY": str(self.summary),
            "LAST30DAYS_CHECKOUT_OUTCOME": "failure",
        }, clear=True))
        self.enterContext(patch.object(publisher, "SUPABASE_URL", None))
        self.enterContext(patch.object(publisher, "SUPABASE_KEY", None))
        self.output = self.enterContext(patch("builtins.print"))
        self.chat = self.enterContext(patch("src.market_deep_dive.llm_client.chat_json",
                                            return_value={"candidates": []}))
        fetcher = self.enterContext(patch.object(publisher, "TechPulseFetcher"))
        fetcher.return_value.fetch_all.return_value = {"rss_articles": [{}]}
        processor = self.enterContext(patch.object(publisher, "DataProcessor"))
        processor.return_value.process_rss_feeds_for_wordcloud.return_value = {"hot_topics": [{"topic": "Example", "summary": "News"}]}
        self.enterContext(patch.object(publisher.os, "makedirs"))
        self.enterContext(patch.object(publisher, "open", mock_open(), create=True))

    def test_unavailable_research_publishes_regular_snapshot_and_explains_omission(self):
        with patch.object(publisher, "save_data_to_supabase", return_value="2026-11-25T14:31:00Z") as save, self.assertLogs(level="INFO") as logs:
            publisher.main()

        save.assert_called_once_with({"news_word_cloud": {"hot_topics": [{"topic": "Example", "summary": "News"}]}})
        self.chat.assert_called_once()
        self.assertIn('| setup | fallback | research_script_missing |', self.summary.read_text())
        self.assertIn('| deep_dive | omitted | no_qualifying_story |', self.summary.read_text())
        self.assertIn("::warning title=Market Deep Dive missing::", self.output.call_args.args[0])
        self.assertIn("Warning — Pulse published without", self.summary.read_text())
        self.assertIn('| publish | published |', self.summary.read_text())
        combined = "\n".join(logs.output)
        self.assertIn('"run_id": "321"', combined)
        self.assertIn('"research_checkout": "failure"', combined)
        self.assertIn('"has_market_deep_dive": false', combined)
        self.assertIn('"snapshot_created_at": "2026-11-25T14:31:00Z"', combined)

    def test_market_map_survives_publication_alongside_news_and_predictions(self):
        market = {"macro": {"cpi": {"value": 3.7, "date": "2026-11-01"}}}
        markets = [{"question": "Example market"}]
        publisher.TechPulseFetcher.return_value.fetch_all.return_value.update(
            market_map=market, predictions=markets,
        )
        with patch.object(publisher, "save_data_to_supabase", return_value="2026-12-18T14:31:00Z") as save:
            publisher.main()
        save.assert_called_once_with({
            "news_word_cloud": {"hot_topics": [{"topic": "Example", "summary": "News"}]},
            "market_map": market,
            "prediction_markets": markets,
        })

    def test_ranked_launch_metadata_reaches_snapshot_without_chart_output(self):
        launches = [{
            "title": "Example", "url": "https://www.producthunt.com/posts/example",
            "daily_rank": 1, "points": 42, "topics": ["AI Agents"], "leaderboard_date": "2026-11-25",
        }]
        publisher.TechPulseFetcher.return_value.fetch_all.return_value = {"product_hunt": launches}
        chart = publisher.DataProcessor.return_value.process_product_hunt_for_sankey
        chart.return_value = {}

        with patch.object(publisher, "save_data_to_supabase", return_value="2026-11-25T14:31:00Z") as save:
            publisher.main()

        chart.assert_called_once_with(launches)
        save.assert_called_once_with({
            "product_hunt_tag_connections": {},
            "product_hunt_leaderboard": {"date": "2026-11-25", "launches": [{
                "title": "Example", "url": "https://www.producthunt.com/posts/example",
                "rank": 1, "points": 42, "tags": ["AI Agents"],
            }]},
        })

    def test_missing_publish_configuration_fails_workflow_and_writes_summary(self):
        with (
            patch.object(publisher, "SUPABASE_URL", None),
            patch.object(publisher, "SUPABASE_KEY", None),
            patch.object(publisher, "create_client") as create_client,
            self.assertLogs(level="WARNING"),
            self.assertRaises(SystemExit) as exit_error,
        ):
            publisher.main()

        self.assertEqual(exit_error.exception.code, 1)
        create_client.assert_not_called()
        self.assertIn('| publish | failed | MissingPublishConfiguration |', self.summary.read_text())

    def test_prediction_scan_contracts_reach_snapshot_without_llm_processing(self):
        markets = [{
            "question": "Will the new chip ship this year?", "outcome": "This year", "probability": 0.42,
            "change_24h_points": -5.5, "volume_24h_usd": 12000, "category": "Technology (General)",
            "url": "https://predictionscan.org/market/chip-ships-this-year",
        }]
        publisher.TechPulseFetcher.return_value.fetch_all.return_value = {"predictions": markets}

        with patch.object(publisher, "save_data_to_supabase", return_value="2026-12-01T15:00:00Z") as save:
            publisher.main()

        self.assertEqual(publisher.DataProcessor.return_value.mock_calls, [])
        save.assert_called_once_with({"prediction_markets": markets})

    def test_missing_inserted_snapshot_fails_workflow(self):
        with (
            patch.object(publisher, "SUPABASE_URL", "https://example.invalid"),
            patch.object(publisher, "SUPABASE_KEY", "offline-test"),
            patch.object(publisher, "create_client") as create_client,
            self.assertLogs(level="WARNING"),
            self.assertRaises(SystemExit),
        ):
            insert = create_client.return_value.table.return_value.insert
            insert.return_value.execute.return_value.data = []
            publisher.main()

        insert.return_value.execute.assert_called_once_with()
        self.assertIn('| publish | failed | UnconfirmedSnapshotInsert |', self.summary.read_text())

    def test_overnight_scheduled_run_generates_deep_dive_and_publishes(self):
        overnight = datetime.fromisoformat("2026-12-11T02:15:00-05:00")
        deep_dive = {"headline": "Example market story"}
        with (
            patch.object(publisher, "datetime") as clock,
            patch.object(publisher, "recent_market_history", return_value=([], [True] * 28 + [False])),
            patch.object(publisher, "generate_market_deep_dive", return_value=deep_dive) as generate,
            patch.object(publisher, "save_data_to_supabase", return_value=overnight.isoformat()) as save,
            patch.dict(os.environ, {
                "GITHUB_EVENT_NAME": "schedule",
                "LAST30DAYS_SCRIPT": "/test/last30days.py",
                "LAST30DAYS_CHECKOUT_OUTCOME": "success",
            }),
        ):
            clock.now.return_value = overnight
            publisher.main()

        generate.assert_called_once()
        save.assert_called_once_with({
            "news_word_cloud": {"hot_topics": [{"topic": "Example", "summary": "News"}]},
            "market_deep_dive": deep_dive,
        })
        self.assertIn("| publish | published |", self.summary.read_text())
        self.output.assert_not_called()
        self.assertIn("29/30 days with a deep dive (96.7%, target 95%)", self.summary.read_text())

    def test_history_counts_latest_snapshot_per_toronto_day_and_limits_editor_to_one_week(self):
        now = datetime.fromisoformat("2026-12-22T10:00:00-05:00")
        lead = {"market_deep_dive": {"headline": "Trade rules"}}
        rows = [
            {"created_at": "2026-12-22T02:00:00Z", "pulse_data": {"news_word_cloud": {"hot_topics": [{"topic": "New"}]}}},
            {"created_at": "2026-12-21T15:00:00Z", "pulse_data": lead},
            {"created_at": "2026-12-20T14:30:00Z", "pulse_data": json.dumps(lead)},
            {"created_at": "2026-12-03T14:30:00Z", "pulse_data": lead},
        ]
        with (
            patch.object(publisher, "datetime", wraps=datetime) as clock,
            patch.object(publisher, "SUPABASE_URL", "offline"),
            patch.object(publisher, "SUPABASE_KEY", "offline"),
            patch.object(publisher, "create_client") as create,
        ):
            clock.now.return_value = now
            query = create.return_value.table.return_value.select.return_value
            result = query.gte.return_value.lt.return_value.order.return_value.limit.return_value.execute.return_value
            result.data = rows
            briefs, days = publisher.recent_market_history()
            self.assertEqual(days, [False, True, True])
            self.assertEqual(briefs, [{"date": "2026-12-21", "headlines": ["New"]},
                                      {"date": "2026-12-20", "headlines": ["Trade rules"]}])
            query.gte.assert_called_once_with("created_at", "2026-11-23T00:00:00-05:00")
            result.data = rows * 25
            self.assertIsNone(publisher.recent_market_history()[1])

    def test_summary_exposes_provider_state_and_fallback_without_private_content(self):
        diagnostics = publisher.MarketDiagnostics()
        diagnostics.record("research", "ok", rank=2, mode="broader",
                           source_status={"grounding": "ok", "reddit": "rate-limited"},
                           results_by_source={"grounding": 2, "reddit": 0})
        diagnostics.record("draft", "rejected", rank=2, mode="broader", attempt=1,
                           validation_errors=["brief must cite coverage from two independent publishers"])
        diagnostics.record("draft", "ok", rank=2, mode="broader", attempt=2, citations="originals_only")
        diagnostics.record_publication(True, [True] * 24 + [False] * 3, 30)
        diagnostics.write_summary()
        summary = self.summary.read_text()
        self.assertIn("web ok (2), reddit rate-limited (0)", summary)
        self.assertIn("two independent publishers", summary)
        self.assertIn("draft #2 broader 2 | ok | originals_only", summary)
        self.assertIn("25/30 days", summary)
        self.assertIn("28 days with a Pulse", summary)
        self.assertIn("below_target", summary)

    def test_history_failure_does_not_suppress_generation_or_invent_coverage(self):
        with (
            patch.object(publisher, "recent_market_history", side_effect=RuntimeError("private")),
            patch.object(publisher, "generate_market_deep_dive", return_value={"headline": "News"}) as generate,
            patch.object(publisher, "save_data_to_supabase", return_value=None) as save,
        ):
            publisher.main()
        generate.assert_called_once()
        save.assert_called_once()
        self.assertIn("history_incomplete", self.summary.read_text())
        self.assertNotIn("private", self.summary.read_text())
        self.assertNotIn("/30 days", self.summary.read_text())
