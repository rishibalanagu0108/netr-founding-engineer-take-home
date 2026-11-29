# Netr founding engineer take-home

This repository contains two deliverables:

1. A direct-endpoint Zepto collection covering the three required Bengaluru localities and ten keywords.
2. A resumable QuickShelf pipeline, trust layer, Peakfuel morning dashboard, and evidence-backed ask-box.

The application uses Python's standard library and SQLite. There is no frontend build or required third-party package.

## Setup

Python 3.10 or newer is required.

```bash
python3 -m venv .venv
source .venv/bin/activate
export PYTHONPATH="$PWD/src"
```

Run the complete test suite:

```bash
python -m unittest discover -s tests -v
```

## QuickShelf: collect, resume, and inspect

Start the supplied synthetic server in terminal one:

```bash
source .venv/bin/activate
python quickshelf_mock.py
```

In terminal two, discover the 12 stores and 12 keywords and create the 2,016 initial jobs:

```bash
source .venv/bin/activate
export PYTHONPATH="$PWD/src"
python -m netr.cli --db data/quickshelf.db init
```

Run the complete bounded crawler:

```bash
python -m netr.cli --db data/quickshelf.db crawl
```

The crawler reuses one rate-limited client, creates later-page jobs transactionally, retries transient HTTP failures, and stores each raw JSON response. A completed batch returns a non-zero status when durable failed jobs remain so missing coverage cannot look successful.

To retry previously failed jobs, including incomplete API responses, run:

```bash
python -m netr.cli --db data/quickshelf.db crawl --retry-failed
```

The supplied mock deliberately returns 502 for some page-2 requests; those jobs remain failed after a retry and are excluded from trusted metrics.

To demonstrate restart behaviour, interrupt `crawl` with `Ctrl+C`, then run the same command again:

```bash
python -m netr.cli --db data/quickshelf.db crawl
```

Previously committed work is not repeated. An in-flight `running` job is returned to `pending` before processing resumes.

Inspect progress at any time:

```bash
python -m netr.cli --db data/quickshelf.db status
```

For a short smoke run:

```bash
python -m netr.cli --db data/quickshelf.db crawl --max-jobs 25
```

## Dashboard

Start the server against the collected database:

```bash
python -m netr.web --db data/quickshelf.db --port 8080
```

Open [http://127.0.0.1:8080](http://127.0.0.1:8080). Do not open `dashboard.html` with a `file://` URL; it is a server-side template whose values and stylesheet are supplied by `netr.web`.

The morning page shows:

- the latest Peakfuel first-screen visibility change;
- organic and sponsored visibility separately;
- keyword and store drivers;
- stock availability and competitor movement;
- requested, trusted, failed, incomplete, suspicious, and valid-empty coverage.

Only complete and valid-empty store-keyword-day scopes enter metrics. A missing or suspicious measurement is disclosed as missing coverage, never converted to zero.

## Ask-box

The dashboard includes a plain-English ask-box. The same operation is available from the command line:

```bash
python -m netr.cli --db data/quickshelf.db ask "How did Peakfuel visibility change for protein bar?"
python -m netr.cli --db data/quickshelf.db ask "Which competitors gained visibility?"
python -m netr.cli --db data/quickshelf.db ask "Can I trust the latest data?"
```

Without a model key, a deterministic planner supports visibility, stock, competitor, coverage, and summary questions. With a Google API key, Gemini may choose only one of those operations and literal known filters:

```bash
export GOOGLE_API_KEY="..."
export GOOGLE_MODEL="gemini-3.8-flash"  # optional; this is the default
```

The key is read from the environment and is never stored or logged. The model cannot execute SQL or calculate answers. All numbers still come from validated SQLite measurements and deterministic metric functions. The integration calls Google's current [Gemini Interactions API](https://ai.google.dev/gemini-api/docs/get-started) directly over HTTPS with a JSON response schema, so no Google SDK dependency is required.

If the configured API key is unavailable, invalid, or out of quota, the answer discloses that deterministic fallback was used. Run `unset GOOGLE_API_KEY` to skip the model request and use the immediate local planner explicitly.

Every answer returns its operation, planner, date range, filters, metric definition, coverage, and supporting computed values.

## Part 1: Zepto export

The submitted result is already available at `outputs/part1/zepto_search_results.csv`, with its factual report at `docs/part1-report.md`.

To repeat collection, copy a successful Zepto search request from Chrome DevTools as cURL and save it outside the repository. The collector parses that file but never executes it:

```bash
python src/netr/zepto.py --session-curl /tmp/zepto-session.curl
```

Resume incomplete locality-keyword scopes with:

```bash
python src/netr/zepto.py --session-curl /tmp/zepto-session.curl --resume
```

Do not commit the temporary cURL file, cookies, device IDs, session IDs, or API keys.

## Metric definitions

- **Scope:** one store, keyword, and day across all fetched pages.
- **First-screen visibility:** the share of available positions 1-8 occupied by Peakfuel.
- **Organic/sponsored visibility:** the same calculation after filtering by placement type.
- **Weighted rollup:** the average of per-scope visibility weighted by keyword monthly searches.
- **Stock availability:** the search-volume-weighted share of observed Peakfuel first-screen listings that are in stock.
- **Coverage:** trusted complete and valid-empty scopes divided by all requested scopes.
- **Trend:** the latest requested day minus the previous requested day. If the latest day is untrusted, the result is unavailable rather than silently falling back.

## Design decisions and limitations

- SQLite WAL mode and atomic one-job transactions keep restart behaviour understandable and testable.
- Failed and suspicious scopes stay visible for diagnosis. They are not silently retried forever or included in analytics.
- Raw QuickShelf payloads are retained in SQLite for auditability; local database files are gitignored.
- The ask-box supports a deliberately small analytics vocabulary rather than arbitrary SQL or model-generated calculations.
- QuickShelf is a finite local batch, not a continuously running service.
- The Zepto output is deliberately bounded to one page per scope after full pagination hit the live endpoint's rate limit. The limitation is explicit in its run summary.

## Scaling to 40 stores and 150 keywords four times daily

That workload starts with 24,000 store-keyword scopes per day before pagination. The same durable job model remains useful, but production would replace the single local process with:

- Postgres for concurrent claims using row locks and leases;
- horizontally scaled workers with per-provider and per-store rate limits;
- an object store for compressed raw responses;
- partitioned result tables and incremental daily aggregates;
- scheduler-owned crawl windows, alerting, dead-letter review, and retention policies;
- separate read replicas or an analytics store for dashboard traffic.

The metric and quality functions should remain deterministic and versioned so a distributed collector cannot change business definitions silently.

## Where I disagreed with AI-generated suggestions

- I rejected arbitrary model-generated SQL. The model may plan an allowlisted operation, while Python owns calculations and evidence.
- I rejected adding a frontend framework and component dependency for one local page. Server-rendered HTML and native CSS satisfy the task with fewer failure modes.
- I did not treat successful-looking empty responses as zero. Declared totals, stored rows, identity, and pagination must agree first.
- I stopped the live Zepto run at one page per scope after observing rate limits instead of submitting uneven coverage or hammering the endpoint.
- I kept the dashboard template server-only instead of pretending it was a standalone HTML artifact.

## Repository map

```text
src/netr/db.py          SQLite schema and durable jobs
src/netr/quickshelf.py  QuickShelf HTTP client and retries
src/netr/quality.py     measurement trust classification
src/netr/metrics.py     deterministic Peakfuel analytics
src/netr/web.py         dashboard and ask-box HTTP server
src/netr/askbox.py      constrained question planner and evidence answers
src/netr/zepto.py       direct-endpoint Part 1 collector
tests/                  executable acceptance checks
docs/                   architecture, reports, and AI collaboration log
outputs/                submitted Zepto data and final validation artifacts
```
