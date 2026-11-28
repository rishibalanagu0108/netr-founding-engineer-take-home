"""Measurement-scope trust classification for QuickShelf data."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from typing import Iterable


TRUSTED_CATEGORIES = {"complete", "valid_empty"}


def _placeholders(values: list[str]) -> str:
    return ",".join("?" for _ in values)


def classify_scopes(
    connection: sqlite3.Connection,
    *,
    start_day: str | None = None,
    end_day: str | None = None,
    store_ids: Iterable[str] | None = None,
    keywords: Iterable[str] | None = None,
) -> list[dict]:
    clauses = []
    parameters: list[str] = []
    stores = list(store_ids or [])
    keyword_values = list(keywords or [])
    if start_day:
        clauses.append("jobs.day >= ?")
        parameters.append(start_day)
    if end_day:
        clauses.append("jobs.day <= ?")
        parameters.append(end_day)
    if stores:
        clauses.append(f"jobs.store_id IN ({_placeholders(stores)})")
        parameters.extend(stores)
    if keyword_values:
        clauses.append(f"jobs.keyword IN ({_placeholders(keyword_values)})")
        parameters.extend(keyword_values)
    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    rows = connection.execute(
        f"""
        SELECT jobs.job_id, jobs.store_id, jobs.keyword, jobs.day, jobs.page, jobs.status,
               measurements.response_store_id, measurements.total, measurements.has_next,
               measurements.result_count,
               (SELECT COUNT(*) FROM search_results results
                WHERE results.job_id = jobs.job_id) AS stored_results
        FROM crawl_jobs jobs
        LEFT JOIN measurements ON measurements.job_id = jobs.job_id
        {where}
        ORDER BY jobs.store_id, jobs.keyword, jobs.day, jobs.page
        """,
        parameters,
    ).fetchall()
    grouped: dict[tuple[str, str, str], list[sqlite3.Row]] = defaultdict(list)
    for row in rows:
        grouped[(row["store_id"], row["keyword"], row["day"])].append(row)

    return [
        _classify_scope(store_id, keyword, day, jobs)
        for (store_id, keyword, day), jobs in grouped.items()
    ]


def _classify_scope(store_id: str, keyword: str, day: str, jobs: list[sqlite3.Row]) -> dict:
    statuses = {job["status"] for job in jobs}
    pages = [job["page"] for job in jobs]
    details = None
    if "failed" in statuses:
        category = "failed"
        details = "one or more page jobs failed"
    elif statuses != {"succeeded"} or pages != list(range(1, max(pages) + 1)):
        category = "incomplete"
        details = "page jobs are pending, running, or non-contiguous"
    elif jobs[-1]["has_next"]:
        category = "incomplete"
        details = "the final stored page declares another page"
    elif any(job["total"] is None for job in jobs):
        category = "suspicious"
        details = "a succeeded page has no measurement"
    else:
        totals = {job["total"] for job in jobs}
        stored_total = sum(job["stored_results"] for job in jobs)
        declared_total = jobs[0]["total"]
        suspicious = (
            len(totals) != 1
            or any(job["response_store_id"] != store_id for job in jobs)
            or any(job["result_count"] != job["stored_results"] for job in jobs)
            or any(bool(job["has_next"]) != (index < len(jobs) - 1)
                   for index, job in enumerate(jobs))
            or stored_total != declared_total
        )
        if suspicious:
            category = "suspicious"
            details = "stored rows, identity, pagination, or declared totals disagree"
        elif declared_total == 0:
            category = "valid_empty"
        else:
            category = "complete"
    return {
        "store_id": store_id,
        "keyword": keyword,
        "day": day,
        "category": category,
        "trusted": category in TRUSTED_CATEGORIES,
        "details": details,
        "job_ids": [job["job_id"] for job in jobs],
    }


def quality_report(connection: sqlite3.Connection, **filters) -> dict:
    scopes = classify_scopes(connection, **filters)
    counts = {
        category: sum(scope["category"] == category for scope in scopes)
        for category in ("complete", "valid_empty", "incomplete", "failed", "suspicious")
    }
    trusted = counts["complete"] + counts["valid_empty"]
    return {
        "total_scopes": len(scopes),
        "trusted_scopes": trusted,
        "coverage_pct": round(100 * trusted / len(scopes), 2) if scopes else 0.0,
        "counts": counts,
        "scopes": scopes,
    }
