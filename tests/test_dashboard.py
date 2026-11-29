from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib import parse, request


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from netr import db  # noqa: E402
from netr.askbox import answer_question  # noqa: E402
from netr.web import STYLESHEET_PATH, handler_for, render_dashboard  # noqa: E402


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
        self.database = Path(self.temp.name) / "test.db"
        self.connection = db.connect(self.database)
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

    def test_ask_box_renders_answer_and_calculation_evidence(self):
        self.add_scope("S1", "2026-11-01", [product(1, "Peakfuel"), product(2, "Rival")])
        question = "Can I trust the data?"
        answer = answer_question(self.connection, question, google_api_key="")

        page = render_dashboard(self.connection, question=question, answer=answer)

        self.assertIn('action="/ask"', page)
        self.assertIn('class="ask-launcher"', page)
        self.assertIn('data-open="true"', page)
        self.assertIn('aria-expanded="true"', page)
        self.assertIn('<strong>Ask Netr</strong>', page)
        self.assertIn(f'class="user-message">{question}</div>', page)
        self.assertIn('class="assistant-message"', page)
        self.assertIn("activity-card", page)
        self.assertIn("activity-steps", page)
        self.assertIn("Understanding your question…", page)
        self.assertIn("fetch('/api/ask/stream'", page)
        self.assertIn("sessionStorage", page)
        self.assertIn("netr-ask-history-v1", page)
        self.assertIn("submit.disabled = busy", page)
        self.assertIn("question.value = ''", page)
        self.assertIn("Trusted coverage is 100.0%", page)
        self.assertIn("Verify answer", page)
        self.assertIn('class="answer-supporting"', page)
        self.assertLess(page.index("</details>\n      <details class=\"answer-supporting\">"), page.index("Supported operations"))
        self.assertIn("Supported operations", page)
        self.assertNotIn("$ask_answer", page)
        self.assertNotIn("Peakfuel analyst", page)

    def test_ask_api_returns_a_json_answer(self):
        self.add_scope("S1", "2026-11-01", [product(1, "Peakfuel"), product(2, "Rival")])
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(self.database))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        payload = parse.urlencode({"question": "Can I trust the data?"}).encode()
        http_request = request.Request(
            f"http://127.0.0.1:{server.server_port}/api/ask",
            data=payload,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        try:
            with mock.patch.dict(os.environ, {"GOOGLE_API_KEY": ""}):
                with request.urlopen(http_request) as response:
                    body = json.load(response)
            self.assertEqual(200, response.status)
            self.assertEqual("Can I trust the data?", body["question"])
            self.assertIn("Trusted coverage is 100.0%", body["result"]["answer"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_ask_stream_reports_the_selected_operation_before_the_answer(self):
        self.add_scope("S1", "2026-11-01", [product(1, "Peakfuel"), product(2, "Rival")])
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(self.database))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        payload = parse.urlencode({"question": "Can I trust the data?"}).encode()
        http_request = request.Request(
            f"http://127.0.0.1:{server.server_port}/api/ask/stream", data=payload,
        )
        try:
            with mock.patch.dict(os.environ, {"GOOGLE_API_KEY": ""}):
                with request.urlopen(http_request) as response:
                    events = [json.loads(line) for line in response]
            self.assertEqual("Understanding your question…", events[0]["status"])
            self.assertEqual("coverage", events[1]["operation"])
            self.assertEqual("Checking data coverage…", events[1]["status"])
            self.assertEqual("Preparing your answer…", events[2]["status"])
            self.assertIn("Trusted coverage", events[3]["result"]["answer"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_ask_stream_labels_competitor_ranking(self):
        self.add_scope("S1", "2026-11-01", [product(1, "Peakfuel"), product(2, "Rival")])
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(self.database))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        payload = parse.urlencode({"question": "Who are my biggest competitors for my product?"}).encode()
        try:
            with mock.patch.dict(os.environ, {"GOOGLE_API_KEY": ""}):
                with request.urlopen(request.Request(
                    f"http://127.0.0.1:{server.server_port}/api/ask/stream", data=payload,
                )) as response:
                    events = [json.loads(line) for line in response]
            self.assertEqual("Ranking competitors by visibility…", events[1]["status"])
            self.assertIn("By latest first-screen visibility", events[3]["result"]["answer"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_stylesheet_has_mobile_and_dark_mode_fallbacks(self):
        stylesheet = STYLESHEET_PATH.read_text()
        self.assertIn(".ask-launcher", stylesheet)
        self.assertIn(".ask-header", stylesheet)
        self.assertIn(".user-message", stylesheet)
        self.assertIn(".assistant-message", stylesheet)
        self.assertIn(".activity-card", stylesheet)
        self.assertIn(".activity-step.is-complete", stylesheet)
        self.assertIn(".answer-supporting", stylesheet)
        self.assertIn("@keyframes activity-pulse", stylesheet)
        self.assertIn("position: fixed", stylesheet)
        self.assertIn("@media (max-width: 680px)", stylesheet)
        self.assertIn("@media (prefers-color-scheme: dark)", stylesheet)


if __name__ == "__main__":
    unittest.main()
