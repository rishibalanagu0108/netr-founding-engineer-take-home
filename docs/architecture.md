# Architecture and production path

## Local data flow

1. `netr.cli init` discovers QuickShelf stores and keywords and creates unique page-1 jobs for every store, keyword, and supplied day.
2. `netr.cli crawl` atomically claims one pending job, performs a bounded HTTP request, and commits its measurement, normalized rows, raw payload, completion state, and any next-page job in one transaction.
3. The trust layer groups page jobs into store-keyword-day scopes and classifies each as complete, valid-empty, incomplete, failed, or suspicious.
4. Deterministic metric functions read only complete and valid-empty scopes and return coverage with every aggregate.
5. The dashboard renders those metrics server-side. The ask-box converts a supported question into literal metric filters and returns the same deterministic values with evidence.

## Trust boundaries

- QuickShelf and Zepto responses are untrusted external input.
- SQLite constraints, response-shape checks, identity checks, declared totals, pagination consistency, and normalized row counts establish measurement validity.
- The optional Google Gemini model is an untrusted planner. Its schema-constrained JSON response is validated against an operation allowlist and discovered store and keyword values.
- The model never receives database credentials, executes SQL, or supplies a displayed number.
- Secrets come only from environment variables or an explicitly supplied local Zepto cURL file. They are never written to repository outputs.

## Failure model

- HTTP 429, 500, 502, and transport timeouts receive bounded retries.
- `Retry-After` is honored when present; other transient responses use exponential backoff.
- A killed process can leave only its current job as `running`. The next crawl invocation resets that job to `pending`.
- A response and its normalized rows are one transaction, so a committed success cannot contain half a page.
- Exhausted retries and invalid successful responses become durable failed or suspicious coverage rather than false zeroes.

## Production scaling

Forty stores by 150 keywords four times daily produces 24,000 base scopes per day before pagination. At that point:

- move the ledger to Postgres and claim jobs with `FOR UPDATE SKIP LOCKED` plus expiring worker leases;
- run horizontally scaled workers behind global, provider, and store-specific token buckets;
- place immutable compressed raw responses in object storage and retain only hashes and object keys in the database;
- partition jobs and results by crawl date, and materialize versioned daily metrics incrementally;
- add scheduler windows, dead-letter review, latency and coverage alerts, and explicit replay tooling;
- serve the dashboard from read replicas or a separate analytics store;
- preserve the current quality categories and metric definitions as versioned contracts.

The local implementation intentionally avoids simulating this infrastructure. Its goal is to make job identity, atomicity, trust, and metric semantics easy to inspect.
