# Tech Pulse fetcher

This repository runs HeySignal’s scheduled data pipeline. It collects tech coverage, prepares a daily snapshot, and publishes it to Supabase. The [FastAPI backend](https://github.com/pouyan-sajadi/signal-news-backend) serves the latest snapshot at `GET /api/tech-pulse/latest`. The [HeySignal frontend](https://github.com/pouyan-sajadi/signal-news-frontend) displays it.

## Snapshot contents

| Key in `pulse_data` | Contents |
| --- | --- |
| `github_language_distribution` | Language counts and repository details from GitHub Trending. |
| `product_hunt_tag_connections` | Product Hunt categories and launch details for the treemap. |
| `product_hunt_leaderboard` | Available official ranks from the top three Product Hunt launches for the Pacific day. |
| `news_word_cloud` | Up to five headlines with article links, and up to four RSS-backed report topic themes. |
| `prediction_markets` | Polymarket movers from PredictionScan with probability, 24-hour change, and volume. |
| `market_map` | Dated US inflation, unemployment and Treasury readings. |
| `market_deep_dive` | One optional market story with linked evidence and a longer-term outlook. |

## Markets and economy

The [market collector](src/market_map.py) runs once per snapshot. [BLS](https://www.bls.gov/developers/api_signature_v2.htm) provides annual CPI inflation from the same month's unadjusted index a year earlier and the seasonally adjusted unemployment rate. The [US Treasury](https://home.treasury.gov/treasury-daily-interest-rate-xml-feed) provides the 10-year yield. These three readings require no API key. Their observation dates are independent of market close dates.

When at least three observations are available, each reading includes a `history` array of up to twelve dated values in chronological order, including the latest. Missing observations are omitted. These use the same BLS and Treasury responses as the headline values. The frontend fetches index and ETF quotes independently of this daily job.

To check just this collector locally without writing to Supabase, run

```sh
python -c 'from src.market_map import collect_market_map; print(collect_market_map())'
```

## Prerequisites

- Python 3.12, matching the daily workflow
- A Supabase project with a `tech_pulses` table and a key that can read and insert snapshots
- An OpenAI-compatible gateway URL, API key, and model
- Product Hunt GraphQL token (optional, used for the provider comparison and fallback)

## Run locally

### Setup

1.  **Clone the repository:**
    ```bash
    git clone https://github.com/pouyan-sajadi/tech_pulse_fetcher.git
    cd tech_pulse_fetcher
    ```

2.  **Create a virtual environment:**
    ```bash
    python3.12 -m venv venv
    source venv/bin/activate  # On Windows: venv\Scripts\activate
    ```

3.  **Install dependencies:**
    ```bash
    pip install -r requirements.txt
    ```

4.  **Set up environment variables:**
    Create a `.env` file in the root directory and add your API keys and Supabase credentials:
    ```
    LLM_API_KEY="your_gateway_api_key"
    LLM_BASE_URL="https://your-provider.example/v1"
    LLM_MODEL="your-model-name"
    # LLM_REASONING_EFFORT="medium" # Optional
    PRODUCT_HUNT_TOKEN="your_product_hunt_token" # Optional
    SUPABASE_URL="your_supabase_url"
    SUPABASE_KEY="your_supabase_key"
    ```

    The LLM client sends requests to the OpenAI-compatible gateway configured through the `LLM_*` variables.
    Set `LLM_REASONING_EFFORT` to a level supported by the selected model and gateway (for example, `low`, `medium`, or `high`). It controls reasoning effort for all Pulse LLM calls. Leave it unset or blank to use the provider's default.

### Running the Workflow Manually

To run the entire data fetching and processing pipeline manually, execute the `main.py` script:

```bash
python main.py
```

This collects and processes the feeds, attempts a deep dive using available evidence, writes a JSON snapshot under `processed_data/`, and inserts the snapshot into the configured Supabase project. Use a development Supabase project for local publishing runs.

Run the automated tests without publishing a snapshot.

```sh
python -m unittest discover -s tests -v
```

### Suggested report topics

The news curation step also proposes search phrases and questions for **Create a report**, using the full RSS batch. [The data processor](src/data_processor.py) resolves the model’s source IDs to article links and keeps up to four themes with at least two distinct article headlines. Themes are stored under `pulse_data.news_word_cloud.report_topic_themes`. The frontend uses these and the available deep dive headline to choose up to three suggestions.

### Daily Market Deep Dive

Pulse uses the configured LLM and the past week's headlines to rank up to three distinct market developments. It publishes the first supported story, with a short takeaway, a sequence of events, business impact and a conditional one-year and two-to-three-year outlook.

1. Research the first candidate with [Last30Days v5.1.2](https://github.com/mvanhorn/last30days-skill/releases/tag/v5.1.2). Its 30-day search covers the public web (`grounding`), Hacker News and Reddit. GitHub Actions pins the [exact revision](.github/workflows/daily-pulse.yml). The subprocess has an empty home directory, no browser cookies, no persistence and no model or Supabase credentials.
2. Require coverage from at least two independent publishers, both in the evidence and in the final citations. Two original outlets can be enough, including when research fails. [The research adapter](src/market_research.py) treats direct newsroom feeds, recognized reporting and research sites, and government sources as coverage. Other web results can supply context. Discussion is optional and cannot establish a fact. The adapter uses the bundled public suffix list to group subdomains, removes duplicate links, headlines and repeated long excerpts, and leaves relevance and factual support to the editor.
3. Broaden the search once if evidence is thin. If the editor declines a story, try again only with changed evidence. A malformed draft gets one repair with the precise errors. A timeout gets one retry. Each story has at most two draft calls (60 and 120 seconds). Each search has at most 60 seconds. A shared six-minute budget limits further calls and reserves time for a draft.
4. Move on if the candidate still fails. If none qualify, publish the regular dashboard without a deep dive. The optional `pulse_data.market_deep_dive` keeps the [frontend's inline citation format](https://github.com/pouyan-sajadi/signal-news-frontend/blob/main/client/src/types/marketDeepDive.ts). The summary must cite original coverage of the chosen story. Each point must cite a supplied source. Only cited links are published.

To enable web and community research locally, check out the pinned revision and set `LAST30DAYS_SCRIPT` to the absolute path to its `skills/last30days/scripts/last30days.py`. The default keyless backend needs no new secret. Removing the variable limits research to the available news coverage.

**Monitoring.** GitHub Actions warns when a snapshot publishes without a dive. The **Market Deep Dive** job summary shows candidate rank, focused or broader search, provider status and ranked result counts, validation failures, and which attempt succeeded. Search the job log for `market_deep_dive` for structured events. They omit credentials, queries, article text and model responses.

The 95% coverage target measures the last 30 Toronto calendar days including today. A day counts if its latest published snapshot has a deep dive headline. Missing days count against coverage. Reruns replace the day's result in the calculation. If the history query fails or reaches its row limit, the summary marks coverage unavailable. No extra table or metric write is required.

If the run list has no entry for the day, check the schedule and the date of the latest dashboard snapshot. A published regular snapshot and a missing scheduled run are separate outcomes. If the publish step fails, resolve that error before rerunning. Use **Run workflow** to publish a fresh snapshot when a manual recovery is needed.

### Product Hunt

Each run reads the current Pacific day's official Product Hunt MCP leaderboard and the existing vote-ordered GraphQL feed concurrently. The chart receives the ranked MCP launches with a title, launch link, tagline and at least one named category. One usable launch is enough. When none qualify or the read fails, the collector tries the GraphQL results, then the RSS feed. The collector allows each provider 15 seconds. Only the selected batch goes through chart generation.

The leaderboard section uses only official ranks 1 through 3 from the MCP result. If a rank is missing, Pulse publishes the available ranks. GraphQL and RSS can still supply the treemap. Search for `product_hunt_comparison` in the job log for the selected provider, counts, timings, and failures. When both MCP and GraphQL succeed, the log includes the launch slugs in each feed and their overlap. [Product Hunt MCP](https://www.producthunt.com/mcp/install)

### Prediction markets

The dashboard reads open Polymarket movers in technology, science, and crypto from the keyless PredictionScan MCP. It publishes up to ten contracts with their market-implied probability, 24-hour change in percentage points, and 24-hour trading volume in USD. The collector limits repeats from the same event within each category and caps crypto at three contracts. The job log records usable counts by category and provider failures. A missing category or unavailable feed leaves the rest of the snapshot publishable. [PredictionScan MCP](https://github.com/JordanKarst/predictionscan-mcp)

### Automated Workflow

The [daily workflow](.github/workflows/daily-pulse.yml) targets 9:30 a.m. Toronto time every day, including weekends, and follows Toronto’s daylight saving time. GitHub can delay scheduled starts. Whenever a run starts, it attempts to generate the Market Deep Dive and publish a dashboard snapshot using the available data. Use **Run workflow** in GitHub Actions to publish manually.

For the automated workflow to function, you must configure the following secrets in your GitHub repository's settings (**Settings > Secrets and variables > Actions**):

- `LLM_API_KEY`
- `LLM_BASE_URL`
- `LLM_MODEL`
- `PRODUCT_HUNT_TOKEN` (optional)
- `SUPABASE_URL`
- `SUPABASE_KEY`

To configure the thinking level in GitHub Actions, add the optional repository variable `LLM_REASONING_EFFORT` under **Settings > Secrets and variables > Actions > Variables**. The next run reads the updated level.

## Project structure

- [main.py](main.py) coordinates collection, processing, and publishing.
- [tech_pulse_fetcher.py](src/tech_pulse_fetcher.py) collects GitHub Trending and RSS and calls the market and launch collectors.
- [data_processor.py](src/data_processor.py) builds the dashboard data, curated headlines, and report topic themes.
- [product_hunt.py](src/product_hunt.py) and [prediction_scan.py](src/prediction_scan.py) handle their respective feeds.
- [market_deep_dive.py](src/market_deep_dive.py) ranks stories and validates drafts. [market_research.py](src/market_research.py) runs Last30Days and checks the evidence. [market_diagnostics.py](src/market_diagnostics.py) records workflow events and writes the GitHub Actions summary.
