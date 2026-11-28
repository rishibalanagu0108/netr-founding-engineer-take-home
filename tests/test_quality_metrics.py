from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from netr import db  # noqa: E402
from netr.metrics import calculate_metrics  # noqa: E402
from netr.quality import quality_report  # noqa: E402


def product(position, brand, *, sponsored=False, in_stock=True):
    return {
        "position": position,
        "product_id": f"{brand}-{position}",
        "title": f"{brand} product",
        "brand": brand,
        "price": 90,
        "mrp": 100,
        "in_stock": in_stock,
        "sponsored": sponsored,
    }


class QualityMetricTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.connection = db.connect(Path(self.temp.name) / "test.db")
        db.init_schema(self.connection)
        stores = [
            {"store_id": f"S{number}", "name": f"Store {number}", "city": "City", "lat": 1.0, "lng": 2.0}
            for number in range(1, 7)
        ]
        keywords = [
            {"keyword": "protein bar", "monthly_searches": 900},
            {"keyword": "oats", "monthly_searches": 100},
        ]
        db.save_discovery(self.connection, stores, keywords)

    def tearDown(self):
        self.connection.close()
        self.temp.cleanup()

    def add_job(self, store_id, keyword, day, *, payload=None, status="pending"):
        cursor = self.connection.execute(
            """
            INSERT INTO crawl_jobs(store_id, keyword, day, page, status, created_at, updated_at)
            VALUES (?, ?, ?, 1, ?, 'now', 'now')
            """,
            (store_id, keyword, day, "running" if payload is not None else status),
        )
        job = {
            "job_id": cursor.lastrowid,
            "store_id": store_id,
            "keyword": keyword,
            "day": day,
            "page": 1,
        }
        if payload is not None:
            db.record_response(self.connection, job, payload)
        return job

    def payload(self, store_id, keyword, day, results, *, total=None):
        return {
            "store_id": store_id,
            "keyword": keyword,
            "day": day,
            "page": 1,
            "total": len(results) if total is None else total,
            "has_next": False,
            "results": results,
        }

    def test_quality_report_separates_trusted_and_untrusted_scopes(self):
        day = "2026-11-01"
        self.add_job("S1", "protein bar", day, payload=self.payload("S1", "protein bar", day, [product(1, "Peakfuel")]))
        self.add_job("S2", "protein bar", day, payload=self.payload("S2", "protein bar", day, []))
        self.add_job("S3", "protein bar", day)
        self.add_job("S4", "protein bar", day, status="failed")
        self.add_job("S5", "protein bar", day, payload=self.payload("S5", "protein bar", day, [], total=3))

        report = quality_report(self.connection)

        self.assertEqual(
            {"complete": 1, "valid_empty": 1, "incomplete": 1, "failed": 1, "suspicious": 1},
            report["counts"],
        )
        self.assertEqual(40.0, report["coverage_pct"])
        suspicious = next(scope for scope in report["scopes"] if scope["store_id"] == "S5")
        self.assertFalse(suspicious["trusted"])

    def test_metrics_are_weighted_deterministic_and_exclude_suspicious_data(self):
        day_one = "2026-11-01"
        day_two = "2026-11-02"
        self.add_job(
            "S1", "protein bar", day_one,
            payload=self.payload("S1", "protein bar", day_one, [
                product(1, "Peakfuel"),
                product(2, "Peakfuel", sponsored=True),
                product(3, "Rival"),
                product(4, "Other", sponsored=True),
            ]),
        )
        self.add_job(
            "S1", "protein bar", day_two,
            payload=self.payload("S1", "protein bar", day_two, [
                product(1, "Rival"),
                product(2, "Peakfuel", sponsored=True, in_stock=False),
                product(3, "Rival", sponsored=True),
                product(4, "Other"),
            ]),
        )
        self.add_job(
            "S1", "oats", day_two,
            payload=self.payload("S1", "oats", day_two, [product(1, "Peakfuel")]),
        )
        self.add_job(
            "S6", "protein bar", day_two,
            payload=self.payload("S6", "protein bar", day_two, [], total=10),
        )

        metrics = calculate_metrics(self.connection, store_ids=["S1"])

        self.assertEqual(100.0, metrics["coverage"]["coverage_pct"])
        self.assertEqual(40.79, metrics["visibility"]["overall_pct"])
        self.assertEqual(32.5, metrics["trend"]["latest_visibility_pct"])
        self.assertEqual(50.0, metrics["trend"]["previous_visibility_pct"])
        self.assertEqual(-17.5, metrics["trend"]["change_pp"])
        self.assertEqual(67.86, metrics["stock"]["availability_pct"])
        rival = next(item for item in metrics["competitors"] if item["brand"] == "Rival")
        self.assertEqual(20.0, rival["change_pp"])

        with_suspicious = calculate_metrics(self.connection, end_day=day_two)
        self.assertEqual(1, with_suspicious["coverage"]["counts"]["suspicious"])
        self.assertLess(with_suspicious["coverage"]["coverage_pct"], 100.0)

        self.add_job("S1", "protein bar", "2026-11-03")
        missing_latest = calculate_metrics(
            self.connection,
            store_ids=["S1"],
            keywords=["protein bar"],
        )
        self.assertEqual("2026-11-03", missing_latest["trend"]["latest_day"])
        self.assertIsNone(missing_latest["trend"]["latest_visibility_pct"])
        self.assertEqual(0.0, missing_latest["trend"]["latest_coverage"]["coverage_pct"])


if __name__ == "__main__":
    unittest.main()
