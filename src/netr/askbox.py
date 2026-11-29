"""Constrained natural-language planning over deterministic Netr metrics."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib import request

from . import db
from .metrics import calculate_metrics


OPERATIONS = {"summary", "visibility", "stock", "competitors", "coverage"}
MOVEMENT_DIRECTIONS = {"all", "gained", "lost"}
DATE_PATTERN = re.compile(r"\b20\d{2}-\d{2}-\d{2}\b")
COMPETITOR_RANK_PATTERN = re.compile(r"\b(biggest|top|main|leading)\s+competitors?\b", re.IGNORECASE)
ModelTransport = Callable[[str, Mapping[str, Any], Mapping[str, str], float], Mapping[str, Any]]


def competitor_ranking_requested(question: str) -> bool:
    return COMPETITOR_RANK_PATTERN.search(question) is not None


def _http_transport(
    url: str,
    payload: Mapping[str, Any],
    headers: Mapping[str, str],
    timeout: float,
) -> Mapping[str, Any]:
    encoded = json.dumps(payload).encode()
    api_request = request.Request(url, data=encoded, headers=dict(headers), method="POST")
    with request.urlopen(api_request, timeout=timeout) as response:
        return json.loads(response.read().decode())


def _options(connection: sqlite3.Connection) -> dict[str, list[str]]:
    return {
        "stores": [row[0] for row in connection.execute("SELECT store_id FROM stores ORDER BY store_id")],
        "keywords": [row[0] for row in connection.execute("SELECT keyword FROM keywords ORDER BY keyword")],
    }


def _rules_plan(question: str, options: Mapping[str, list[str]]) -> dict:
    lowered = question.casefold()
    if any(term in lowered for term in ("stock", "in stock", "out of stock", "availability")):
        operation = "stock"
    elif any(term in lowered for term in ("competitor", "brand gained", "brand lost", "movement")):
        operation = "competitors"
    elif any(term in lowered for term in ("coverage", "trust", "quality", "complete", "failed")):
        operation = "coverage"
    elif any(term in lowered for term in ("visibility", "visible", "organic", "sponsored", "trend")):
        operation = "visibility"
    else:
        operation = "summary"
    if any(term in lowered for term in ("gained", "gain", "rose", "increased", "increase")):
        direction = "gained"
    elif any(term in lowered for term in ("lost", "loss", "fell", "decreased", "decrease")):
        direction = "lost"
    else:
        direction = "all"
    dates = sorted(set(DATE_PATTERN.findall(question)))
    return {
        "operation": operation,
        "movement_direction": direction,
        "brand": "Peakfuel",
        "start_day": dates[0] if dates else None,
        "end_day": dates[-1] if dates else None,
        "store_ids": [value for value in options["stores"] if value.casefold() in lowered],
        "keywords": [value for value in options["keywords"] if value.casefold() in lowered],
        "planner": "rules",
        "model_provider": None,
        "model_id": None,
    }


def _extract_google_text(response: Mapping[str, Any]) -> str:
    for step in response.get("steps", []):
        if not isinstance(step, Mapping) or step.get("type") != "model_output":
            continue
        for block in step.get("content", []):
            if isinstance(block, Mapping) and block.get("type") == "text":
                return block["text"]
    raise ValueError("Gemini response contained no output text")


def _parse_json_object(text: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[-1].strip() == "```":
            text = "\n".join(lines[1:-1]).strip()
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError("model plan must be a JSON object")
    return value


def _model_plan(
    question: str,
    options: Mapping[str, list[str]],
    api_key: str,
    *,
    model: str,
    transport: ModelTransport,
) -> dict:
    nullable_string = {"anyOf": [{"type": "string"}, {"type": "null"}]}
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "operation": {"type": "string", "enum": sorted(OPERATIONS)},
            "movement_direction": {"type": "string", "enum": sorted(MOVEMENT_DIRECTIONS)},
            "start_day": nullable_string,
            "end_day": nullable_string,
            "store_ids": {"type": "array", "items": {"type": "string"}},
            "keywords": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["operation", "movement_direction", "start_day", "end_day", "store_ids", "keywords"],
    }
    prompt = (
        "Convert the analytics question into the requested JSON plan. Select only supplied operations, "
        "movement directions, stores, keywords, and literal dates. Never calculate metrics, write SQL, "
        "or invent filter values.\n"
        + json.dumps({"question": question, "allowed_filters": options}, sort_keys=True)
    )
    payload = {
        "model": model,
        "store": False,
        "input": prompt,
        "response_format": {
            "type": "text",
            "mime_type": "application/json",
            "schema": schema,
        },
    }
    response = transport(
        "https://generativelanguage.googleapis.com/v1beta/interactions",
        payload,
        {"x-goog-api-key": api_key, "Content-Type": "application/json"},
        30.0,
    )
    plan = _parse_json_object(_extract_google_text(response))
    plan["brand"] = "Peakfuel"
    plan["planner"] = "model"
    plan["model_provider"] = "google_gemini"
    plan["model_id"] = model
    return plan


def _validate_plan(plan: Mapping[str, Any], options: Mapping[str, list[str]]) -> dict:
    operation = plan.get("operation")
    if operation not in OPERATIONS:
        raise ValueError("unsupported analytics operation")
    direction = plan.get("movement_direction", "all")
    if direction not in MOVEMENT_DIRECTIONS:
        raise ValueError("unsupported competitor movement direction")
    stores = list(plan.get("store_ids") or [])
    keywords = list(plan.get("keywords") or [])
    if any(value not in options["stores"] for value in stores):
        raise ValueError("unknown store filter")
    if any(value not in options["keywords"] for value in keywords):
        raise ValueError("unknown keyword filter")
    for field in ("start_day", "end_day"):
        value = plan.get(field)
        if value is not None and not DATE_PATTERN.fullmatch(value):
            raise ValueError(f"invalid {field}")
    if plan.get("start_day") and plan.get("end_day") and plan["start_day"] > plan["end_day"]:
        raise ValueError("start_day must not be after end_day")
    return {
        "operation": operation,
        "movement_direction": direction,
        "brand": "Peakfuel",
        "start_day": plan.get("start_day"),
        "end_day": plan.get("end_day"),
        "store_ids": stores,
        "keywords": keywords,
        "planner": plan.get("planner", "rules"),
        "model_provider": plan.get("model_provider"),
        "model_id": plan.get("model_id"),
    }


def plan_question(
    connection: sqlite3.Connection,
    question: str,
    *,
    google_api_key: str | None = None,
    model: str | None = None,
    transport: ModelTransport = _http_transport,
) -> dict:
    question = question.strip()
    if not question:
        raise ValueError("question must not be empty")
    if len(question) > 500:
        raise ValueError("question must be 500 characters or fewer")
    options = _options(connection)
    key = os.environ.get("GOOGLE_API_KEY", "") if google_api_key is None else google_api_key
    if key:
        try:
            return _validate_plan(
                _model_plan(
                    question,
                    options,
                    key,
                    model=model or os.environ.get("GOOGLE_MODEL", "gemini-3.8-flash"),
                    transport=transport,
                ),
                options,
            )
        except Exception:
            fallback = _rules_plan(question, options)
            fallback["planner"] = "rules_fallback"
            return _validate_plan(fallback, options)
    return _validate_plan(_rules_plan(question, options), options)


def _answer_text(operation: str, direction: str, metrics: Mapping[str, Any], question: str) -> str:
    visibility = metrics["visibility"]
    trend = metrics["trend"]
    stock = metrics["stock"]
    coverage = metrics["coverage"]
    if not coverage["trusted_scopes"]:
        return "No trusted measurements match this question. The evidence below shows the requested scope and coverage."
    if operation == "stock":
        value = stock["availability_pct"]
        if value is None:
            return "No trusted Peakfuel first-screen listings match this question, so stock availability is not available."
        return f"Peakfuel stock availability is {value:.1f}% across {stock['observed_brand_listings']} trusted first-screen listings."
    if operation == "competitors":
        if competitor_ranking_requested(question):
            ranked = sorted(
                (item for item in metrics["competitors"] if item["latest_visibility_pct"] is not None),
                key=lambda item: (-item["latest_visibility_pct"], item["brand"]),
            )[:3]
            if not ranked:
                return "No trusted latest-day competitor visibility matches this question."
            names = ", ".join(f"{item['brand']} {item['latest_visibility_pct']:.1f}%" for item in ranked)
            return f"By latest first-screen visibility, the biggest competitors are {names}."
        movers = [item for item in metrics["competitors"] if item["change_pp"] is not None]
        if direction == "gained":
            movers = [item for item in movers if item["change_pp"] > 0]
        elif direction == "lost":
            movers = sorted(
                (item for item in movers if item["change_pp"] < 0),
                key=lambda item: (item["change_pp"], item["brand"]),
            )
        movers = movers[:3]
        if not movers:
            if direction == "gained":
                return "No competitors gained visibility in the trusted comparison."
            if direction == "lost":
                return "No competitors lost visibility in the trusted comparison."
            return "There is not enough trusted data to compare competitor movement."
        summary = ", ".join(f"{item['brand']} {item['change_pp']:+.1f} points" for item in movers)
        if direction == "gained":
            return f"Competitors that gained visibility are {summary}."
        if direction == "lost":
            return f"Competitors that lost visibility are {summary}."
        return f"The leading competitor movements are {summary}."
    if operation == "coverage":
        return f"Trusted coverage is {coverage['coverage_pct']:.1f}% ({coverage['trusted_scopes']} of {coverage['requested_scopes']} requested scopes)."
    if operation == "visibility":
        latest = trend["latest_visibility_pct"]
        change = trend["change_pp"]
        latest_text = "not available" if latest is None else f"{latest:.1f}%"
        change_text = "not comparable" if change is None else f"{change:+.1f} points"
        return f"Peakfuel latest first-screen visibility is {latest_text}; daily movement is {change_text}."
    visibility_text = "not available" if visibility["overall_pct"] is None else f"{visibility['overall_pct']:.1f}%"
    stock_text = "not available" if stock["availability_pct"] is None else f"{stock['availability_pct']:.1f}%"
    return f"Peakfuel visibility is {visibility_text}, stock availability is {stock_text}, and trusted coverage is {coverage['coverage_pct']:.1f}%."


def answer_question(
    connection: sqlite3.Connection,
    question: str,
    *,
    on_plan: Callable[[dict], None] | None = None,
    on_metrics: Callable[[], None] | None = None,
    **planner_options,
) -> dict:
    plan = plan_question(connection, question, **planner_options)
    if on_plan is not None:
        on_plan(plan)
    metrics = calculate_metrics(
        connection,
        brand=plan["brand"],
        start_day=plan["start_day"],
        end_day=plan["end_day"],
        store_ids=plan["store_ids"],
        keywords=plan["keywords"],
    )
    if on_metrics is not None:
        on_metrics()
    competitor_values = metrics["competitors"]
    if plan["operation"] == "competitors" and competitor_ranking_requested(question):
        competitor_values = sorted(
            competitor_values,
            key=lambda item: (-(item["latest_visibility_pct"] or 0), item["brand"]),
        )
    supporting = {
        "visibility": metrics["visibility"],
        "stock": metrics["stock"],
        "trend": metrics["trend"],
        "competitors": competitor_values[:5],
    }
    configuration = (
        "Deterministic planner active. Set GOOGLE_API_KEY to enable Gemini planning."
    )
    if plan["planner"] == "model":
        configuration = (
            f"Google Gemini model planning enabled with {plan['model_id']}; "
            "calculations remain deterministic."
        )
    elif plan["planner"] == "rules_fallback":
        configuration = "Google Gemini planning was unavailable or invalid; deterministic fallback used."
    return {
        "answer": _answer_text(plan["operation"], plan["movement_direction"], metrics, question),
        "evidence": {
            "operation": plan["operation"],
            "planner": plan["planner"],
            "model": {"provider": plan["model_provider"], "id": plan["model_id"]},
            "date_range": {"start": plan["start_day"], "end": plan["end_day"]},
            "filters": {
                "brand": plan["brand"],
                "store_ids": plan["store_ids"],
                "keywords": plan["keywords"],
                "movement_direction": plan["movement_direction"],
            },
            "metric_definition": metrics["visibility"]["definition"],
            "coverage": metrics["coverage"],
            "supporting_values": supporting,
            "configuration": configuration,
        },
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question")
    parser.add_argument("--db", type=Path, default=Path("data/quickshelf.db"))
    args = parser.parse_args(argv)
    connection = db.connect(args.db)
    try:
        db.init_schema(connection)
        print(json.dumps(answer_question(connection, args.question), indent=2, sort_keys=True))
    finally:
        connection.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
