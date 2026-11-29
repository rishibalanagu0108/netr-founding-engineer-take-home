from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from urllib import parse


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from netr import db  # noqa: E402
from netr.quickshelf import (  # noqa: E402
    HTTPResponse,
    QuickShelfClient,
    QuickShelfHTTPError,
    QuickShelfShapeError,
)


STORE = {"store_id": "S01", "name": "One", "city": "Bengaluru", "lat": 1.0, "lng": 2.0}
KEYWORD = {"keyword": "protein bar", "monthly_searches": 92000}


def response(payload, status=200, headers=None):
    return HTTPResponse(status, headers or {}, json.dumps(payload).encode())


def search_payload(page: int, *, has_next: bool) -> dict:
    return {
        "store_id": "S01",
        "keyword": "protein bar",
        "day": "2026-11-01",
        "page": page,
        "total": 2,
        "has_next": has_next,
        "results": [
            {
                "position": page,
                "product_id": f"P{page}",
                "title": f"Product {page}",
                "brand": "Peakfuel",
                "price": 90,
                "mrp": 100,
                "in_stock": True,
                "sponsored": False,
            }
        ],
    }


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class CrawlerResumeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.connection = db.connect(Path(self.temp.name) / "test.db")
        db.init_schema(self.connection)
        db.save_discovery(self.connection, [STORE], [KEYWORD])
        db.create_initial_jobs(self.connection, ["2026-11-01"])

    def tearDown(self):
        self.connection.close()
        self.temp.cleanup()

    def test_rate_limit_and_transient_errors_retry_with_bounds(self):
        responses = [
            response({"error": "rate_limited"}, 429, {"retry-after": "2"}),
            response({"error": "upstream"}, 502),
            response({"ok": True}),
        ]
        clock = FakeClock()
        client = QuickShelfClient(
            "http://example.test",
            transport=lambda url, timeout: responses.pop(0),
            max_attempts=3,
            backoff_base=0.5,
            min_interval=0,
            sleep=clock.sleep,
            clock=clock,
        )

        self.assertEqual({"ok": True}, client.get_json("/test"))
        self.assertEqual([2.0, 1.0], clock.sleeps)

        calls = []

        def always_fails(url, timeout):
            calls.append(url)
            return response({"error": "internal"}, 500)

        client = QuickShelfClient(
            "http://example.test",
            transport=always_fails,
            max_attempts=3,
            backoff_base=0,
            min_interval=0,
            sleep=lambda seconds: None,
        )
        with self.assertRaises(QuickShelfHTTPError):
            client.get_json("/test")
        self.assertEqual(3, len(calls))

    def test_client_spaces_requests(self):
        clock = FakeClock()
        client = QuickShelfClient(
            "http://example.test",
            transport=lambda url, timeout: response({"ok": True}),
            min_interval=0.25,
            sleep=clock.sleep,
            clock=clock,
        )

        client.get_json("/one")
        client.get_json("/two")

        self.assertEqual([0.25], clock.sleeps)

    def test_incomplete_search_response_retries_with_bounds(self):
        clock = FakeClock()
        responses = [response({"results": []}), response(search_payload(1, has_next=False))]
        client = QuickShelfClient(
            "http://example.test",
            transport=lambda url, timeout: responses.pop(0),
            max_attempts=3,
            min_interval=0,
            sleep=clock.sleep,
            clock=clock,
        )
        job = db.claim_next_job(self.connection)
        self.assertEqual(1, client.fetch_search(job)["page"])
        self.assertEqual([0.5], clock.sleeps)

        calls = []

        def incomplete(url, timeout):
            calls.append(url)
            return response({"results": []})

        client = QuickShelfClient(
            "http://example.test",
            transport=incomplete,
            max_attempts=3,
            min_interval=0,
            sleep=lambda seconds: None,
        )
        with self.assertRaises(QuickShelfShapeError):
            client.fetch_search(job)
        self.assertEqual(3, len(calls))

    def test_failed_job_can_be_requeued_and_completed(self):
        job = db.claim_next_job(self.connection)
        db.fail_job(self.connection, job["job_id"], "search response is incomplete")
        self.assertEqual(1, db.requeue_failed_jobs(self.connection))
        self.assertEqual(0, db.requeue_failed_jobs(self.connection))

        retried = db.claim_next_job(self.connection)
        self.assertEqual(job["job_id"], retried["job_id"])
        self.assertEqual(2, retried["attempts"])
        db.record_response(self.connection, retried, search_payload(1, has_next=False))
        self.assertEqual(1, db.status_counts(self.connection)["succeeded"])

    def test_pagination_restart_and_raw_evidence_are_idempotent(self):
        requested_pages = []

        def transport(url, timeout):
            page = int(dict(parse.parse_qsl(parse.urlsplit(url).query))["page"])
            requested_pages.append(page)
            return response(search_payload(page, has_next=page == 1))

        client = QuickShelfClient("http://example.test", transport=transport, min_interval=0)

        first = db.claim_next_job(self.connection)
        db.record_response(self.connection, first, client.fetch_search(first))

        interrupted = db.claim_next_job(self.connection)
        self.assertEqual(2, interrupted["page"])
        self.assertEqual(1, db.recover_running_jobs(self.connection))

        resumed = db.claim_next_job(self.connection)
        self.assertEqual(interrupted["job_id"], resumed["job_id"])
        db.record_response(self.connection, resumed, client.fetch_search(resumed))

        counts = db.status_counts(self.connection)
        self.assertEqual([1, 2], requested_pages)
        self.assertEqual(2, counts["jobs"])
        self.assertEqual(2, counts["succeeded"])
        self.assertEqual(2, counts["results"])
        self.assertEqual(
            2,
            self.connection.execute("SELECT COUNT(*) FROM raw_responses").fetchone()[0],
        )
        self.assertIsNone(db.claim_next_job(self.connection))


if __name__ == "__main__":
    unittest.main()
