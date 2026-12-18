import json
import unittest
from unittest.mock import patch

from src.data_processor import DataProcessor, llm_client


def article(title, publisher, url):
    return {
        "title": title,
        "source": f"RSS - {publisher}",
        "description": f"RSS coverage of {title}.",
        "url": url,
    }


class RssReportTopicsTests(unittest.TestCase):
    def setUp(self):
        self.articles = [
            article("Court reviews the cloud contract", "Daily Tech", "https://daily.example/cloud"),
            article("Hospitals modernize security", "Daily Tech", "https://daily.example/hospitals"),
            article("Cities respond to ransomware", "City Journal", "https://city.example/security"),
            article("Hospitals modernize security", "Syndication", "https://syndication.example/hospitals"),
        ]
        self.headline = {"topic": "Cloud contract review", "summary": "A court reviews the contract.",
                         "momentum": "Growing", "source_ids": ["article-1"]}

    def process(self, proposals):
        with (
            patch.object(llm_client, "api_key", "offline-test"),
            patch.object(llm_client, "chat_json", return_value=proposals) as chat,
        ):
            result = DataProcessor().process_rss_feeds_for_wordcloud(self.articles)
        chat.assert_called_once()
        self.assertEqual(result["keywords"], [])
        return result, json.loads(chat.call_args.kwargs["user_message"])

    def test_short_theme_can_draw_on_articles_outside_curated_headlines(self):
        result, prompt_articles = self.process({
            "hot_topics": [self.headline],
            "report_topic_themes": [
                {"topic": " Are public services ready for   ransomware? ",
                 "source_ids": ["article-2", "article-3"]},
            ],
        })

        self.assertEqual(len(prompt_articles), 4)
        self.assertEqual(prompt_articles[2]["source"], "City Journal")
        self.assertEqual(result["hot_topics"][0]["topic"], self.headline["topic"])
        [theme] = result["report_topic_themes"]
        self.assertEqual(theme["topic"], "Are public services ready for ransomware?")
        self.assertEqual([source["url"] for source in theme["sources"]], [
            "https://daily.example/hospitals", "https://city.example/security",
        ])

    def test_rejects_missing_evidence_copy_of_one_story_and_long_topics(self):
        result, _ = self.process({
            "hot_topics": [self.headline],
            "report_topic_themes": [
                {"topic": "Hospital cybersecurity", "source_ids": ["article-2", "not-in-the-feed"]},
                {"topic": "Hospital cyber defenses", "source_ids": ["article-2", "article-2"]},
                {"topic": "Hospital technology security", "source_ids": ["article-2", "article-4"]},
                {"topic": "How new hospital and city cyber defenses could change public sector security",
                 "source_ids": ["article-2", "article-3"]},
            ],
        })

        self.assertEqual(result["report_topic_themes"], [])
        self.assertEqual(len(result["hot_topics"]), 1)
