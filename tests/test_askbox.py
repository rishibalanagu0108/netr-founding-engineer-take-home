from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from netr import db  # noqa: E402
from netr.askbox import answer_question, plan_question  # noqa: E402


def product(position, brand="Peakfuel", *, stock=True):
    return {
        "position": position,
        "product_id": f"{brand}-{position}",
        "title": f"{brand} product",
        "brand": brand,
        "price": 90,
        "mrp": 100,
        "in_stock": stock,
        "sponsored": False,
    }


class AskBoxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.connection = db.connect(Path(self.temp.name) / "test.db")
        db.init_schema(self.connection)
        db.save_discovery(
            self.connection,
            [{"store_id": "S01", "name": "One", "city": "City", "lat": 1.0, "lng": 2.0}],
            [{"keyword": "protein bar", "monthly_searches": 92000}],
        )
        self.add_scope("2026-11-13", [product(1), product(2, "Rival")])
        self.add_scope("2026-11-14", [product(1, "Rival"), product(2, stock=False)])

    def tearDown(self):
        self.connection.close()
        self.temp.cleanup()

    def add_scope(self, day, results):
        cursor = self.connection.execute(
            """
            INSERT INTO crawl_jobs(store_id, keyword, day, page, status, created_at, updated_at)
            VALUES ('S01', 'protein bar', ?, 1, 'running', 'now', 'now')
            """,
            (day,),
        )
        job = {"job_id": cursor.lastrowid, "store_id": "S01", "keyword": "protein bar", "day": day, "page": 1}
        db.record_response(self.connection, job, {
            "store_id": "S01",
            "keyword": "protein bar",
            "day": day,
            "page": 1,
            "total": len(results),
            "has_next": False,
            "results": results,
        })

    def test_no_key_fallback_answers_from_deterministic_metrics_with_evidence(self):
        result = answer_question(
            self.connection,
            "How did visibility change for protein bar at S01?",
            google_api_key="",
        )

        self.assertIn("latest first-screen visibility is 50.0%", result["answer"])
        evidence = result["evidence"]
        self.assertEqual("rules", evidence["planner"])
        self.assertEqual(["S01"], evidence["filters"]["store_ids"])
        self.assertEqual(["protein bar"], evidence["filters"]["keywords"])
        self.assertEqual(100.0, evidence["coverage"]["coverage_pct"])
        self.assertIn("Set GOOGLE_API_KEY", evidence["configuration"])

    def test_fixed_evaluation_set_covers_each_supported_operation(self):
        cases = {
            "Give me a summary": "Peakfuel visibility is 50.0%",
            "What is Peakfuel stock availability?": "stock availability is 50.0%",
            "Which competitor gained visibility?": "No competitors gained visibility",
            "Which competitor lost visibility?": "No competitors lost visibility",
            "Can I trust the data coverage?": "Trusted coverage is 100.0%",
        }

        for question, expected in cases.items():
            with self.subTest(question=question):
                result = answer_question(self.connection, question, google_api_key="")
                self.assertIn(expected, result["answer"])
                self.assertEqual(100.0, result["evidence"]["coverage"]["coverage_pct"])
                self.assertIn("supporting_values", result["evidence"])

        dated = answer_question(
            self.connection,
            "What was visibility on 2026-11-14?",
            google_api_key="",
        )
        self.assertEqual(
            {"start": "2026-11-14", "end": "2026-11-14"},
            dated["evidence"]["date_range"],
        )
        self.assertIn("50.0%", dated["answer"])

    def test_biggest_competitors_uses_latest_visibility_not_movement(self):
        result = answer_question(
            self.connection, "Who are my biggest competitors for my product?", google_api_key="",
        )
        self.assertEqual("competitors", result["evidence"]["operation"])
        self.assertIn("By latest first-screen visibility", result["answer"])
        self.assertIn("Rival 50.0%", result["answer"])
        self.assertNotIn("movement", result["answer"])
        self.assertEqual("Rival", result["evidence"]["supporting_values"]["competitors"][0]["brand"])

    def test_model_can_only_return_a_validated_allowlisted_plan(self):
        captured = {}

        def transport(url, payload, headers, timeout):
            captured.update({"url": url, "payload": payload, "headers": headers, "timeout": timeout})
            plan = {
                "operation": "stock",
                "movement_direction": "all",
                "start_day": "2026-11-14",
                "end_day": "2026-11-14",
                "store_ids": ["S01"],
                "keywords": ["protein bar"],
            }
            return {
                "steps": [{
                    "type": "model_output",
                    "content": [{"type": "text", "text": f"```json\n{json.dumps(plan)}\n```"}],
                }]
            }

        plan = plan_question(
            self.connection,
            "Was Peakfuel in stock yesterday?",
            google_api_key="test-key",
            model="gemini-test",
            transport=transport,
        )

        self.assertEqual("model", plan["planner"])
        self.assertEqual("stock", plan["operation"])
        self.assertEqual("google_gemini", plan["model_provider"])
        self.assertEqual("gemini-test", plan["model_id"])
        self.assertEqual(
            "https://generativelanguage.googleapis.com/v1beta/interactions",
            captured["url"],
        )
        self.assertEqual("test-key", captured["headers"]["x-goog-api-key"])
        self.assertFalse(captured["payload"]["store"])
        self.assertEqual("application/json", captured["payload"]["response_format"]["mime_type"])
        self.assertNotIn("test-key", json.dumps(captured["payload"]))

    def test_invalid_model_plan_falls_back_without_breaking_answers(self):
        def invalid_transport(url, payload, headers, timeout):
            plan = {
                "operation": "run_sql",
                "movement_direction": "all",
                "start_day": None,
                "end_day": None,
                "store_ids": [],
                "keywords": [],
            }
            return {
                "steps": [{
                    "type": "model_output",
                    "content": [{"type": "text", "text": json.dumps(plan)}],
                }]
            }

        plan = plan_question(
            self.connection,
            "Give me a summary",
            google_api_key="test-key",
            transport=invalid_transport,
        )

        self.assertEqual("rules_fallback", plan["planner"])
        self.assertEqual("summary", plan["operation"])

        result = answer_question(
            self.connection,
            "Give me a summary",
            google_api_key="test-key",
            transport=invalid_transport,
        )
        self.assertIn("deterministic fallback used", result["evidence"]["configuration"])


if __name__ == "__main__":
    unittest.main()
