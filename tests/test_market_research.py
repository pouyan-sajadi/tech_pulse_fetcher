import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from src.market_research import (
    InvalidResearchResponse, article_url, collect_evidence, independent_publishers, research_story,
)


def result(url, title="Regulator filing", source="grounding"):
    return {"source": source, "url": url, "title": title, "summary": f"Public details of {title}."}


class Last30DaysTests(unittest.TestCase):
    @patch("src.market_research.subprocess.run")
    def test_keyless_plan_and_safe_provider_diagnostics(self, run):
        filing = result("https://www.ftc.gov/case")
        run.return_value.stdout = json.dumps({
            "schema_version": "1.4", "results": [filing],
            "source_status": {"grounding": "ok", "hackernews": "no-results",
                              "reddit": "private failure details", "other": "private"},
        })
        with patch.dict(os.environ, {"LLM_API_KEY": "private", "SUPABASE_KEY": "private"}):
            rows, statuses = research_story(Path("last30days.py"), "public news", "market impact", timeout=45)
        self.assertEqual(rows, [filing])
        self.assertEqual(statuses, {"grounding": "ok", "hackernews": "no-results", "reddit": "unknown"})
        args, options = run.call_args.args[0], run.call_args.kwargs
        self.assertEqual(args[args.index("--search") + 1], "hackernews,reddit,grounding")
        self.assertEqual(args[args.index("--web-backend") + 1], "keyless")
        self.assertEqual(args[args.index("--days") + 1], "30")
        self.assertEqual(args[-2:], ["--", "public news"])
        for flag in ("--no-browser-cookies", "--no-research-persistence", "--research-only"):
            self.assertIn(flag, args)
        plan = json.loads(options["input"])
        self.assertEqual(plan["subqueries"][0]["sources"], ["hackernews", "reddit", "grounding"])
        self.assertEqual(options["timeout"], 45)
        self.assertNotIn("SUPABASE_KEY", options["env"])
        self.assertNotIn("LLM_API_KEY", options["env"])
        self.assertEqual(options["env"]["HOME"], options["cwd"])

    @patch("src.market_research.subprocess.run")
    def test_incompatible_exports_fail_closed(self, run):
        for report in ([], {"schema_version": "2.0", "results": []}, {"schema_version": "1.3", "results": {}}):
            with self.subTest(report=report), self.assertRaises(InvalidResearchResponse):
                run.return_value.stdout = json.dumps(report)
                research_story(Path("last30days.py"), "news", "impact", timeout=45)


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.articles = [{"source": "TechCrunch", "title": "A new lawsuit", "url": "https://techcrunch.com/story/"}]
        self.stories = [{"sources": self.articles}]

    def test_lawsuit_has_two_outlets_even_with_similar_headlines(self):
        self.articles[0]["title"] = "FTC sues Roblox for allegedly deceiving parents about child safety"
        self.articles.append({"source": "The Verge", "title": "FTC sues Roblox for allegedly misleading parents about child safety",
                              "url": "https://www.theverge.com/policy/story"})
        evidence = collect_evidence(self.stories, [1], [], [{**self.articles[0], "description": "Details of the case"}])
        self.assertEqual(independent_publishers(evidence), {"techcrunch.com", "theverge.com"})
        self.assertEqual(evidence[0]["context"], "Details of the case")

    def test_excludes_tracking_links_mirrors_and_invalid_results(self):
        rows = [
            None, "string", result("https://unknown.example/"),
            result("http://www.techcrunch.com/story?utm_source=hn#comments", "Repost", "hackernews"),
            result("https://www.reuters.com/news", "A NEW LAWSUIT!"),
            result("https://www.reuters.com/empty") | {"summary": None},
            result("https://ftc.gov/other", source="unsupported"),
            result("https://www.ftc.gov/news"),
        ]
        evidence = collect_evidence(self.stories, [1], rows, [])
        self.assertEqual([row["publisher"] for row in evidence], ["TechCrunch", "ftc.gov"])
        self.assertEqual(evidence[1]["kind"], "research")

    def test_one_publisher_plus_opinions_and_unknown_sites_cannot_corroborate(self):
        rows = [
            result("https://news.techcrunch.com/story2", "More reporting"),
            result("https://www.reddit.com/r/news/thread", "Replies", "reddit"),
            result("https://news.ycombinator.com/item?id=10", "Discussion", "hackernews"),
            result("https://ftc.gov.example.com/news", "Unofficial repost"),
        ]
        evidence = collect_evidence(self.stories, [1], rows, [])
        self.assertEqual(independent_publishers(evidence), {"techcrunch.com"})
        self.assertEqual([row["role"] for row in evidence[2:]], ["community", "community", "context"])

    def test_same_outlet_subdomains_share_a_publisher(self):
        rows = [result("https://news.bbc.co.uk/story"), result("https://www.bbc.co.uk/article", "Markets"),
                result("https://bbc.com/story", "Business news")]
        evidence = collect_evidence([], [], rows, [])
        self.assertEqual(len(independent_publishers(evidence)), 1)

    def test_republished_excerpt_is_not_independent_evidence(self):
        text = "This is a syndication of the same report with a different headline on each publisher's website."
        rows = [result("https://apnews.com/story", "Other headline") | {"summary": text}]
        evidence = collect_evidence(self.stories, [1], rows, [{**self.articles[0], "description": text}])
        self.assertEqual(len(evidence), 1)

    def test_broader_filing_survives_full_page_of_community_results(self):
        rows = [result(f"https://news.ycombinator.com/item?id={i}", f"Post {i}", "hackernews")
                for i in range(12)]
        rows.append(result("https://www.sec.gov/filing"))
        evidence = collect_evidence(self.stories, [1], rows, [])
        self.assertEqual(len(evidence), 13)
        self.assertEqual(independent_publishers(evidence), {"techcrunch.com", "sec.gov"})
        self.assertEqual(evidence[-1]["id"], "s13")

    def test_unsafe_or_malformed_urls_do_not_become_citations(self):
        for url in ("javascript:alert(1)", "https://user:pass@example.com", "http://localhost/",
                    "https://127.0.0.1", "https://example.com:badport", "https://[", "https://example.com/a b"):
            with self.subTest(url=url):
                self.assertEqual(article_url(url), "")
