"""Minimal command line interface for the QuickShelf pipeline."""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
from typing import Sequence

from . import db
from .askbox import answer_question
from .quickshelf import DEFAULT_BASE_URL, QuickShelfClient


DEFAULT_DB = Path("data/quickshelf.db")
FIRST_DAY = dt.date(2026, 11, 1)
LAST_DAY = dt.date(2026, 11, 14)


def crawl_days() -> list[str]:
    count = (LAST_DAY - FIRST_DAY).days + 1
    return [(FIRST_DAY + dt.timedelta(days=offset)).isoformat() for offset in range(count)]


def command_init(args: argparse.Namespace) -> int:
    connection = db.connect(args.db)
    try:
        db.init_schema(connection)
        stores, keywords = QuickShelfClient(args.base_url, timeout=args.timeout).discover()
        db.save_discovery(connection, stores, keywords)
        created = db.create_initial_jobs(connection, crawl_days())
        output = db.status_counts(connection) | {"created_jobs": created}
    finally:
        connection.close()
    print(json.dumps(output, indent=2, sort_keys=True))
    return 0


def command_fetch_one(args: argparse.Namespace) -> int:
    connection = db.connect(args.db)
    try:
        db.init_schema(connection)
        recovered = db.recover_running_jobs(connection)
        job = db.claim_next_job(connection)
        if job is None:
            print(json.dumps({"status": "idle", "recovered": recovered}))
            return 0
        try:
            payload = QuickShelfClient(args.base_url, timeout=args.timeout).fetch_search(job)
            db.record_response(connection, job, payload)
        except Exception as exc:
            db.fail_job(connection, job["job_id"], str(exc))
            print(json.dumps({"status": "failed", "job_id": job["job_id"], "error": str(exc)}))
            return 1
        print(
            json.dumps(
                {
                    "status": "succeeded",
                    "job_id": job["job_id"],
                    "results": len(payload["results"]),
                    "recovered": recovered,
                }
            )
        )
        return 0
    finally:
        connection.close()


def command_crawl(args: argparse.Namespace) -> int:
    connection = db.connect(args.db)
    processed = succeeded = failed = 0
    try:
        db.init_schema(connection)
        recovered = db.recover_running_jobs(connection)
        requeued = db.requeue_failed_jobs(connection) if args.retry_failed else 0
        client = QuickShelfClient(args.base_url, timeout=args.timeout)
        while args.max_jobs is None or processed < args.max_jobs:
            job = db.claim_next_job(connection)
            if job is None:
                break
            processed += 1
            try:
                db.record_response(connection, job, client.fetch_search(job))
                succeeded += 1
            except Exception as exc:
                db.fail_job(connection, job["job_id"], str(exc))
                failed += 1
        output = db.status_counts(connection) | {
            "processed": processed,
            "succeeded_this_run": succeeded,
            "failed_this_run": failed,
            "recovered": recovered,
            "requeued": requeued,
        }
    finally:
        connection.close()
    print(json.dumps(output, indent=2, sort_keys=True))
    return 1 if output["failed"] else 0


def command_ask(args: argparse.Namespace) -> int:
    connection = db.connect(args.db)
    try:
        db.init_schema(connection)
        output = answer_question(connection, " ".join(args.question))
    finally:
        connection.close()
    print(json.dumps(output, indent=2, sort_keys=True))
    return 0


def command_status(args: argparse.Namespace) -> int:
    connection = db.connect(args.db)
    try:
        db.init_schema(connection)
        output = db.status_counts(connection)
    finally:
        connection.close()
    print(json.dumps(output, indent=2, sort_keys=True))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--timeout", type=float, default=5.0)
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("init").set_defaults(handler=command_init)
    subparsers.add_parser("fetch-one").set_defaults(handler=command_fetch_one)
    crawl = subparsers.add_parser("crawl")
    crawl.add_argument("--max-jobs", type=int)
    crawl.add_argument("--retry-failed", action="store_true")
    crawl.set_defaults(handler=command_crawl)
    ask = subparsers.add_parser("ask")
    ask.add_argument("question", nargs="+")
    ask.set_defaults(handler=command_ask)
    subparsers.add_parser("status").set_defaults(handler=command_status)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
