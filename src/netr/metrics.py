"""Deterministic, coverage-aware QuickShelf metrics."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from typing import Iterable

from .quality import classify_scopes


def _weighted_average(values: list[tuple[float, int]]) -> float | None:
    weight = sum(item_weight for _, item_weight in values)
    if not weight:
        return None
    return round(sum(value * item_weight for value, item_weight in values) / weight, 2)


def _scope_visibility(rows: list[sqlite3.Row], brand: str, placement: str | None = None) -> float:
    if placement is not None:
        sponsored = placement == "sponsored"
        rows = [row for row in rows if bool(row["sponsored"]) == sponsored]
    if not rows:
        return 0.0
    return 100 * sum(row["brand"].casefold() == brand.casefold() for row in rows) / len(rows)


def calculate_metrics(
    connection: sqlite3.Connection,
    *,
    brand: str = "Peakfuel",
    start_day: str | None = None,
    end_day: str | None = None,
    store_ids: Iterable[str] | None = None,
    keywords: Iterable[str] | None = None,
) -> dict:
    stores = list(store_ids or [])
    keyword_values = list(keywords or [])
    scopes = classify_scopes(
        connection,
        start_day=start_day,
        end_day=end_day,
        store_ids=stores,
        keywords=keyword_values,
    )
    trusted = [scope for scope in scopes if scope["trusted"]]
    job_ids = {job_id for scope in trusted for job_id in scope["job_ids"]}
    results: list[sqlite3.Row] = []
    if job_ids:
        results = [row for row in connection.execute(
            """
            SELECT jobs.job_id, jobs.store_id, jobs.keyword, jobs.day,
                   keywords.monthly_searches, results.position, results.brand,
                   results.in_stock, results.sponsored
            FROM search_results results
            JOIN crawl_jobs jobs ON jobs.job_id = results.job_id
            JOIN keywords ON keywords.keyword = jobs.keyword
            WHERE results.position <= 8
            ORDER BY jobs.day, jobs.store_id, jobs.keyword, results.position
            """
        ) if row["job_id"] in job_ids]

    by_scope: dict[tuple[str, str, str], list[sqlite3.Row]] = defaultdict(list)
    for row in results:
        by_scope[(row["store_id"], row["keyword"], row["day"])].append(row)
    volumes = {
        row["keyword"]: row["monthly_searches"]
        for row in connection.execute("SELECT keyword, monthly_searches FROM keywords")
    }

    def visibility(selected: list[dict], selected_brand: str, placement: str | None = None):
        return _weighted_average([
            (
                _scope_visibility(
                    by_scope[(scope["store_id"], scope["keyword"], scope["day"])],
                    selected_brand,
                    placement,
                ),
                volumes[scope["keyword"]],
            )
            for scope in selected
        ])

    brand_rows = [row for row in results if row["brand"].casefold() == brand.casefold()]
    stock_values = [
        (100.0 if row["in_stock"] else 0.0, row["monthly_searches"])
        for row in brand_rows
    ]
    days = sorted({scope["day"] for scope in scopes})
    latest_day = days[-1] if days else None
    previous_day = days[-2] if len(days) > 1 else None
    latest_scopes = [scope for scope in trusted if scope["day"] == latest_day]
    previous_scopes = [scope for scope in trusted if scope["day"] == previous_day]
    latest_visibility = visibility(latest_scopes, brand) if latest_day else None
    previous_visibility = visibility(previous_scopes, brand) if previous_day else None

    competitor_brands = sorted({row["brand"] for row in results if row["brand"].casefold() != brand.casefold()})
    competitors = []
    for competitor in competitor_brands:
        latest = visibility(latest_scopes, competitor) if latest_day else None
        previous = visibility(previous_scopes, competitor) if previous_day else None
        competitors.append({
            "brand": competitor,
            "latest_visibility_pct": latest,
            "previous_visibility_pct": previous,
            "change_pp": round(latest - previous, 2)
            if latest is not None and previous is not None else None,
        })
    competitors.sort(key=lambda item: (-(item["change_pp"] or 0), item["brand"]))

    counts = {
        category: sum(scope["category"] == category for scope in scopes)
        for category in ("complete", "valid_empty", "incomplete", "failed", "suspicious")
    }

    def day_coverage(day: str | None) -> dict | None:
        if day is None:
            return None
        requested = [scope for scope in scopes if scope["day"] == day]
        trusted_count = sum(scope["trusted"] for scope in requested)
        return {
            "requested_scopes": len(requested),
            "trusted_scopes": trusted_count,
            "coverage_pct": round(100 * trusted_count / len(requested), 2) if requested else 0.0,
        }

    return {
        "scope": {
            "brand": brand,
            "start_day": start_day,
            "end_day": end_day,
            "store_ids": stores,
            "keywords": keyword_values,
        },
        "coverage": {
            "requested_scopes": len(scopes),
            "trusted_scopes": len(trusted),
            "coverage_pct": round(100 * len(trusted) / len(scopes), 2) if scopes else 0.0,
            "counts": counts,
        },
        "visibility": {
            "overall_pct": visibility(trusted, brand),
            "organic_pct": visibility(trusted, brand, "organic"),
            "sponsored_pct": visibility(trusted, brand, "sponsored"),
            "definition": "search-volume-weighted share of available positions 1-8",
        },
        "stock": {
            "availability_pct": _weighted_average(stock_values),
            "observed_brand_listings": len(brand_rows),
        },
        "trend": {
            "latest_day": latest_day,
            "previous_day": previous_day,
            "latest_visibility_pct": latest_visibility,
            "previous_visibility_pct": previous_visibility,
            "change_pp": round(latest_visibility - previous_visibility, 2)
            if latest_visibility is not None and previous_visibility is not None else None,
            "latest_coverage": day_coverage(latest_day),
            "previous_coverage": day_coverage(previous_day),
        },
        "competitors": competitors,
    }
