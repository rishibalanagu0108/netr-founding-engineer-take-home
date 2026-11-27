# Product specification — Netr Founding Engineer Take Home

> Status: draft. Product implementation starts only after human approval through Genesis.

## Problem

Quick-commerce search results vary by store, keyword, date, stock status, and sponsored placement. A brand manager cannot turn thousands of raw result rows into a trustworthy morning decision without reliable collection, explicit data-quality checks, and focused analysis.

The project must prove two capabilities:

1. Collect real Zepto search results for the assignment's three Bengaluru localities and ten keywords by calling the platform endpoints directly.
2. Build an end-to-end local product on the supplied QuickShelf API that collects all historical results, survives interruption, rejects untrustworthy measurements, presents the most important Peakfuel insights, and answers natural-language questions with verifiable evidence.

## Users

- Primary user: a Peakfuel brand manager who needs a 30-second morning view of visibility, stock, sponsored versus organic performance, and competitor movement.
- Evaluator: the Netr engineering team, which will run the repository, interrupt and restart the crawler, inspect data-quality behaviour, and test the ask-box with new questions.
- Developer/operator: the candidate running crawls, reviewing failures, and maintaining the local application.

## Functional requirements

- FR-1: A Zepto collector shall collect results for all 3 required localities and all 10 required keywords using direct HTTP endpoint calls rather than browser-driven extraction.
- FR-2: The Zepto collector shall save normalized CSV rows with locality, keyword, position, product, brand, sponsored status, price, stock status, available units when exposed, store ID, and crawl timestamp.
- FR-3: The Zepto deliverable shall include representative raw responses and a short, factual collection and validation report.
- FR-4: The QuickShelf crawler shall discover stores and keywords from the supplied API and collect every store, keyword, day, and available page for the 14-day period.
- FR-5: The QuickShelf crawler shall persist request progress and resume incomplete work without duplicating completed results after termination or restart.
- FR-6: The crawler shall handle timeouts, HTTP 429, HTTP 500, and HTTP 502 responses with bounded retries, backoff, and durable failure records.
- FR-7: The crawler shall preserve raw response evidence or an equivalent auditable request record for diagnosing suspicious or incomplete measurements.
- FR-8: The application shall store normalized crawl results, crawl jobs, attempts, and measurement status in SQLite.
- FR-9: Data-quality checks shall distinguish valid zero-result measurements from failed, incomplete, or suspicious measurements and shall prevent incomplete data from being presented as zero.
- FR-10: The application shall calculate Peakfuel visibility for positions 1-8, organic and sponsored visibility separately, search-volume-weighted rollups, stock availability, trends, and competitor movement.
- FR-11: A single morning dashboard shall show the most important Peakfuel change, contributing keywords and stores, stock risks, competitor movement, and current data-coverage status.
- FR-12: The dashboard shall provide an ask-box that accepts plain-English questions and answers only from stored, validated measurements.
- FR-13: Each ask-box answer shall expose its date range, filters, metric definition, data coverage, and supporting computed values so the evaluator can verify it.
- FR-14: The model API key shall be read from an environment variable; the application shall provide a clear non-AI fallback or configuration message when no key is present.
- FR-15: The repository shall include commands for setup, mock-server startup, crawl, resume, checks, dashboard startup, tests, and Part 1 export.

## Non-functional requirements

- NFR-1: Re-running or resuming a completed QuickShelf crawl shall not create duplicate measurement rows.
- NFR-2: A forced process termination shall lose no more than the currently in-flight request; completed work shall remain committed.
- NFR-3: Retry loops shall be bounded and shall honour the Retry-After header when present.
- NFR-4: Every displayed aggregate shall exclude invalid measurements and disclose coverage for its requested scope.
- NFR-5: The local application shall run from documented commands on Python 3.10 or newer.
- NFR-6: Secrets, session tokens, cookies, and API keys shall not be committed, logged, or included in submitted raw-response samples.
- NFR-7: The implementation shall favour a small single-process architecture and standard-library capabilities unless an added dependency materially reduces risk or code.
- NFR-8: Core crawler, quality-check, metric, and ask-box query-planning behaviour shall have executable automated checks.
- NFR-9: The morning page shall be readable on a laptop viewport and communicate its main conclusion without requiring interaction.

## Constraints

- The assignment must be completed within four days.
- QuickShelf is a local Python standard-library server and intentionally produces rate limits, failures, slow responses, and misleading empty responses.
- The evaluator will kill and restart the crawler.
- Part 1 depends on Zepto's current private web or app behaviour and may require an authenticated user session and location-specific headers or cookies.
- The implementation must not bypass access controls or CAPTCHA challenges; any unsupported field or blocked collection path must be documented honestly.
- The ask-box may use any AI model, but its key must be supplied through the environment.
- AI chat logs must be included with the final submission.

## Proposed minimal architecture

- Python application with a small command-line interface.
- SQLite as the durable job ledger and analytics store.
- A lightweight Python web server with server-rendered HTML for the dashboard and ask-box.
- Deterministic Python and SQL metric functions as the source of truth.
- The language model selects from or fills parameters for approved analytics operations; it does not invent calculations or receive permission to execute arbitrary SQL.
- One repository and one database file; no message queue, container orchestration, cache service, or separate frontend build unless testing proves it necessary.

## Implementation stages

1. Part 1 investigation: document Zepto request flow, prove one endpoint call, then build the 30-search collector and CSV export.
2. QuickShelf foundation: schema, job generation, one-request fetcher, durable status model, and idempotent writes.
3. Reliable crawl: pagination, retries, rate limiting, restart and resume, raw evidence, and interruption test.
4. Trust layer: coverage checks, suspicious-response detection, metric definitions, and verified expected values.
5. Morning page: focused Peakfuel summary, trends, stock, competitor movement, and coverage display.
6. Ask-box and delivery: constrained question interpretation, evidence-backed answers, automated tests, README, scaling notes, chat logs, and final packaging.

## Non-goals

- Running the crawler continuously 24 hours a day; it is a finite batch job that an external scheduler could start later.
- Building a production-scale distributed crawler, Kubernetes deployment, message broker, or data warehouse.
- Supporting arbitrary brands or arbitrary analytics questions beyond the provided dataset and documented metric operations in the first version.
- Predicting sales or claiming causal explanations from search-position data alone.
- Hiding missing measurements, fabricating unavailable Zepto fields, or bypassing platform security controls.
- Building a native mobile application.

## Acceptance criteria

- AC-1: A documented command produces the Part 1 CSV with the required columns for every successfully measured locality-keyword combination.
- AC-2: Representative Zepto raw responses are saved with secrets removed, and the report identifies all unavailable or incomplete fields.
- AC-3: A clean QuickShelf crawl creates durable work for every discovered store, keyword, day, and page needed to reach each response's declared total.
- AC-4: Terminating the crawler after partial progress and rerunning it completes the remaining work without duplicate result rows.
- AC-5: An automated test proves bounded retry and Retry-After handling for rate-limited and transient-error responses.
- AC-6: An automated test proves that a suspicious successful-but-empty response is not silently counted as a valid zero measurement.
- AC-7: The quality report identifies complete, incomplete, failed, and valid-empty measurement scopes separately.
- AC-8: Dashboard aggregates match deterministic SQL or Python checks for at least one known date, store, and keyword slice.
- AC-9: The dashboard separates sponsored and organic visibility, weights cross-keyword summaries by monthly searches, and shows stock and coverage context.
- AC-10: The ask-box correctly answers a fixed evaluation set and returns the calculation scope and evidence used for each answer.
- AC-11: With no model key, the rest of the product still runs and the ask-box explains how to configure the missing capability.
- AC-12: A new user can follow the README to start QuickShelf, crawl data, run checks, open the page, and run tests.
- AC-13: The final README explains design decisions, omissions, production scaling to 40 stores by 150 keywords four times daily, and disagreements with AI-generated code.

## Risks

- Zepto endpoint access may change or trigger authentication or bot protection. Mitigation: investigate it first, save evidence, keep request construction isolated, rate-limit politely, and document any hard boundary rather than bypassing it.
- Soft-empty QuickShelf responses resemble valid empty searches. Mitigation: compare response shape, declared totals, expected pagination, repeated attempts, and completeness across the same scope before accepting a zero.
- An unconstrained language model may produce incorrect analytics. Mitigation: expose a small allowlist of deterministic metric operations and return calculation evidence with every answer.
- A dashboard can hide missing data behind polished charts. Mitigation: make coverage a first-class input to every aggregate and a visible part of the page.
- Time can be lost to frontend polish or infrastructure. Mitigation: use one server-rendered page and defer nonessential deployment work.

## Open questions

- Confirm the proposed minimal stack: Python, SQLite, a lightweight server-rendered web layer, and a constrained model-backed ask-box.
- Confirm whether Part 1 should be attempted immediately in the current environment or whether the user will later provide an authenticated Zepto browser session if the public flow is insufficient.
