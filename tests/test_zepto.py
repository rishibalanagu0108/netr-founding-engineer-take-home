from __future__ import annotations

import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from netr.zepto import (  # noqa: E402
    CSV_COLUMNS,
    HTTPResponse,
    RetryPolicy,
    StoreContext,
    ZeptoClient,
    ZeptoWAFChallenge,
    has_reached_end,
    load_curl_session,
    normalise_products,
    read_csv,
    sanitise,
    write_csv,
)


class ScriptedTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, dict(headers), body, timeout))
        return self.responses.pop(0)


def response(status, body=None, headers=None):
    return HTTPResponse(
        status=status,
        headers=headers or {},
        body=json.dumps(body if body is not None else {}).encode(),
    )


class ZeptoClientTests(unittest.TestCase):
    def test_loads_allowlisted_headers_without_executing_curl(self):
        command = """curl 'https://bff-gateway.zepto.com/search' \\
  -H 'user-agent: Browser 1' \\
  -H 'authorization: must-not-be-loaded' \\
  -H 'cookie: aws-waf-token=temporary; location=store' \\
  -H 'store_id: store-1' \\
  -H 'x-unrelated: ignored'"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "session.curl"
            path.write_text(command, encoding="utf-8")
            headers = load_curl_session(path)

        self.assertEqual("Browser 1", headers["user-agent"])
        self.assertEqual("aws-waf-token=temporary; location=store", headers["cookie"])
        self.assertEqual("store-1", headers["store_id"])
        self.assertNotIn("authorization", headers)
        self.assertNotIn("x-unrelated", headers)

    def test_retries_are_bounded_and_honour_retry_after(self):
        transport = ScriptedTransport(
            [
                response(429, headers={"retry-after": "3"}),
                response(502),
                response(200, {"ok": True}),
            ]
        )
        sleeps = []
        client = ZeptoClient(
            transport=transport,
            sleeper=sleeps.append,
            random_value=lambda: 0,
            retry=RetryPolicy(attempts=3, base_delay=1, max_delay=10),
        )

        payload, _ = client.request_json("GET", "example")

        self.assertEqual({"ok": True}, payload)
        self.assertEqual([3.0, 2.0], sleeps)
        self.assertEqual(3, len(transport.calls))

    def test_search_falls_back_to_post_only_after_get_400(self):
        transport = ScriptedTransport([response(400), response(200, {"data": []})])
        client = ZeptoClient(transport=transport, sleeper=lambda _: None)
        context = StoreContext(
            locality="Test",
            latitude=1,
            longitude=2,
            store_id="store-1",
            headers={"storeId": "store-1"},
        )

        client.search_page(context, "protein bar", 0)

        self.assertEqual(["GET", "POST"], [call[0] for call in transport.calls])
        self.assertIn("search-federator-service", transport.calls[0][1])
        self.assertIn("user-search-service", transport.calls[1][1])
        self.assertEqual(
            {"query": "protein bar", "mode": "AUTOSUGGEST", "pageNumber": 0},
            json.loads(transport.calls[1][3]),
        )

    def test_waf_challenge_is_reported_without_retrying(self):
        transport = ScriptedTransport(
            [HTTPResponse(202, {"x-amzn-waf-action": "challenge"}, b"")]
        )
        client = ZeptoClient(
            transport=transport,
            sleeper=lambda _: self.fail("WAF challenge must not be retried"),
        )

        with self.assertRaises(ZeptoWAFChallenge):
            client.request_json("GET", "example")
        self.assertEqual(1, len(transport.calls))


class NormalisationTests(unittest.TestCase):
    def setUp(self):
        self.raw = {
            "currentPage": 0,
            "hasReachedEnd": True,
            "layout": [
                {
                    "data": {
                        "productVariantId": "sku-1",
                        "name": "Yoga Bar Protein Bar",
                        "brandName": "Yoga Bar",
                        "discountedSellingPrice": 9900,
                        "isSponsored": True,
                        "inventory": {"availableQuantity": 7},
                        "position": 2,
                        "sessionId": "must-not-leak",
                        "userSessionId": "also-must-not-leak",
                    }
                },
                {
                    "data": {
                        "productVariantId": "sku-2",
                        "name": "Other Bar",
                        "brand": {"name": "Other"},
                        "sellingPrice": 125.5,
                        "isOutOfStock": True,
                    }
                },
                # Duplicate nesting is common in widget payloads.
                {
                    "productVariantId": "sku-1",
                    "name": "Yoga Bar Protein Bar",
                    "sellingPrice": 9900,
                },
            ],
        }

    def test_normalises_and_deduplicates_products(self):
        rows = normalise_products(
            self.raw,
            locality="Koramangala",
            keyword="protein bar",
            store_id="store-1",
            crawled_at="2026-11-28T00:00:00+00:00",
        )

        self.assertEqual(2, len(rows))
        self.assertEqual("Yoga Bar", rows[0].brand)
        self.assertEqual("yes", rows[0].sponsored)
        self.assertEqual("99.00", rows[0].price)
        self.assertEqual("yes", rows[0].in_stock)
        self.assertEqual("7", rows[0].units_available)
        self.assertEqual(2, rows[0].position)
        self.assertEqual("no", rows[1].in_stock)
        self.assertEqual("125.50", rows[1].price)

    def test_normalises_production_style_nested_product(self):
        raw = {
            "data": {
                "hasReachedEnd": True,
                "layout": [
                    {
                        "productResponse": {
                            "id": "store-product-1",
                            "product": {"name": "Yoga Bar Muesli", "brand": "Yoga Bar"},
                            "productVariant": {"id": "variant-1"},
                            "discountedSellingPrice": 24900,
                            "availableQuantity": 3,
                            "outOfStock": False,
                            "isSponsored": False,
                        }
                    }
                ],
            }
        }

        rows = normalise_products(
            raw,
            locality="Whitefield",
            keyword="muesli",
            store_id="store-2",
            crawled_at="2026-11-28T00:00:00+00:00",
            position_offset=20,
        )

        self.assertEqual(1, len(rows))
        self.assertEqual("Yoga Bar Muesli", rows[0].product)
        self.assertEqual("Yoga Bar", rows[0].brand)
        self.assertEqual("249.00", rows[0].price)
        self.assertEqual(21, rows[0].position)

    def test_sanitises_nested_session_values(self):
        clean = sanitise(self.raw)
        product = clean["layout"][0]["data"]
        self.assertEqual("[REDACTED]", product["sessionId"])
        self.assertEqual("[REDACTED]", product["userSessionId"])
        self.assertEqual("Yoga Bar Protein Bar", product["name"])

    def test_pagination_uses_explicit_end_marker(self):
        self.assertTrue(has_reached_end(self.raw, 0, 2))
        self.assertFalse(has_reached_end({"hasReachedEnd": False}, 0, 0))

    def test_csv_has_assignment_columns(self):
        rows = normalise_products(
            self.raw,
            locality="Koramangala",
            keyword="protein bar",
            store_id="store-1",
            crawled_at="2026-11-28T00:00:00+00:00",
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "results.csv"
            write_csv(path, rows)
            with path.open(newline="", encoding="utf-8") as handle:
                written = list(csv.DictReader(handle))
            restored = read_csv(path)

        self.assertEqual(list(CSV_COLUMNS), list(written[0]))
        self.assertEqual("Yoga Bar Protein Bar", written[0]["product"])
        self.assertEqual(rows, restored)


if __name__ == "__main__":
    unittest.main()
