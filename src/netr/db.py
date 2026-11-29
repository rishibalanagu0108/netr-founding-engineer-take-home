"""SQLite persistence for QuickShelf crawl work and normalized results."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path
from typing import Any, Iterable, Mapping


SCHEMA = """
CREATE TABLE IF NOT EXISTS stores (
    store_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    city TEXT NOT NULL,
    lat REAL NOT NULL,
    lng REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS keywords (
    keyword TEXT PRIMARY KEY,
    monthly_searches INTEGER NOT NULL CHECK (monthly_searches >= 0)
);

CREATE TABLE IF NOT EXISTS crawl_jobs (
    job_id INTEGER PRIMARY KEY,
    store_id TEXT NOT NULL REFERENCES stores(store_id),
    keyword TEXT NOT NULL REFERENCES keywords(keyword),
    day TEXT NOT NULL,
    page INTEGER NOT NULL CHECK (page >= 1),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'running', 'succeeded', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    last_error TEXT,
    started_at TEXT,
    completed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (store_id, keyword, day, page)
);

CREATE INDEX IF NOT EXISTS crawl_jobs_status_idx
    ON crawl_jobs(status, day, store_id, keyword, page);

CREATE TABLE IF NOT EXISTS measurements (
    job_id INTEGER PRIMARY KEY REFERENCES crawl_jobs(job_id) ON DELETE CASCADE,
    response_store_id TEXT NOT NULL,
    total INTEGER NOT NULL CHECK (total >= 0),
    has_next INTEGER NOT NULL CHECK (has_next IN (0, 1)),
    result_count INTEGER NOT NULL CHECK (result_count >= 0),
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS search_results (
    job_id INTEGER NOT NULL REFERENCES crawl_jobs(job_id) ON DELETE CASCADE,
    position INTEGER NOT NULL CHECK (position >= 1),
    product_id TEXT NOT NULL,
    title TEXT NOT NULL,
    brand TEXT NOT NULL,
    price INTEGER NOT NULL CHECK (price >= 0),
    mrp INTEGER NOT NULL CHECK (mrp >= 0),
    in_stock INTEGER NOT NULL CHECK (in_stock IN (0, 1)),
    sponsored INTEGER NOT NULL CHECK (sponsored IN (0, 1)),
    PRIMARY KEY (job_id, position)
);

CREATE TABLE IF NOT EXISTS raw_responses (
    job_id INTEGER PRIMARY KEY REFERENCES crawl_jobs(job_id) ON DELETE CASCADE,
    payload_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);
"""


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def connect(path: Path | str) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=30, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA synchronous = FULL")
    return connection


def init_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(SCHEMA)


def save_discovery(
    connection: sqlite3.Connection,
    stores: Iterable[Mapping[str, Any]],
    keywords: Iterable[Mapping[str, Any]],
) -> None:
    connection.execute("BEGIN IMMEDIATE")
    try:
        connection.executemany(
            """
            INSERT INTO stores(store_id, name, city, lat, lng)
            VALUES (:store_id, :name, :city, :lat, :lng)
            ON CONFLICT(store_id) DO UPDATE SET
                name=excluded.name, city=excluded.city,
                lat=excluded.lat, lng=excluded.lng
            """,
            stores,
        )
        connection.executemany(
            """
            INSERT INTO keywords(keyword, monthly_searches)
            VALUES (:keyword, :monthly_searches)
            ON CONFLICT(keyword) DO UPDATE SET
                monthly_searches=excluded.monthly_searches
            """,
            keywords,
        )
        connection.execute("COMMIT")
    except Exception:
        connection.execute("ROLLBACK")
        raise


def create_initial_jobs(connection: sqlite3.Connection, days: Iterable[str]) -> int:
    now = utc_now()
    before = connection.total_changes
    connection.execute("BEGIN IMMEDIATE")
    try:
        for day in days:
            connection.execute(
                """
                INSERT OR IGNORE INTO crawl_jobs(
                    store_id, keyword, day, page, created_at, updated_at
                )
                SELECT stores.store_id, keywords.keyword, ?, 1, ?, ?
                FROM stores CROSS JOIN keywords
                """,
                (day, now, now),
            )
        connection.execute("COMMIT")
    except Exception:
        connection.execute("ROLLBACK")
        raise
    return connection.total_changes - before


def recover_running_jobs(connection: sqlite3.Connection) -> int:
    now = utc_now()
    cursor = connection.execute(
        """
        UPDATE crawl_jobs
        SET status='pending', started_at=NULL,
            last_error='recovered after interrupted process', updated_at=?
        WHERE status='running'
        """,
        (now,),
    )
    return cursor.rowcount


def requeue_failed_jobs(connection: sqlite3.Connection) -> int:
    cursor = connection.execute(
        """
        UPDATE crawl_jobs
        SET status='pending', last_error=NULL, started_at=NULL,
            completed_at=NULL, updated_at=?
        WHERE status='failed'
        """,
        (utc_now(),),
    )
    return cursor.rowcount


def claim_next_job(connection: sqlite3.Connection) -> dict[str, Any] | None:
    connection.execute("BEGIN IMMEDIATE")
    try:
        row = connection.execute(
            """
            SELECT job_id, store_id, keyword, day, page, attempts
            FROM crawl_jobs
            WHERE status='pending'
            ORDER BY day, store_id, keyword, page
            LIMIT 1
            """
        ).fetchone()
        if row is None:
            connection.execute("COMMIT")
            return None
        now = utc_now()
        connection.execute(
            """
            UPDATE crawl_jobs
            SET status='running', attempts=attempts+1, started_at=?,
                last_error=NULL, updated_at=?
            WHERE job_id=? AND status='pending'
            """,
            (now, now, row["job_id"]),
        )
        claimed = connection.execute(
            """
            SELECT job_id, store_id, keyword, day, page, attempts
            FROM crawl_jobs WHERE job_id=?
            """,
            (row["job_id"],),
        ).fetchone()
        connection.execute("COMMIT")
        return dict(claimed)
    except Exception:
        connection.execute("ROLLBACK")
        raise


def record_response(
    connection: sqlite3.Connection,
    job: Mapping[str, Any],
    payload: Mapping[str, Any],
) -> None:
    results = payload["results"]
    now = utc_now()
    connection.execute("BEGIN IMMEDIATE")
    try:
        connection.execute(
            """
            INSERT INTO measurements(
                job_id, response_store_id, total, has_next, result_count, fetched_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                response_store_id=excluded.response_store_id,
                total=excluded.total,
                has_next=excluded.has_next,
                result_count=excluded.result_count,
                fetched_at=excluded.fetched_at
            """,
            (
                job["job_id"],
                payload["store_id"],
                payload["total"],
                int(payload["has_next"]),
                len(results),
                now,
            ),
        )
        connection.execute("DELETE FROM search_results WHERE job_id=?", (job["job_id"],))
        connection.executemany(
            """
            INSERT INTO search_results(
                job_id, position, product_id, title, brand,
                price, mrp, in_stock, sponsored
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    job["job_id"],
                    result["position"],
                    result["product_id"],
                    result["title"],
                    result["brand"],
                    result["price"],
                    result["mrp"],
                    int(result["in_stock"]),
                    int(result["sponsored"]),
                )
                for result in results
            ],
        )
        connection.execute(
            """
            INSERT INTO raw_responses(job_id, payload_json, fetched_at)
            VALUES (?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                payload_json=excluded.payload_json,
                fetched_at=excluded.fetched_at
            """,
            (job["job_id"], json.dumps(payload, sort_keys=True, separators=(",", ":")), now),
        )
        if payload["has_next"]:
            connection.execute(
                """
                INSERT OR IGNORE INTO crawl_jobs(
                    store_id, keyword, day, page, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    job["store_id"],
                    job["keyword"],
                    job["day"],
                    job["page"] + 1,
                    now,
                    now,
                ),
            )
        connection.execute(
            """
            UPDATE crawl_jobs
            SET status='succeeded', completed_at=?, last_error=NULL, updated_at=?
            WHERE job_id=?
            """,
            (now, now, job["job_id"]),
        )
        connection.execute("COMMIT")
    except Exception:
        connection.execute("ROLLBACK")
        raise


def fail_job(connection: sqlite3.Connection, job_id: int, message: str) -> None:
    now = utc_now()
    connection.execute(
        """
        UPDATE crawl_jobs
        SET status='failed', last_error=?, completed_at=?, updated_at=?
        WHERE job_id=?
        """,
        (message[:1000], now, now, job_id),
    )


def status_counts(connection: sqlite3.Connection) -> dict[str, int]:
    counts = {row["status"]: row["count"] for row in connection.execute(
        "SELECT status, COUNT(*) AS count FROM crawl_jobs GROUP BY status"
    )}
    return {
        "stores": connection.execute("SELECT COUNT(*) FROM stores").fetchone()[0],
        "keywords": connection.execute("SELECT COUNT(*) FROM keywords").fetchone()[0],
        "jobs": connection.execute("SELECT COUNT(*) FROM crawl_jobs").fetchone()[0],
        "pending": counts.get("pending", 0),
        "running": counts.get("running", 0),
        "succeeded": counts.get("succeeded", 0),
        "failed": counts.get("failed", 0),
        "results": connection.execute("SELECT COUNT(*) FROM search_results").fetchone()[0],
    }
