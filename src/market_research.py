"""Bounded, keyless Last30Days research and source checks for the daily brief."""

import json
import os
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import parse_qsl, urlsplit

import tldextract


# In quick mode the planner caps the first two sources, then adds web grounding.
RESEARCH_SOURCES = ("hackernews", "reddit", "grounding")
SOURCE_STATES = {
    "ok", "no-results", "partial", "rate-limited", "auth-failed", "payment-required",
    "unreachable", "timeout", "schema-drift", "skipped-unconfigured", "error",
}
# Use the bundled public suffix list. Never fetch or update it during a run.
extract_domain = tldextract.TLDExtract(cache_dir=None, suffix_list_urls=())
COMMUNITY_DOMAINS = {
    "reddit.com", "redd.it", "ycombinator.com", "x.com", "twitter.com", "facebook.com",
    "linkedin.com", "youtube.com", "tiktok.com", "medium.com", "substack.com",
}
# Domains that can independently corroborate a story outside the curated RSS feeds.
# Other web hits can add context, but cannot clear the publication threshold.
REPORTING_DOMAINS = {
    "apnews.com", "arstechnica.com", "axios.com", "bbc.co.uk", "bbc.com", "bloomberg.com",
    "cbc.ca", "cnbc.com", "cnn.com", "economist.com", "ft.com", "theglobeandmail.com",
    "theguardian.com", "marketwatch.com", "nytimes.com", "reuters.com", "techcrunch.com",
    "technologyreview.com", "theverge.com", "washingtonpost.com", "wired.com", "wsj.com",
    "bankofcanada.ca", "canada.ca", "europa.eu", "oecd.org", "imf.org", "worldbank.org",
    "nber.org", "nature.com", "science.org",
}


class InvalidResearchResponse(ValueError):
    """Last30Days did not produce the expected research report."""


def clean_text(value, maximum):
    return " ".join(value.split())[:maximum] if isinstance(value, str) else ""


def research_story(script, query, question, *, timeout):
    plan = {
        "intent": "breaking_news",
        "freshness_mode": "balanced_recent",
        "cluster_mode": "story",
        "subqueries": [{
            "label": "Market context",
            "search_query": query,
            "ranking_query": question,
            "sources": list(RESEARCH_SOURCES),
            "weight": 1.0,
        }],
    }
    with TemporaryDirectory(prefix="pulse-market-") as directory:
        # The research subprocess only uses public sources and an empty config.
        # Supabase and model credentials stay in the fetcher process.
        result = subprocess.run(
            [sys.executable, str(script), "--research-only", "--quick", "--emit=json",
             "--search", ",".join(RESEARCH_SOURCES), "--days", "30", "--max-results", "12",
             "--web-backend", "keyless", "--no-research-persistence",
             "--no-browser-cookies", "--plan", "-", "--", query],
            input=json.dumps(plan),
            cwd=directory,
            env={
                "HOME": directory,
                "PATH": os.defpath,
                "PYTHONUTF8": "1",
                "LAST30DAYS_CONFIG_DIR": directory,
                "LAST30DAYS_SKIP_KEYCHAIN": "1",
                "LAST30DAYS_SCHEDULED_RUN": "1",
                "LAST30DAYS_LIBRARY_CONTEXT": "off",
                "LAST30DAYS_STORE": "0",
            },
            capture_output=True,
            encoding="utf-8",
            timeout=timeout,
            check=True,
        )
    report = json.loads(result.stdout)
    version = report.get("schema_version") if isinstance(report, dict) else None
    if not isinstance(version, str) or version.split(".", 1)[0] != "1":
        raise InvalidResearchResponse("Unexpected Last30Days JSON schema")
    results = report.get("results")
    if not isinstance(results, list):
        raise InvalidResearchResponse("Missing Last30Days results array")
    statuses = report.get("source_status")
    statuses = statuses if isinstance(statuses, dict) else {}
    # Never forward arbitrary tool output to Actions.
    safe_statuses = {}
    for name in RESEARCH_SOURCES:
        state = statuses.get(name)
        safe_statuses[name] = state if isinstance(state, str) and state in SOURCE_STATES else "unknown"
    return results, safe_statuses


def article_url(value):
    if not isinstance(value, str) or len(value) > 2048 or re.search(r"[\s\x00-\x1f\\]", value):
        return ""
    try:
        url = urlsplit(value)
        if url.scheme not in {"https", "http"} or not url.hostname or url.username is not None:
            return ""
        host = url.hostname.encode("idna").decode("ascii").rstrip(".")
        if url.port not in (None, 80, 443) or not re.fullmatch(r"[a-zA-Z0-9.-]+", host):
            return ""
        if extract_domain(host).top_domain_under_public_suffix:
            return value
    except ValueError:
        pass
    return ""


def link_key(url):
    parts = urlsplit(url)
    params = sorted((key, val) for key, val in parse_qsl(parts.query)
                    if not key.lower().startswith(("utm_", "fbclid", "gclid")))
    return parts.hostname.removeprefix("www."), parts.path.rstrip("/"), tuple(params)


def source_role(domain, host, kind, provider):
    # A thread's URL may point to the linked article while its snippet describes comments.
    if domain in COMMUNITY_DOMAINS or provider in ("hackernews", "reddit", "Hacker News Best"):
        return "community"
    if kind == "original":
        return "coverage"
    if domain in REPORTING_DOMAINS or host.endswith((".gov", ".gov.uk", ".gc.ca", ".edu", ".ac.uk")):
        return "coverage"
    return "context"


def independent_publishers(evidence):
    domains = {extract_domain(source["url"]).top_domain_under_public_suffix
               for source in evidence if source["role"] == "coverage"}
    if "bbc.com" in domains:
        domains.discard("bbc.co.uk")
    return domains


def collect_evidence(stories, selected_ids, research_results, rss_articles):
    evidence = []
    seen_urls, seen_titles, seen_excerpts = set(), set(), set()
    original_context = {
        clean_text(article.get("url"), 2048): article.get("description")
        for article in rss_articles if isinstance(article, dict)
    }

    def add(row, kind, *, primary=False):
        if not isinstance(row, dict):
            return
        provider = clean_text(row.get("source"), 100).removeprefix("RSS - ")
        if kind == "research" and provider not in RESEARCH_SOURCES:
            return
        url = article_url(row.get("url"))
        title = clean_text(row.get("title"), 220)
        title_key = re.sub(r"[^\w]+", " ", title.casefold()).strip()
        if not url or not title_key or title_key in seen_titles:
            return
        key = link_key(url)
        if key in seen_urls:
            return
        host = urlsplit(url).hostname.removeprefix("www.")
        domain = extract_domain(host).top_domain_under_public_suffix
        publisher = provider if kind == "original" else host
        role = source_role(domain, host, kind, provider)
        context = original_context.get(url) if kind == "original" else row.get("summary")
        context = clean_text(context, 800)
        if kind == "research" and (not context or context.casefold() == title.casefold()):
            return
        if len(context) >= 80 and context.casefold() in seen_excerpts:
            return
        seen_excerpts.add(context.casefold())
        seen_urls.add(key)
        seen_titles.add(title_key)
        evidence.append({
            "title": title,
            "url": url,
            "publisher": publisher or host,
            "kind": kind,
            "context": context,
            "role": role,
            "primary": primary,
            "published_at": clean_text(row.get("published_at"), 40),
        })

    for story_id in selected_ids:
        for source in stories[story_id - 1].get("sources", [])[:3]:
            add(source, "original", primary=story_id == selected_ids[0])

    # A full page of discussion must not crowd out a filing found on the broader pass.
    original_count = len(evidence)
    for result in research_results:
        add(result, "research")
    if len(evidence) - original_count > 12:
        research = sorted(evidence[original_count:], key=lambda row: row["role"] != "coverage")
        evidence = evidence[:original_count] + research[:12]
    for index, row in enumerate(evidence, 1):
        row["id"] = f"s{index}"
    return evidence
