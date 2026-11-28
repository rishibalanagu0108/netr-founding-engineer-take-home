# Part 1 — Zepto collection report

## Current status

The direct-endpoint collector and its automated tests are complete, but the data
run in this environment is **not complete yet**. Zepto's public website works and
accepted the assignment's Koramangala location, but direct calls to the API
gateway returned HTTP 202 with `x-amzn-waf-action: challenge`. I did not bypass
that control or turn browser-rendered cards into fake API output. The checked-in
CSV therefore currently contains only its required header, and
`outputs/part1/run_summary.json` records the failed attempt. A valid, locally
exported Zepto session is required to produce the final 30-scope dataset.

## How the collector works

I chose **Yoga Bar** as the reference brand and collect the complete result list,
not only Yoga Bar rows, so its true position and sponsored/organic competition
remain measurable. Inspection of Zepto's production web bundle (version
18.2.11) showed that the site uses `https://bff-gateway.zepto.com/`. The code
first resolves each supplied address through
`api/v1/maps/place/autocomplete/` and `api/v1/maps/place/details/`, then calls
`serviceability-service/api/v1/serviceability` to obtain the location-specific
store headers. It requests each search page from
`search-federator-service/api/v1/search`; if that endpoint returns HTTP 400, it
uses the web application's POST fallback at
`user-search-service/api/v3/search`. Pagination ends only when Zepto reports
`hasReachedEnd`, declares the final page, or returns no products.

The safest session hand-off is a temporary local file. In Chrome DevTools,
select a successful Zepto search API request, choose **Copy as cURL (bash)**,
and save that text outside the repository. Do not paste it into chat. Run from
the repository root:

```bash
python3 src/netr/zepto.py --session-curl /tmp/zepto-session.curl
```

The cURL text is parsed and never executed. Only an allowlist of Zepto session
headers is loaded; authorization headers and unrelated headers are ignored. The
cookie can alternatively be supplied through `ZEPTO_COOKIE`. Session values are
never written to outputs.
The collector saves `outputs/part1/zepto_search_results.csv`, a bounded set of
sanitized JSON examples in `outputs/part1/raw/`, and a run summary. It exits with
status 2 unless all 3 localities × 10 keywords complete, so a partial file cannot
silently look successful.

## Reliability and validation

Requests have bounded exponential backoff for HTTP 429, 500, 502, 503, and 504,
and honour `Retry-After` up to a fixed ceiling. Search GET-to-POST fallback is
limited to the observed HTTP 400 case. WAF challenges fail immediately instead
of being retried aggressively. Raw samples are recursively scrubbed for cookies,
authorization data, tokens, device IDs, and session IDs before they are saved.

The tests verify retry bounds and `Retry-After`, the GET/POST behaviour, WAF
detection, product de-duplication and field normalization, pagination, secret
redaction, and the exact assignment CSV header. After the authenticated run, I
will also compare several CSV rows with the visible Zepto search page at the same
location and time, check that positions are ordered, verify prices and stock
labels, and confirm that every locality-keyword scope appears in the run summary.

Some fields may remain genuinely unavailable. `units available` is left blank
when the response exposes only an in-stock flag. Sponsored is derived only from
explicit ad/sponsored fields or badges, never inferred from rank. Any response
shape that cannot provide a store ID or coordinates is treated as a failure and
documented rather than guessed.
