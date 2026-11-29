"""Small server-rendered morning dashboard for QuickShelf metrics."""

from __future__ import annotations

import argparse
import html
import json
import logging
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from string import Template
from typing import Sequence
from urllib import parse

from . import db
from .askbox import answer_question, competitor_ranking_requested
from .metrics import calculate_metrics


PACKAGE_DIR = Path(__file__).resolve().parent
TEMPLATE_PATH = PACKAGE_DIR / "templates" / "dashboard.html"
STYLESHEET_PATH = PACKAGE_DIR / "static" / "dashboard.css"
PROGRESS_LABELS = {
    "summary": "Preparing your search summary…",
    "visibility": "Calculating visibility…",
    "stock": "Checking stock availability…",
    "competitors": "Comparing competitor movement…",
    "coverage": "Checking data coverage…",
}


def _number(value: float | None, suffix: str = "%") -> str:
    return "Not available" if value is None else f"{value:.1f}{suffix}"


def _change(value: float | None) -> str:
    if value is None:
        return "No trusted comparison"
    sign = "+" if value > 0 else ""
    return f"{sign}{value:.1f} points"


def _movement(change: float | None) -> tuple[str, str]:
    if change is None:
        return "Latest movement unavailable", "The latest requested day has no trusted comparison."
    if change > 0:
        return f"Peakfuel visibility rose {change:.1f} points", "First-screen presence improved from the previous requested day."
    if change < 0:
        return f"Peakfuel visibility fell {abs(change):.1f} points", "First-screen presence declined from the previous requested day."
    return "Peakfuel visibility held steady", "First-screen presence was unchanged from the previous requested day."


def _slice_rows(connection: sqlite3.Connection, column: str) -> list[dict]:
    if column not in {"keyword", "store_id"}:
        raise ValueError("unsupported dashboard slice")
    rows = connection.execute(f"SELECT {column} AS value FROM {'keywords' if column == 'keyword' else 'stores'} ORDER BY value")
    output = []
    for row in rows:
        filters = {"keywords": [row["value"]]} if column == "keyword" else {"store_ids": [row["value"]]}
        metrics = calculate_metrics(connection, **filters)
        output.append({
            "name": row["value"],
            "change": metrics["trend"]["change_pp"],
            "latest": metrics["trend"]["latest_visibility_pct"],
            "coverage": metrics["trend"]["latest_coverage"],
            "stock": metrics["stock"]["availability_pct"],
            "listings": metrics["stock"]["observed_brand_listings"],
        })
    return output


def _driver_markup(items: list[dict], empty_message: str) -> str:
    usable = [item for item in items if item["change"] is not None]
    usable.sort(key=lambda item: (item["change"], item["name"]))
    if not usable:
        return f'<p class="empty-copy">{html.escape(empty_message)}</p>'
    return "".join(
        f"""
        <li>
          <span><strong>{html.escape(str(item['name']))}</strong><small>{_number(item['latest'])} latest visibility</small></span>
          <span class="delta {'negative' if item['change'] < 0 else 'positive'}">{_change(item['change'])}</span>
        </li>
        """
        for item in usable[:4]
    )


def _stock_markup(items: list[dict]) -> str:
    risks = [item for item in items if item["stock"] is not None and item["listings"]]
    risks.sort(key=lambda item: (item["stock"], item["name"]))
    if not risks:
        return '<p class="empty-copy">No trusted Peakfuel stock observations yet.</p>'
    return "".join(
        f"""
        <li>
          <span><strong>{html.escape(str(item['name']))}</strong><small>{item['listings']} observed listings</small></span>
          <span class="stock-value">{_number(item['stock'])}</span>
        </li>
        """
        for item in risks[:5]
    )


def _competitor_markup(items: list[dict]) -> str:
    if not items:
        return '<p class="empty-copy">No trusted competitor movement yet.</p>'
    return "".join(
        f"""
        <li>
          <span><strong>{html.escape(item['brand'])}</strong><small>{_number(item['latest_visibility_pct'])} latest visibility</small></span>
          <span class="delta {'positive' if (item['change_pp'] or 0) > 0 else 'negative'}">{_change(item['change_pp'])}</span>
        </li>
        """
        for item in items[:5]
    )


def _answer_markup(result: dict | None) -> str:
    if result is None:
        return ""
    evidence = result["evidence"]
    filters = evidence["filters"]
    scope = ", ".join(filters["store_ids"] + filters["keywords"]) or "All stores and keywords"
    dates = evidence["date_range"]
    date_range = f"{dates['start'] or 'earliest'} to {dates['end'] or 'latest'}"
    values = html.escape(json.dumps(evidence["supporting_values"], indent=2, sort_keys=True))
    return f"""
      <div class="answer-copy">{html.escape(result['answer'])}</div>
      <details class="answer-proof">
        <summary>Verify answer</summary>
        <dl class="answer-evidence">
          <div><dt>Scope</dt><dd>{html.escape(scope)}</dd></div>
          <div><dt>Date range</dt><dd>{html.escape(date_range)}</dd></div>
          <div><dt>Coverage</dt><dd>{evidence['coverage']['coverage_pct']:.1f}%</dd></div>
          <div><dt>Planner</dt><dd>{html.escape(evidence['planner'])}</dd></div>
        </dl>
        <p class="configuration">{html.escape(evidence['configuration'])}</p>
      </details>
      <details class="answer-supporting">
        <summary>Supporting values</summary><pre>{values}</pre>
      </details>
    """


def _exchange_markup(question: str, result: dict | None) -> str:
    if result is None:
        return ""
    return f"""
      <div class="chat-turn">
        <div class="user-message">{html.escape(question)}</div>
        <div class="assistant-message">{_answer_markup(result)}</div>
      </div>
    """


def render_dashboard(connection: sqlite3.Connection, *, question: str = "", answer: dict | None = None) -> str:
    metrics = calculate_metrics(connection)
    trend = metrics["trend"]
    coverage = metrics["coverage"]
    headline, summary = _movement(trend["change_pp"])
    latest_coverage = trend["latest_coverage"] or {"coverage_pct": 0.0, "trusted_scopes": 0, "requested_scopes": 0}
    keyword_rows = _slice_rows(connection, "keyword")
    store_rows = _slice_rows(connection, "store_id")
    counts = coverage["counts"]
    state_class = "ready" if coverage["trusted_scopes"] else "empty"
    template = Template(TEMPLATE_PATH.read_text(encoding="utf-8"))
    return template.safe_substitute(
        page_state=state_class,
        headline=html.escape(headline),
        summary=html.escape(summary),
        latest_day=html.escape(trend["latest_day"] or "No measured day"),
        previous_day=html.escape(trend["previous_day"] or "No comparison day"),
        latest_visibility=_number(trend["latest_visibility_pct"]),
        change=_change(trend["change_pp"]),
        overall_visibility=_number(metrics["visibility"]["overall_pct"]),
        organic_visibility=_number(metrics["visibility"]["organic_pct"]),
        sponsored_visibility=_number(metrics["visibility"]["sponsored_pct"]),
        stock_availability=_number(metrics["stock"]["availability_pct"]),
        coverage=_number(coverage["coverage_pct"]),
        latest_coverage=_number(latest_coverage["coverage_pct"]),
        coverage_detail=f"{coverage['trusted_scopes']} of {coverage['requested_scopes']} scopes trusted",
        complete_count=counts["complete"],
        empty_count=counts["valid_empty"],
        incomplete_count=counts["incomplete"],
        failed_count=counts["failed"],
        suspicious_count=counts["suspicious"],
        keyword_drivers=_driver_markup(keyword_rows, "No trusted keyword comparison yet."),
        store_drivers=_driver_markup(store_rows, "No trusted store comparison yet."),
        stock_risks=_stock_markup(store_rows),
        competitors=_competitor_markup(metrics["competitors"]),
        ask_exchange=_exchange_markup(question, answer),
        ask_open="true" if answer is not None else "false",
    )


def handler_for(database: Path):
    class DashboardHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/static/dashboard.css":
                self._send(200, "text/css; charset=utf-8", STYLESHEET_PATH.read_bytes())
                return
            if self.path == "/health":
                self._send(200, "application/json", b'{"ok":true}')
                return
            if self.path != "/":
                self._send(404, "text/plain; charset=utf-8", b"Not found")
                return
            connection = db.connect(database)
            try:
                db.init_schema(connection)
                body = render_dashboard(connection).encode()
                self._send(200, "text/html; charset=utf-8", body)
            except Exception as exc:
                message = f"Dashboard unavailable: {exc}".encode()
                self._send(500, "text/plain; charset=utf-8", message)
            finally:
                connection.close()

        def do_POST(self):
            if self.path not in {"/ask", "/api/ask", "/api/ask/stream"}:
                self._send(404, "text/plain; charset=utf-8", b"Not found")
                return
            api_request = self.path != "/ask"
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._ask_error(400, "Invalid request length", api_request)
                return
            if length > 4096:
                self._ask_error(413, "Question too long", api_request)
                return
            form = parse.parse_qs(self.rfile.read(length).decode())
            question = (form.get("question") or [""])[0].strip()
            if not question:
                self._ask_error(400, "Question is required", api_request)
                return
            connection = db.connect(database)
            try:
                db.init_schema(connection)
                if self.path == "/api/ask/stream":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self._stream_event({"status": "Understanding your question…"})
                    try:
                        answer = answer_question(
                            connection, question,
                            on_plan=lambda plan: self._stream_event({
                                "status": "Ranking competitors by visibility…"
                                if plan["operation"] == "competitors" and competitor_ranking_requested(question)
                                else PROGRESS_LABELS[plan["operation"]],
                                "operation": plan["operation"],
                            }),
                            on_metrics=lambda: self._stream_event({"status": "Preparing your answer…"}),
                        )
                        self._stream_event({"question": question, "result": answer})
                    except Exception:
                        logging.exception("Ask stream failed")
                        self._stream_event({"error": "Unable to answer this question."})
                    return
                answer = answer_question(connection, question)
                if api_request:
                    body = json.dumps({"question": question, "result": answer}).encode()
                    self._send(200, "application/json; charset=utf-8", body)
                else:
                    body = render_dashboard(connection, question=question, answer=answer).encode()
                    self._send(200, "text/html; charset=utf-8", body)
            except ValueError as exc:
                self._ask_error(400, str(exc), api_request)
            except Exception as exc:
                self._ask_error(500, f"Ask-box unavailable: {exc}", api_request)
            finally:
                connection.close()

        def _stream_event(self, event: dict) -> None:
            self.wfile.write(json.dumps(event).encode() + b"\n")
            self.wfile.flush()

        def _ask_error(self, status: int, message: str, api_request: bool) -> None:
            if api_request:
                self._send(
                    status,
                    "application/json; charset=utf-8",
                    json.dumps({"error": message}).encode(),
                )
            else:
                self._send(status, "text/plain; charset=utf-8", message.encode())

        def _send(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    return DashboardHandler


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("data/quickshelf.db"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args(argv)
    server = ThreadingHTTPServer((args.host, args.port), handler_for(args.db))
    print(f"Netr dashboard on http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
