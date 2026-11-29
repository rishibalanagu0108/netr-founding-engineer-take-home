from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from netr import db  # noqa: E402
from netr.cli import command_crawl  # noqa: E402


class DeliveryTests(unittest.TestCase):
    def test_crawl_command_completes_dynamic_pages_in_one_process(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "crawl.db"
            connection = db.connect(database)
            db.init_schema(connection)
            db.save_discovery(
                connection,
                [{"store_id": "S01", "name": "One", "city": "City", "lat": 1.0, "lng": 2.0}],
                [{"keyword": "protein bar", "monthly_searches": 92000}],
            )
            db.create_initial_jobs(connection, ["2026-11-01"])
            connection.close()

            class FakeClient:
                def __init__(self, *args, **kwargs):
                    pass

                def fetch_search(self, job):
                    page = job["page"]
                    return {
                        "store_id": job["store_id"],
                        "keyword": job["keyword"],
                        "day": job["day"],
                        "page": page,
                        "total": 2,
                        "has_next": page == 1,
                        "results": [{
                            "position": page,
                            "product_id": f"P{page}",
                            "title": "Peakfuel product",
                            "brand": "Peakfuel",
                            "price": 90,
                            "mrp": 100,
                            "in_stock": True,
                            "sponsored": False,
                        }],
                    }

            args = argparse.Namespace(
                db=database,
                base_url="http://example.test",
                timeout=1.0,
                max_jobs=None,
                retry_failed=False,
            )
            output = io.StringIO()
            with mock.patch("netr.cli.QuickShelfClient", FakeClient), contextlib.redirect_stdout(output):
                exit_code = command_crawl(args)

            result = json.loads(output.getvalue())
            self.assertEqual(0, exit_code)
            self.assertEqual(2, result["processed"])
            self.assertEqual(2, result["succeeded"])
            self.assertEqual(2, result["results"])


if __name__ == "__main__":
    unittest.main()
