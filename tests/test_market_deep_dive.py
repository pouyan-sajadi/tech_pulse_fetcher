import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch

from httpx import Request
from openai import APITimeoutError

from src.llm_client import InvalidLLMResponse, LLMClient
from src.market_deep_dive import BriefValidationError, generate_market_deep_dive, normalize_brief
from src.market_diagnostics import MarketDiagnostics
from src.market_research import collect_evidence


ASSIGNMENT = {
    "story_id": 1,
    "search_query": "cloud platform terms",
    "broader_query": "cloud platform",
    "research_question": "How could the new terms change competition?",
}
STORIES = [{
    "topic": "A cloud platform changes its terms",
    "summary": "The new terms change what customers pay.",
    "sources": [{"url": "https://example.com/story", "title": "Coverage", "source": "Example"}],
}]
RESEARCH = [{"source": "grounding", "url": "https://www.ftc.gov/case", "title": "Case filing",
             "summary": "New contract terms become effective at renewal."}]
STATUS = {"hackernews": "no-results", "reddit": "unreachable", "grounding": "ok"}
EVIDENCE = collect_evidence(STORIES, [1], RESEARCH, [])
TWO_OUTLETS = [{**STORIES[0], "sources": [
    {"url": "https://techcrunch.com/cloud/", "title": "Cloud platform changes terms", "source": "TechCrunch"},
    {"url": "https://www.theverge.com/new-terms", "title": "New contract terms", "source": "The Verge"},
]}]


def valid_draft():
    def point(label, source):
        return {"label": label, "text": "A short observation.", "source_ids": [source]}

    return {
        "headline": "New terms change cloud costs",
        "summary": "The platform changed its terms and customers may pay more. [s1]",
        "summary_source_ids": ["s1"],
        "signals": [point("New terms", "s1"), point("Customer reaction", "s2")],
        "impact": [point("Cloud customers", "s1")],
        "outlook": [
            {**point("Contract renewals", "s1"), "horizon": "near"},
            {**point("Business costs", "s1"), "horizon": "long"},
            {**point("Customer alternatives", "s2"), "horizon": "counter"},
        ],
    }


class DraftValidationTests(unittest.TestCase):
    def test_reports_multiple_exact_failures(self):
        draft = valid_draft()
        draft["summary"] = "x" * 301
        draft["summary_source_ids"] = ["s2"]
        draft["signals"][1]["source_ids"] = ["unknown"]
        draft["outlook"][2]["horizon"] = "other"
        with self.assertRaises(BriefValidationError) as error:
            normalize_brief(draft, EVIDENCE)
        for reason in (
            "summary exceeds 300 characters (301)",
            "summary_source_ids must cite original coverage",
            "signals[1].source_ids must include a supplied source ID",
            "outlook missing usable horizons counter",
            "outlook[2].horizon must be near, long, or counter",
        ):
            self.assertIn(reason, str(error.exception))

    def test_rejects_brief_citing_only_one_publisher(self):
        draft = valid_draft()
        draft["signals"][1]["source_ids"] = ["s1"]
        draft["outlook"][2]["source_ids"] = ["s1"]
        with self.assertRaisesRegex(BriefValidationError, "two independent publishers"):
            normalize_brief(draft, EVIDENCE)

    def test_unknown_id_is_rejected_even_alongside_a_valid_citation(self):
        draft = valid_draft()
        draft["summary_source_ids"].append("s99")
        with self.assertRaisesRegex(BriefValidationError, "summary_source_ids contains an unknown source ID"):
            normalize_brief(draft, EVIDENCE)

    def test_summary_cannot_be_supported_only_by_related_news(self):
        evidence = collect_evidence(STORIES + TWO_OUTLETS, [1, 2], [], [])
        draft = valid_draft()
        draft["summary_source_ids"] = ["s2"]
        with self.assertRaisesRegex(BriefValidationError, "summary_source_ids must cite original coverage"):
            normalize_brief(draft, evidence)


class DraftRepairTests(unittest.TestCase):
    def setUp(self):
        self.chat = self.enterContext(patch("src.market_deep_dive.llm_client.chat_json"))
        self.research = self.enterContext(patch("src.market_deep_dive.research_story", return_value=(RESEARCH, STATUS)))

    def generate(self):
        return generate_market_deep_dive(STORIES, [], Path(__file__), [])

    def test_valid_first_draft_needs_no_repair(self):
        self.chat.side_effect = [ASSIGNMENT, valid_draft()]
        brief = self.generate()
        self.assertEqual(self.chat.call_count, 2)
        self.assertEqual(self.chat.call_args.kwargs["timeout"], 60)
        self.assertNotIn("[s1]", brief["summary"])
        self.assertEqual([source["id"] for source in brief["sources"]], ["s1", "s2"])
        self.assertEqual([point["horizon"] for point in brief["outlook"]], ["near", "long", "counter"])

    def test_repairs_failed_checks_with_same_evidence(self):
        draft = valid_draft()
        draft["summary_source_ids"] = []
        draft["outlook"].pop()
        self.chat.side_effect = [ASSIGNMENT, draft, valid_draft()]
        with self.assertLogs(level="INFO") as logs:
            self.assertIsNotNone(self.generate())
        self.research.assert_called_once()
        self.assertEqual([call.kwargs["timeout"] for call in self.chat.call_args_list], [35, 60, 120])
        first = json.loads(self.chat.call_args_list[1].args[1])
        repair = json.loads(self.chat.call_args_list[2].args[1])
        self.assertEqual(repair["evidence"], first["evidence"])
        self.assertEqual(repair["previous_draft"], draft)
        for reason in ("summary_source_ids must include", "outlook missing usable horizons counter"):
            self.assertIn(reason, repair["validation_failures"])
            self.assertIn(reason, "\n".join(logs.output))
        self.assertIn('"stage": "draft", "outcome": "ok"', logs.output[-1])
        self.assertIn('"attempt": 2', logs.output[-1])

    def test_timeout_retries_same_draft_request_with_longer_limit(self):
        timeout = APITimeoutError(Request("POST", "https://example.org"))
        self.chat.side_effect = [ASSIGNMENT, timeout, valid_draft()]
        diagnostics = MarketDiagnostics()
        with self.assertLogs(level="WARNING"):
            brief = generate_market_deep_dive(STORIES, [], Path(__file__), [], diagnostics=diagnostics)

        self.assertIsNotNone(brief)
        self.research.assert_called_once()
        self.assertEqual([call.kwargs["timeout"] for call in self.chat.call_args_list], [35, 60, 120])
        first, retry = self.chat.call_args_list[1:]
        self.assertEqual(first.args, retry.args)
        failed, succeeded = diagnostics.events[-2:]
        self.assertEqual(failed["reason"], "draft_timeout")
        self.assertEqual(failed["error_type"], "APITimeoutError")
        self.assertEqual(failed["attempt"], 1)
        self.assertEqual(succeeded["outcome"], "ok")
        self.assertEqual(succeeded["attempt"], 2)

    def test_retry_timeout_omits_deep_dive(self):
        timeout = APITimeoutError(Request("POST", "https://example.org"))
        for first in (timeout, {"signals": []}):
            with self.subTest(first=first):
                self.chat.reset_mock()
                self.chat.side_effect = [ASSIGNMENT, first, timeout]
                diagnostics = MarketDiagnostics()
                with self.assertLogs(level="WARNING"):
                    brief = generate_market_deep_dive(STORIES, [], Path(__file__), [], diagnostics=diagnostics)

                self.assertIsNone(brief)
                self.assertEqual([call.kwargs["timeout"] for call in self.chat.call_args_list], [35, 60, 120])
                self.assertEqual(diagnostics.events[-1]["reason"], "draft_timeout")
                self.assertEqual(diagnostics.events[-1]["attempt"], 2)

    def test_invalid_json_gets_one_repair(self):
        client = LLMClient()
        with patch.object(client, "_get_client") as get_client:
            model = get_client.return_value.with_options.return_value
            response = model.chat.completions.create.return_value
            response.choices = [Mock()]
            response.choices[0].message.content = "{"
            with self.assertRaisesRegex(InvalidLLMResponse, "not valid JSON") as error:
                client.chat_json("", "", timeout=40)
        self.chat.side_effect = [ASSIGNMENT, error.exception, valid_draft()]
        with self.assertLogs(level="WARNING") as logs:
            self.assertIsNotNone(self.generate())
        repair = json.loads(self.chat.call_args.args[1])
        self.assertIn("not valid JSON", repair["validation_failures"])
        self.assertNotIn("previous_draft", repair)
        self.assertIn("not valid JSON", "\n".join(logs.output))
        self.assertEqual(self.chat.call_count, 3)

    def test_second_failure_keeps_regular_brief(self):
        draft = valid_draft()
        draft["summary"] = "x" * 301
        self.chat.side_effect = [ASSIGNMENT, {"signals": []}, draft]
        with self.assertLogs(level="WARNING") as logs:
            self.assertIsNone(self.generate())
        self.assertEqual(self.chat.call_count, 3)
        self.assertIn('"attempt": 1', logs.output[0])
        self.assertIn("signals requires at least two", logs.output[0])
        self.assertIn('"attempt": 2', logs.output[1])
        self.assertIn("summary exceeds 300 characters (301)", logs.output[1])

    def test_missing_research_skips_drafting(self):
        self.chat.side_effect = [ASSIGNMENT]
        self.research.return_value = ([], STATUS)
        with self.assertLogs(level="INFO") as logs:
            self.assertIsNone(self.generate())
        self.chat.assert_called_once()
        self.assertIn('"reason": "insufficient_evidence"', logs.output[-1])
        self.assertIn('"independent_publishers": 1', logs.output[-1])
        self.assertEqual([c.args[1] for c in self.research.call_args_list], ["cloud platform terms", "cloud platform"])

    def test_no_qualifying_story_and_invalid_assignment_are_distinct(self):
        for assignment, outcome, reason in (
            ({"story_id": None}, "skipped", "no_qualifying_story"),
            ({"story_id": 99}, "rejected", "invalid_assignment"),
        ):
            with self.subTest(reason=reason):
                self.chat.side_effect = [assignment]
                diagnostics = MarketDiagnostics()
                self.assertIsNone(generate_market_deep_dive(STORIES, [], Path(__file__), [], diagnostics=diagnostics))
                self.assertEqual(diagnostics.events[-1]["outcome"], outcome)
                self.assertEqual(diagnostics.events[-1]["reason"], reason)
        self.research.assert_not_called()

    def test_research_failure_logs_exit_code_without_command_or_output(self):
        self.chat.side_effect = [ASSIGNMENT]
        self.research.side_effect = subprocess.CalledProcessError(2, ["private-query"], stderr="private-stderr")
        with self.assertLogs(level="WARNING") as logs:
            self.assertIsNone(self.generate())
        self.assertIn('"stage": "research", "outcome": "failed"', logs.output[-1])
        self.assertIn('"exit_code": 2', logs.output[-1])
        self.assertNotIn("private-", logs.output[-1])

    def test_two_originals_are_enough_even_on_a_provider_outage(self):
        for script, failure in (
            (Path(__file__), None),
            (Path(__file__), subprocess.TimeoutExpired(["test"], 90)),
            (None, None),
        ):
            with self.subTest(script=script, failure=failure):
                self.chat.side_effect = [{"candidates": [ASSIGNMENT]}, valid_draft()]
                self.research.reset_mock()
                self.research.return_value = ([], STATUS)
                self.research.side_effect = failure
                diagnostics = MarketDiagnostics()
                brief = generate_market_deep_dive(TWO_OUTLETS, [], script, [], diagnostics=diagnostics)
                self.assertEqual([row["kind"] for row in brief["sources"]], ["original", "original"])
                self.assertEqual(diagnostics.events[-1]["citations"], "originals_only")
                self.assertEqual(self.research.call_count, int(bool(script)))
                for row in brief["sources"]:
                    self.assertEqual(set(row), {"id", "publisher", "url", "title", "kind", "published_at"})

    def test_broader_search_merges_and_deduplicates_prior_evidence(self):
        post = {"source": "reddit", "url": "https://reddit.com/r/cloud/post",
                "summary": "One buyer is concerned.", "title": "Contract discussion"}
        self.research.side_effect = [([post], STATUS), ([post, *RESEARCH], STATUS)]
        draft = valid_draft()
        draft["signals"][1]["source_ids"] = ["s3"]
        self.chat.side_effect = [ASSIGNMENT, draft]
        brief = self.generate()
        evidence = json.loads(self.chat.call_args.args[1])["evidence"]
        self.assertEqual([row["role"] for row in evidence], ["coverage", "community", "coverage"])
        self.assertEqual(len(brief["sources"]), 3)
        self.assertEqual(self.research.call_count, 2)

    def test_editorial_skip_only_redrafts_with_new_evidence(self):
        for added in ([], [{"source": "grounding", "title": "Market update", "url": "https://reuters.com/news",
                            "summary": "The company changed its fees."}]):
            with self.subTest(added=bool(added)):
                self.research.side_effect = [(RESEARCH, STATUS), (added, STATUS)]
                self.chat.reset_mock()
                self.chat.side_effect = [ASSIGNMENT, {"skip": True}, valid_draft()]
                brief = self.generate()
                self.assertEqual(bool(brief), bool(added))
                self.assertEqual(self.chat.call_count, 3 if added else 2)
                self.assertNotIn("previous_draft", json.loads(self.chat.call_args.args[1]))

    def test_ranked_fallback_skips_invalid_choices_and_stops_at_first_valid_brief(self):
        choices = [{"story_id": True}, ASSIGNMENT, ASSIGNMENT,
                   {**ASSIGNMENT, "story_id": 2, "search_query": "mobile platforms"},
                   {**ASSIGNMENT, "story_id": 3, "search_query": "online games"}]
        self.chat.side_effect = [{"candidates": choices}, valid_draft()]
        self.research.side_effect = [([], STATUS), ([], STATUS), (RESEARCH, STATUS)]
        diagnostics = MarketDiagnostics()
        brief = generate_market_deep_dive(STORIES * 3, [], Path(__file__), [], diagnostics=diagnostics)
        self.assertIsNotNone(brief)
        self.assertEqual(diagnostics.events[0]["ranked_ids"], [1, 2, 3])
        self.assertEqual(diagnostics.events[-1]["rank"], 2)
        self.assertEqual(self.research.call_count, 3)
        self.assertEqual(json.loads(self.chat.call_args.args[1])["story"]["id"], 2)

    def test_second_draft_rejection_tries_next_story_with_clean_input(self):
        choices = [ASSIGNMENT, {**ASSIGNMENT, "story_id": 2, "search_query": "mobile platforms"}]
        self.chat.side_effect = [{"candidates": choices}, {}, {}, valid_draft()]
        brief = generate_market_deep_dive(STORIES * 2, [], Path(__file__), [])
        self.assertIsNotNone(brief)
        payload = json.loads(self.chat.call_args.args[1])
        self.assertEqual(payload["story"]["id"], 2)
        self.assertNotIn("previous_draft", payload)
        self.assertEqual(self.chat.call_args.kwargs["timeout"], 60)

    def test_budget_stops_fallbacks_and_limits_subprocess(self):
        self.chat.side_effect = [ASSIGNMENT]
        diagnostics = MarketDiagnostics()
        with patch("src.market_deep_dive.monotonic", side_effect=[0, 280, 280, 361]):
            self.assertIsNone(generate_market_deep_dive(STORIES, [], Path(__file__), [], diagnostics=diagnostics))
        self.assertEqual(self.research.call_args.kwargs["timeout"], 20)
        self.assertEqual(diagnostics.events[-1]["reason"], "budget_exhausted")
        self.chat.assert_called_once()

    def test_low_budget_reserves_time_for_originals(self):
        self.chat.side_effect = [ASSIGNMENT, valid_draft()]
        with patch("src.market_deep_dive.monotonic", side_effect=[0, 320, 320, 321]):
            self.assertIsNotNone(generate_market_deep_dive(TWO_OUTLETS, [], Path(__file__), []))
        self.research.assert_not_called()
        self.assertEqual(self.chat.call_args.kwargs["timeout"], 39)

    def test_sparse_candidates_stop_after_three_without_forcing_a_draft(self):
        choices = [{**ASSIGNMENT, "story_id": i, "search_query": f"cloud provider {i}"} for i in range(1, 5)]
        self.chat.side_effect = [{"candidates": choices}]
        self.research.return_value = ([], STATUS)
        diagnostics = MarketDiagnostics()
        self.assertIsNone(generate_market_deep_dive(STORIES * 4, [], Path(__file__), [], diagnostics=diagnostics))
        self.assertEqual(self.research.call_count, 6)
        self.chat.assert_called_once()
        self.assertEqual(diagnostics.events[-1]["rank"], 3)
        self.assertEqual(diagnostics.last_reason(), "insufficient_evidence")
