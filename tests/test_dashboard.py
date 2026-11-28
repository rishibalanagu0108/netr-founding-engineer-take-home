from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from netr import db  # noqa: E402
from netr.web import STYLESHEET_PATH, render_dashboard  # noqa: E402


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


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.connection = db.connect(Path(self.temp.name) / "test.db")
        db.init_schema(self.connection)
        db.save_discovery(
            self.connection,
            [
                {"store_id": "S1", "name": "One", "city": "City", "lat": 1.0, "lng": 2.0},
                {"store_id": "S2", "name": "Two", "city": "City", "lat": 3.0, "lng": 4.0},
            ],
            [{"keyword": "protein bar", "monthly_searches": 900}],
        )

    def tearDown(self):
        self.connection.close()
        self.temp.cleanup()

    def add_scope(self, store_id, day, results, *, total=None):
        cursor = self.connection.execute(
            """
            INSERT INTO crawl_jobs(store_id, keyword, day, page, status, created_at, updated_at)
            VALUES (?, 'protein bar', ?, 1, 'running', 'now', 'now')
            """,
            (store_id, day),
        )
        job = {
            "job_id": cursor.lastrowid,
            "store_id": store_id,
            "keyword": "protein bar",
            "day": day,
            "page": 1,
        }
        db.record_response(self.connection, job, {
            "store_id": store_id,
            "keyword": "protein bar",
            "day": day,
            "page": 1,
            "total": len(results) if total is None else total,
            "has_next": False,
            "results": results,
        })

    def test_morning_page_exposes_change_causes_stock_competitors_and_coverage(self):
        self.add_scope("S1", "2026-11-01", [
            product(1, "Peakfuel"),
            product(2, "Peakfuel", sponsored=True),
            product(3, "Rival"),
            product(4, "Other", sponsored=True),
        ])
        self.add_scope("S1", "2026-11-02", [
            product(1, "Rival"),
            product(2, "Peakfuel", sponsored=True, in_stock=False),
            product(3, "Rival", sponsored=True),
            product(4, "Other"),
        ])
        self.add_scope("S2", "2026-11-02", [], total=4)

        page = render_dashboard(self.connection)

        self.assertIn("Peakfuel visibility fell 25.0 points", page)
        self.assertIn("Organic visibility", page)
        self.assertIn("Sponsored visibility", page)
        self.assertIn("Stock availability", page)
        self.assertIn("Competitor movement", page)
        self.assertIn("Rival", page)
        self.assertIn("66.7%", page)
        self.assertIn("Suspicious", page)
        self.assertIn('name="viewport"', page)

    def test_empty_database_renders_an_actionable_empty_state(self):
        page = render_dashboard(self.connection)

        self.assertIn('data-state="empty"', page)
        self.assertIn("No trusted measurements yet", page)
        self.assertIn("Run or resume the QuickShelf crawler", page)

    def test_stylesheet_has_mobile_and_dark_mode_fallbacks(self):
        stylesheet = STYLESHEET_PATH.read_text()
        self.assertIn("@media (max-width: 680px)", stylesheet)
        self.assertIn("@media (prefers-color-scheme: dark)", stylesheet)


if __name__ == "__main__":
    unittest.main()
