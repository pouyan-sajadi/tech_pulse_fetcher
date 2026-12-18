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
| `market_map` | Dated US inflation, unemployment and Treasury readings, plus optional index and sector ETF price changes. |
| `market_deep_dive` | One optional market story with linked evidence and a longer-term outlook. |

## Markets and economy

The [market collector](src/market_map.py) runs once per snapshot. [BLS](https://www.bls.gov/developers/api_signature_v2.htm) provides annual CPI inflation from the same month's unadjusted index a year earlier and the seasonally adjusted unemployment rate. The [US Treasury](https://home.treasury.gov/treasury-daily-interest-rate-xml-feed) provides the 10-year yield. These three readings require no API key. Their observation dates are independent of market close dates.

For equities, set `EULERPOOL_API_KEY` in Actions secrets or your local environment **only if your [Eulerpool terms](https://eulerpool.com/financial-data-api/licensing) cover the intended display and snapshot storage**. The free tier covers personal projects with attribution. Confirm public use with the provider before enabling the feed on a public product. The companion dashboard displays the attribution. Without this secret, only the economic readings appear in this panel.

The job requests [three index histories](https://eulerpool.com/developers/api/index/quotes) and [eleven sector ETF histories](https://eulerpool.com/developers/api/etf/quotes), up to 434 calls in a 31-day month on the daily schedule. It sends no requests to SerpApi. The snapshot contains percentage changes and observation dates. It discards raw quotes and omits unavailable comparisons. The day comparison uses the previous available close. Week and month use the last close on or before the corresponding calendar date. A run before 6 p.m. New York time excludes the current session.

To check just this collector locally with an optional key from `.env`, without writing to Supabase, run

```sh
python -c 'from dotenv import load_dotenv; load_dotenv(); from src.market_map import collect_market_map; print(collect_market_map())'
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
    PRODUCT_HUNT_TOKEN="your_product_hunt_token" # Optional
    SUPABASE_URL="your_supabase_url"
    SUPABASE_KEY="your_supabase_key"
    ```

    The LLM client sends requests to the OpenAI-compatible gateway configured through the `LLM_*` variables.

### Running the Workflow Manually

To run the entire data fetching and processing pipeline manually, execute the `main.py` script:

```bash
python main.py
```

This collects and processes the feeds, attempts the deep dive when Last30Days is configured, writes a JSON snapshot under `processed_data/`, and inserts the snapshot into the configured Supabase project. Use a development Supabase project for local publishing runs.

Run the automated tests without publishing a snapshot.

```sh
python -m unittest discover -s tests -v
```

### Suggested report topics

The news curation step also proposes search phrases and questions for **Create a report**, using the full RSS batch. [The data processor](src/data_processor.py) resolves the model’s source IDs to article links and keeps up to four themes with at least two distinct article headlines. Themes are stored under `pulse_data.news_word_cloud.report_topic_themes`. The frontend uses these and the available deep dive headline to choose up to three suggestions.

### Daily Market Deep Dive

Pulse asks the LLM to select one market story from today's news using the past week's briefs as context. It runs [Last30Days](https://github.com/mvanhorn/last30days-skill) over a 30-day window using public Hacker News and Reddit results. The LLM uses the original coverage and research to write a one-sentence takeaway, a short sequence of events, the business impact, and a conditional outlook for the next year and the next two to three years.

The snapshot stores this optional brief as `pulse_data.market_deep_dive`. The summary and each point have structured source IDs that resolve to article URLs in the brief's `sources` array. The [HeySignal frontend](https://github.com/pouyan-sajadi/signal-news-frontend) displays those IDs as inline article links. Pulse sets a 60-second timeout for the first draft. If the request times out or the draft fails validation, Pulse logs the reason and tries once more with a 120-second timeout and the same evidence. The regular brief publishes when research is unavailable or neither attempt produces a valid draft.

GitHub Actions checks out the pinned Last30Days revision in [the daily workflow](.github/workflows/daily-pulse.yml) and sets `LAST30DAYS_SCRIPT`. To enable the deep dive locally, check out the same revision and set `LAST30DAYS_SCRIPT` to the absolute path to its `skills/last30days/scripts/last30days.py`. The public research sources use no extra API keys.

When the deep dive is missing, open that day’s Actions run and check **Market Deep Dive** in the job summary. Search the job log for `market_deep_dive` to see the run ID, stage timings, Last30Days checkout outcome and results by source, usable evidence counts, draft timeouts or validation failures, and whether Supabase acknowledged the snapshot. The structured events record counts, error codes, and validation rules. They omit credentials, article text, search queries, and model replies.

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
- `EULERPOOL_API_KEY` (optional, see Markets and economy)
- `SUPABASE_URL`
- `SUPABASE_KEY`

## Project structure

- [main.py](main.py) coordinates collection, processing, and publishing.
- [tech_pulse_fetcher.py](src/tech_pulse_fetcher.py) collects GitHub Trending and RSS and calls the market and launch collectors.
- [data_processor.py](src/data_processor.py) builds the dashboard data, curated headlines, and report topic themes.
- [product_hunt.py](src/product_hunt.py) and [prediction_scan.py](src/prediction_scan.py) handle their respective feeds.
- [market_deep_dive.py](src/market_deep_dive.py) selects and researches a story and validates the drafts. [market_diagnostics.py](src/market_diagnostics.py) records workflow events and writes the GitHub Actions summary.
