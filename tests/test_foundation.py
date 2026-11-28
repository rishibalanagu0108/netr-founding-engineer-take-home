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
from netr.cli import crawl_days  # noqa: E402
from netr.quickshelf import HTTPResponse, QuickShelfClient  # noqa: E402


STORES = [
    {"store_id": "S01", "name": "One", "city": "Bengaluru", "lat": 1.0, "lng": 2.0},
    {"store_id": "S02", "name": "Two", "city": "Mumbai", "lat": 3.0, "lng": 4.0},
]
KEYWORDS = [
    {"keyword": "protein bar", "monthly_searches": 92000},
    {"keyword": "oats", "monthly_searches": 64000},
]


def response(payload, status=200, headers=None):
    return HTTPResponse(status, headers or {}, json.dumps(payload).encode())


class FakeTransport:
    def __init__(self):
        self.urls = []

    def __call__(self, url, timeout):
        self.urls.append(url)
        path = parse.urlsplit(url).path
        if path == "/v1/stores":
            return response({"stores": STORES})
        if path == "/v1/keywords":
            return response({"keywords": KEYWORDS})
        if path == "/v1/search":
            query = dict(parse.parse_qsl(parse.urlsplit(url).query))
            return response(
                {
                    "store_id": query["store"],
                    "keyword": query["keyword"],
                    "day": query["day"],
                    "page": int(query["page"]),
                    "total": 2,
                    "has_next": False,
                    "results": [
                        {
                            "position": 1,
                            "product_id": "P1",
                            "title": "Peakfuel Bar",
                            "brand": "Peakfuel",
                            "price": 90,
                            "mrp": 100,
                            "in_stock": True,
                            "sponsored": False,
                        },
                        {
                            "position": 2,
                            "product_id": "P2",
                            "title": "Brawn Bar",
                            "brand": "Brawn",
                            "price": 80,
                            "mrp": 90,
                            "in_stock": False,
                            "sponsored": True,
                        },
                    ],
                }
            )
        return response({"error": "not_found"}, status=404)


class FoundationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.connection = db.connect(Path(self.temp.name) / "test.db")
        db.init_schema(self.connection)
        self.transport = FakeTransport()
        self.client = QuickShelfClient("http://example.test", transport=self.transport)

    def tearDown(self):
        self.connection.close()
        self.temp.cleanup()

    def prepare_jobs(self):
        stores, keywords = self.client.discover()
        db.save_discovery(self.connection, stores, keywords)
        return db.create_initial_jobs(self.connection, crawl_days())

    def test_discovery_creates_all_initial_jobs_idempotently(self):
        created = self.prepare_jobs()
        created_again = db.create_initial_jobs(self.connection, crawl_days())
        counts = db.status_counts(self.connection)

        self.assertEqual(56, created)
        self.assertEqual(0, created_again)
        self.assertEqual(56, counts["jobs"])
        self.assertEqual(56, counts["pending"])

    def test_response_storage_is_idempotent(self):
        self.prepare_jobs()
        job = db.claim_next_job(self.connection)
        payload = self.client.fetch_search(job)

        db.record_response(self.connection, job, payload)
        db.record_response(self.connection, job, payload)

        counts = db.status_counts(self.connection)
        self.assertEqual(1, counts["succeeded"])
        self.assertEqual(2, counts["results"])
        measurement = self.connection.execute(
            "SELECT total, result_count FROM measurements WHERE job_id=?", (job["job_id"],)
        ).fetchone()
        self.assertEqual((2, 2), tuple(measurement))

    def test_interrupted_job_is_recovered_without_duplicate_work(self):
        self.prepare_jobs()
        first = db.claim_next_job(self.connection)
        self.assertEqual(1, first["attempts"])

        recovered = db.recover_running_jobs(self.connection)
        claimed_again = db.claim_next_job(self.connection)

        self.assertEqual(1, recovered)
        self.assertEqual(first["job_id"], claimed_again["job_id"])
        self.assertEqual(2, claimed_again["attempts"])

    def test_one_fetch_cycle_commits_job_and_results_together(self):
        self.prepare_jobs()
        job = db.claim_next_job(self.connection)
        payload = self.client.fetch_search(job)
        db.record_response(self.connection, job, payload)

        row = self.connection.execute(
            "SELECT status FROM crawl_jobs WHERE job_id=?", (job["job_id"],)
        ).fetchone()
        result_count = self.connection.execute(
            "SELECT COUNT(*) FROM search_results WHERE job_id=?", (job["job_id"],)
        ).fetchone()[0]
        self.assertEqual("succeeded", row["status"])
        self.assertEqual(2, result_count)


if __name__ == "__main__":
    unittest.main()
