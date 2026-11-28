# Part 1 — Zepto collection report

## Current status

The direct-endpoint collector, data run, and automated checks are complete. The
final CSV contains **873 real product rows** covering all 3 Bengaluru localities
and all 10 keywords (30/30 scopes), with 24–30 ranked products per scope, three
distinct store IDs, six sanitized raw samples, and no failed scopes. The run
summary records the one-page collection limit explicitly.

## How the collector works

I chose **Yoga Bar** as the reference brand and collect the complete first-page
result list, not only Yoga Bar rows, so its true position and
sponsored/organic competition remain measurable. Inspection of Zepto's
production web bundle (version
18.2.11) showed that the site uses `https://bff-gateway.zepto.com/`. The code
first resolves each supplied address through
`api/v1/maps/place/autocomplete/` and `api/v1/maps/place/details/`, then calls
`serviceability-service/api/v1/serviceability` to obtain the location-specific
store headers. It requests each search page from
`search-federator-service/api/v1/search`; if that endpoint returns HTTP 400, it
uses the web application's POST fallback at
`user-search-service/api/v3/search`. The submitted run deliberately collects the
first result page for every locality-keyword scope (normally 27–30 ranked
products) because full 200-product pagination triggered Zepto's HTTP 429 limit
after roughly 40 requests. The code supports more pages with `--max-pages`, but
the default prioritizes complete 3 × 10 coverage and a polite request rate.

The safest session hand-off is a temporary local file. In Chrome DevTools,
select a successful Zepto search API request, choose **Copy as cURL (bash)**,
and save that text outside the repository. Do not paste it into chat. Run from
the repository root:

```bash
python3 src/netr/zepto.py --session-curl /tmp/zepto-session.curl
```

If a rate limit interrupts the final scope, `--resume` preserves completed CSV
scopes and requests only the missing locality-keyword pairs.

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
redaction (including camelCase session keys), CSV round-tripping, and the exact
assignment header. Final data checks confirmed 30 unique scopes, three
localities, ten keywords, three store IDs, no duplicate scope-position pairs,
and no missing locality, keyword, position, product, price, store ID, or crawl
timestamp. The first visible Koramangala results and prices—SuperYou at ₹63,
RiteBite at ₹78, and Yoga Bar at ₹29—matched the CSV order and values.

The first full-pagination trial collected 1,155 valid rows before Zepto began
returning HTTP 429 after roughly 40 requests. Rather than hammer the endpoint or
present uneven coverage, the submitted run uses one page per scope. A resumable
follow-up fetched the single final rate-limited scope and produced 873 rows with
30/30 coverage. All six raw files were re-sanitized after collection and contain
no cookies, WAF tokens, authorization values, device IDs, or session IDs.

All submitted first-page rows exposed an available quantity and were in stock.
No submitted row contained an explicit sponsored/ad signal, so `sponsored` is
`no` for this run; the value is never inferred from rank. Any future field that
Zepto does not expose is left blank rather than guessed, and any response shape
that cannot provide a store ID or coordinates is treated as a failure.
