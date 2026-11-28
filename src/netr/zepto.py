"""Finite, direct-HTTP Zepto search collector for the Part 1 assignment.

The web API is private and changes without notice.  This module therefore keeps
request construction and response normalisation isolated, saves evidence, and
fails explicitly when Zepto returns a WAF challenge instead of search data.
"""

from __future__ import annotations

import argparse
import csv
import dataclasses
import datetime as dt
import email.utils
import hashlib
import json
import os
import random
import re
import shlex
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence
from urllib import error, parse, request


BASE_URL = "https://bff-gateway.zepto.com/"
APP_VERSION = "18.2.11"
SEARCH_GET_PATH = "search-federator-service/api/v1/search"
SEARCH_POST_PATH = "user-search-service/api/v3/search"
AUTOCOMPLETE_PATH = "api/v1/maps/place/autocomplete/"
PLACE_DETAILS_PATH = "api/v1/maps/place/details/"
SERVICEABILITY_PATH = "serviceability-service/api/v1/serviceability"

LOCATIONS: tuple[tuple[str, str], ...] = (
    ("Koramangala 5th Block, 560095", "Koramangala 5th Block, Bengaluru 560095"),
    ("Whitefield (ITPL Main Road), 560066", "ITPL Main Road, Whitefield, Bengaluru 560066"),
    ("Yelahanka New Town, 560064", "Yelahanka New Town, Bengaluru 560064"),
)

KEYWORDS: tuple[str, ...] = (
    "protein bar",
    "peanut butter",
    "greek yogurt",
    "cold coffee",
    "energy drink",
    "dark chocolate",
    "muesli",
    "ice cream",
    "chips",
    "paneer",
)

CSV_COLUMNS: tuple[str, ...] = (
    "locality",
    "keyword",
    "position",
    "product",
    "brand",
    "sponsored (yes/no)",
    "price",
    "in stock",
    "units available (if you can find them)",
    "store_id",
    "crawled_at",
)

SENSITIVE_KEY = re.compile(
    r"(^|_)(authorization|cookie|token|secret|password|session(_?id)?|device(_?id)?)(_|$)",
    re.IGNORECASE,
)
SENSITIVE_KEY_FRAGMENTS = (
    "authorization",
    "cookie",
    "deviceid",
    "password",
    "secret",
    "sessionid",
    "token",
)

SESSION_HEADER_ALLOWLIST = frozenset(
    {
        "accept",
        "accept-language",
        "app_sub_platform",
        "appversion",
        "app_version",
        "auth_from_cookie",
        "auth_revamp_flow",
        "compatible-components",
        "compatible_components",
        "cookie",
        "deviceid",
        "device_id",
        "marketplace_type",
        "origin",
        "platform",
        "priority",
        "referer",
        "request-signature",
        "request_id",
        "requestid",
        "sec-ch-ua",
        "sec-ch-ua-mobile",
        "sec-ch-ua-platform",
        "sec-fetch-dest",
        "sec-fetch-mode",
        "sec-fetch-site",
        "sessionid",
        "session_id",
        "source",
        "store_etas",
        "store_id",
        "store_ids",
        "storeid",
        "tenant",
        "user-agent",
        "x-csrf-secret",
        "x-timezone",
        "x-widget-id",
        "x-without-bearer",
        "x-xsrf-token",
    }
)


class ZeptoError(RuntimeError):
    """Base error for a collection failure."""


class ZeptoHTTPError(ZeptoError):
    """An exhausted or non-retryable HTTP failure."""

    def __init__(self, status: int, message: str, body: bytes = b"") -> None:
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.body = body


class ZeptoWAFChallenge(ZeptoHTTPError):
    """Zepto returned its AWS WAF browser challenge instead of JSON."""


class ResponseShapeError(ZeptoError):
    """A successful response did not contain the expected evidence."""


@dataclasses.dataclass(frozen=True)
class HTTPResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes


@dataclasses.dataclass(frozen=True)
class RetryPolicy:
    attempts: int = 4
    base_delay: float = 1.0
    max_delay: float = 15.0
    retry_statuses: frozenset[int] = frozenset({429, 500, 502, 503, 504})


@dataclasses.dataclass(frozen=True)
class StoreContext:
    locality: str
    latitude: float
    longitude: float
    store_id: str
    headers: Mapping[str, str]


@dataclasses.dataclass(frozen=True)
class ProductRow:
    locality: str
    keyword: str
    position: int
    product: str
    brand: str
    sponsored: str
    price: str
    in_stock: str
    units_available: str
    store_id: str
    crawled_at: str

    def as_csv_row(self) -> dict[str, Any]:
        return dict(zip(CSV_COLUMNS, dataclasses.astuple(self)))


Transport = Callable[[str, str, Mapping[str, str], bytes | None, float], HTTPResponse]


def _urllib_transport(
    method: str,
    url: str,
    headers: Mapping[str, str],
    body: bytes | None,
    timeout: float,
) -> HTTPResponse:
    req = request.Request(url, data=body, headers=dict(headers), method=method)
    try:
        with request.urlopen(req, timeout=timeout) as response:
            return HTTPResponse(
                status=response.status,
                headers={key.lower(): value for key, value in response.headers.items()},
                body=response.read(),
            )
    except error.HTTPError as exc:
        return HTTPResponse(
            status=exc.code,
            headers={key.lower(): value for key, value in exc.headers.items()},
            body=exc.read(),
        )
    except (error.URLError, TimeoutError) as exc:
        raise ZeptoHTTPError(0, str(exc.reason if isinstance(exc, error.URLError) else exc)) from exc


class ZeptoClient:
    """Small client for the endpoints currently used by Zepto's web app."""

    def __init__(
        self,
        *,
        cookie: str = "",
        base_url: str = BASE_URL,
        app_version: str = APP_VERSION,
        timeout: float = 20.0,
        retry: RetryPolicy = RetryPolicy(),
        transport: Transport = _urllib_transport,
        sleeper: Callable[[float], None] = time.sleep,
        random_value: Callable[[], float] = random.random,
        device_id: str | None = None,
        session_id: str | None = None,
        browser_headers: Mapping[str, str] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/") + "/"
        self.timeout = timeout
        self.retry = retry
        self.transport = transport
        self.sleeper = sleeper
        self.random_value = random_value
        self.device_id = device_id or str(uuid.uuid4())
        self.session_id = session_id or str(uuid.uuid4())
        self.default_headers = {
            "accept": "application/json, text/plain, */*",
            "accept-language": "en-US,en;q=0.9",
            "appversion": app_version,
            "app_version": app_version,
            "platform": "WEB",
            "source": "DIRECT",
            "tenant": "zepto",
            "deviceid": self.device_id,
            "device_id": self.device_id,
            "sessionid": self.session_id,
            "session_id": self.session_id,
            "origin": "https://www.zepto.com",
            "referer": "https://www.zepto.com/",
            "user-agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "x-without-bearer": "true",
        }
        if cookie:
            self.default_headers["cookie"] = cookie
        for key, value in (browser_headers or {}).items():
            key = key.lower()
            if key in SESSION_HEADER_ALLOWLIST and key != "cookie":
                self.default_headers[key] = value

    def request_json(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        payload: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        accepted_statuses: frozenset[int] = frozenset({200}),
    ) -> tuple[Any, HTTPResponse]:
        query = parse.urlencode(
            [(key, value) for key, value in (params or {}).items() if value is not None],
            doseq=True,
        )
        url = parse.urljoin(self.base_url, path.lstrip("/"))
        if query:
            url += ("&" if "?" in url else "?") + query
        merged_headers = dict(self.default_headers)
        merged_headers.update(headers or {})
        body = None
        if payload is not None:
            body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            merged_headers["content-type"] = "application/json"

        last: HTTPResponse | None = None
        for attempt in range(1, self.retry.attempts + 1):
            try:
                response = self.transport(method, url, merged_headers, body, self.timeout)
            except ZeptoHTTPError:
                if attempt == self.retry.attempts:
                    raise
                self.sleeper(self._retry_delay(attempt, {}))
                continue
            last = response
            if self._is_waf_challenge(response):
                raise ZeptoWAFChallenge(
                    response.status,
                    "AWS WAF challenge received; supply a valid Zepto browser session locally",
                    response.body,
                )
            if response.status in accepted_statuses:
                try:
                    return json.loads(response.body.decode("utf-8")), response
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise ResponseShapeError(
                        f"Zepto returned non-JSON data for {path}: {response.body[:120]!r}"
                    ) from exc
            if response.status not in self.retry.retry_statuses or attempt == self.retry.attempts:
                raise ZeptoHTTPError(response.status, f"request failed for {path}", response.body)
            self.sleeper(self._retry_delay(attempt, response.headers))

        assert last is not None  # The retry policy always has at least one attempt.
        raise ZeptoHTTPError(last.status, f"request failed for {path}", last.body)

    def _retry_delay(self, attempt: int, headers: Mapping[str, str]) -> float:
        retry_after = _parse_retry_after(headers.get("retry-after", ""))
        if retry_after is not None:
            return min(retry_after, self.retry.max_delay)
        exponential = min(self.retry.base_delay * (2 ** (attempt - 1)), self.retry.max_delay)
        return min(exponential + (self.random_value() * 0.25), self.retry.max_delay)

    @staticmethod
    def _is_waf_challenge(response: HTTPResponse) -> bool:
        headers = {key.lower(): value for key, value in response.headers.items()}
        return (
            headers.get("x-amzn-waf-action", "").lower() == "challenge"
            or b"aws-waf-token" in response.body.lower()
        )

    def resolve_location(self, locality: str, query: str) -> tuple[StoreContext, dict[str, Any]]:
        autocomplete, _ = self.request_json(
            "GET", AUTOCOMPLETE_PATH, params={"place_name": query}
        )
        place_id = _find_first_value(autocomplete, {"place_id", "placeId"})
        if not place_id:
            raise ResponseShapeError(f"no Zepto location match for {query!r}")

        details, _ = self.request_json(
            "GET", PLACE_DETAILS_PATH, params={"place_id": place_id}
        )
        latitude = _number(_find_first_value(details, {"lat", "latitude"}))
        longitude = _number(_find_first_value(details, {"lng", "lon", "longitude"}))
        if latitude is None or longitude is None:
            raise ResponseShapeError(f"Zepto place details contained no coordinates for {query!r}")

        serviceability, _ = self.request_json(
            "GET",
            SERVICEABILITY_PATH,
            params={"lat": latitude, "long": longitude, "includeAddressDetails": "true"},
        )
        serviceable = _find_first_value(serviceability, {"serviceable", "isServiceable"})
        if serviceable is False:
            raise ResponseShapeError(f"Zepto reports {query!r} as unserviceable")
        store_headers = _store_headers(serviceability)
        store_id = store_headers.get("storeId", "")
        if not store_id:
            raise ResponseShapeError(f"Zepto serviceability response contained no store id for {query!r}")
        evidence = {
            "autocomplete": autocomplete,
            "place_details": details,
            "serviceability": serviceability,
        }
        return (
            StoreContext(locality, latitude, longitude, store_id, store_headers),
            evidence,
        )

    def search_page(
        self,
        context: StoreContext,
        keyword: str,
        page_number: int,
    ) -> tuple[Any, HTTPResponse]:
        # This is the mode sent by Zepto's web search page.  Despite its name,
        # TYPED currently returns suggestion widgets without the product grid.
        params = {"query": keyword, "mode": "AUTOSUGGEST", "pageNumber": page_number}
        try:
            return self.request_json(
                "GET",
                SEARCH_GET_PATH,
                params=params,
                headers=context.headers,
            )
        except ZeptoHTTPError as exc:
            if exc.status != 400:
                raise
        return self.request_json(
            "POST",
            SEARCH_POST_PATH,
            payload=params,
            headers=context.headers,
        )


def _parse_retry_after(value: str) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            target = email.utils.parsedate_to_datetime(value)
            if target.tzinfo is None:
                target = target.replace(tzinfo=dt.timezone.utc)
            return max(0.0, (target - dt.datetime.now(dt.timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


def _walk(value: Any) -> Iterable[Any]:
    yield value
    if isinstance(value, Mapping):
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for child in value:
            yield from _walk(child)


def _find_first_value(value: Any, keys: set[str]) -> Any:
    lowered = {key.lower() for key in keys}
    for node in _walk(value):
        if isinstance(node, Mapping):
            for key, child in node.items():
                if str(key).lower() in lowered and child not in (None, "", [], {}):
                    return child
    return None


def _value_from(mapping: Mapping[str, Any], aliases: Sequence[str]) -> Any:
    by_lower = {str(key).lower(): value for key, value in mapping.items()}
    for alias in aliases:
        value = by_lower.get(alias.lower())
        if value not in (None, "", [], {}):
            return value
    return None


def _child_mapping(mapping: Mapping[str, Any], *keys: str) -> Mapping[str, Any]:
    value = _value_from(mapping, keys)
    return value if isinstance(value, Mapping) else {}


def _product_id(mapping: Mapping[str, Any]) -> Any:
    return _value_from(mapping, PRODUCT_ID_KEYS) or _value_from(
        _child_mapping(mapping, "productVariant", "product_variant"), ("id",)
    )


def _product_name(mapping: Mapping[str, Any]) -> Any:
    return _value_from(mapping, PRODUCT_NAME_KEYS) or _value_from(
        _child_mapping(mapping, "product"), ("name", "title")
    )


def _product_brand(mapping: Mapping[str, Any]) -> Any:
    value = _value_from(mapping, BRAND_KEYS)
    if value is None:
        value = _value_from(_child_mapping(mapping, "product"), BRAND_KEYS)
    if isinstance(value, Mapping):
        value = _value_from(value, ("name", "title"))
    return value


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        match = re.search(r"-?\d+(?:\.\d+)?", value.replace(",", ""))
        if match:
            return float(match.group())
    return None


def _boolean(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalised = value.strip().lower()
        if normalised in {"true", "yes", "y", "1", "in_stock", "available"}:
            return True
        if normalised in {"false", "no", "n", "0", "out_of_stock", "unavailable"}:
            return False
    return None


def _store_headers(response: Any) -> dict[str, str]:
    store_ids: list[str] = []
    etas: Any = None
    serviceability: Any = None
    for node in _walk(response):
        if not isinstance(node, Mapping):
            continue
        for key, value in node.items():
            folded = str(key).replace("_", "").lower()
            if folded in {"storeid", "storeids"}:
                values = value if isinstance(value, list) else [value]
                for item in values:
                    if isinstance(item, Mapping):
                        item = _value_from(item, ("storeId", "id"))
                    if item and str(item) not in store_ids:
                        store_ids.append(str(item))
            elif folded in {"storeetas", "storeeta"} and etas is None:
                etas = value
            elif folded == "storeserviceability" and serviceability is None:
                serviceability = value
    if not store_ids:
        return {}
    joined = ",".join(store_ids)
    headers = {
        "storeId": store_ids[0],
        "store_id": store_ids[0],
        "store_ids": joined,
    }
    if etas is not None:
        headers["store_etas"] = _header_value(etas)
    if serviceability is not None:
        headers["store_serviceability"] = _header_value(serviceability)
    return headers


def _header_value(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, separators=(",", ":"))


PRODUCT_ID_KEYS = (
    "productVariantId",
    "product_variant_id",
    "variantId",
    "skuId",
    "sku_id",
    "productId",
    "product_id",
)
PRODUCT_NAME_KEYS = ("name", "productName", "product_name", "title")
BRAND_KEYS = ("brand", "brandName", "brand_name")
PRICE_KEYS = (
    "discountedSellingPrice",
    "discounted_selling_price",
    "sellingPrice",
    "selling_price",
    "finalPrice",
    "final_price",
    "price",
)


def normalise_products(
    response: Any,
    *,
    locality: str,
    keyword: str,
    store_id: str,
    crawled_at: str,
    position_offset: int = 0,
) -> list[ProductRow]:
    """Extract product cards while preserving their first response order."""
    candidates: list[Mapping[str, Any]] = []
    for node in _walk(response):
        if not isinstance(node, Mapping):
            continue
        product_id = _product_id(node)
        name = _product_name(node)
        has_product_signal = _value_from(node, PRICE_KEYS) is not None or _value_from(
            node, ("inventory", "isOutOfStock", "isAvailable", "availability")
        ) is not None
        if product_id is not None and name is not None and has_product_signal:
            candidates.append(node)

    rows: list[ProductRow] = []
    seen: set[str] = set()
    for candidate in candidates:
        product_id = str(_product_id(candidate))
        if product_id in seen:
            continue
        seen.add(product_id)
        position_value = _number(
            _value_from(candidate, ("position", "rank", "searchPosition", "search_position"))
        )
        position = (
            int(position_value)
            if position_value and position_value > 0
            else position_offset + len(rows) + 1
        )
        product = str(_product_name(candidate) or "")
        brand_value = _product_brand(candidate)
        sponsored_value = _value_from(
            candidate,
            ("isSponsored", "is_sponsored", "sponsored", "isAd", "is_ad", "adType"),
        )
        sponsored = _boolean(sponsored_value)
        if sponsored is None and _value_from(candidate, ("uclId", "ucl_id")) is not None:
            sponsored = True
        if sponsored is None:
            tags = _value_from(candidate, ("tags", "productTags", "badges"))
            sponsored = "sponsor" in json.dumps(tags or "").lower()

        in_stock = _boolean(
            _value_from(candidate, ("inStock", "in_stock", "isAvailable", "available"))
        )
        out_of_stock = _boolean(
            _value_from(candidate, ("isOutOfStock", "outOfStock", "out_of_stock"))
        )
        units = _value_from(
            candidate,
            ("availableQuantity", "available_quantity", "availableUnits", "unitsAvailable", "quantity"),
        )
        inventory = _value_from(candidate, ("inventory", "stock"))
        if isinstance(inventory, Mapping):
            if units is None:
                units = _value_from(
                    inventory,
                    ("availableQuantity", "available_quantity", "availableUnits", "quantity"),
                )
            if in_stock is None:
                in_stock = _boolean(_value_from(inventory, ("inStock", "isAvailable", "available")))
        if in_stock is None and out_of_stock is not None:
            in_stock = not out_of_stock
        if in_stock is None and _number(units) is not None:
            in_stock = bool(_number(units))

        rows.append(
            ProductRow(
                locality=locality,
                keyword=keyword,
                position=position,
                product=product,
                brand=str(brand_value or ""),
                sponsored="yes" if sponsored else "no",
                price=_format_price(_value_from(candidate, PRICE_KEYS)),
                in_stock="yes" if in_stock is True else "no" if in_stock is False else "unknown",
                units_available=_format_units(units),
                store_id=store_id,
                crawled_at=crawled_at,
            )
        )
    return rows


def _format_price(value: Any) -> str:
    if isinstance(value, Mapping):
        value = _value_from(value, ("value", "amount", "price", "sellingPrice"))
    number = _number(value)
    if number is None:
        return ""
    # The web app divides API integer price fields by 100 before displaying INR.
    # Decimal numbers and explicit strings are left as already-formatted rupees.
    if isinstance(value, int):
        number /= 100
    return f"{number:.2f}"


def _format_units(value: Any) -> str:
    number = _number(value)
    if number is None:
        return ""
    return str(int(number)) if number.is_integer() else str(number)


def has_reached_end(response: Any, current_page: int, row_count: int) -> bool:
    explicit = _find_first_value(response, {"hasReachedEnd", "has_reached_end"})
    parsed = _boolean(explicit)
    if parsed is not None:
        return parsed
    total_pages = _number(_find_first_value(response, {"totalPages", "total_pages"}))
    if total_pages is not None:
        return current_page + 1 >= int(total_pages)
    return row_count == 0


def sanitise(value: Any) -> Any:
    """Remove credentials and session identifiers before saving evidence."""
    if isinstance(value, Mapping):
        clean: dict[str, Any] = {}
        for key, child in value.items():
            key_text = str(key)
            compact_key = re.sub(r"[^a-z0-9]", "", key_text.lower())
            sensitive = SENSITIVE_KEY.search(key_text) or any(
                fragment in compact_key for fragment in SENSITIVE_KEY_FRAGMENTS
            )
            clean[key_text] = "[REDACTED]" if sensitive else sanitise(child)
        return clean
    if isinstance(value, list):
        return [sanitise(item) for item in value]
    return value


def load_curl_session(path: Path) -> dict[str, str]:
    """Read selected headers from Chrome's ``Copy as cURL`` output.

    The command is parsed as text and is never executed.  Only headers needed to
    reproduce Zepto's browser session are retained.
    """
    command = path.read_text(encoding="utf-8")
    try:
        arguments = shlex.split(command, posix=True)
    except ValueError as exc:
        raise ValueError(f"could not parse browser request in {path}") from exc
    if not arguments or Path(arguments[0]).name != "curl":
        raise ValueError(f"{path} must contain one Chrome 'Copy as cURL' command")

    captured: dict[str, str] = {}
    index = 1
    while index < len(arguments):
        argument = arguments[index]
        header: str | None = None
        if argument in {"-H", "--header", "-b", "--cookie"}:
            index += 1
            if index >= len(arguments):
                raise ValueError(f"incomplete {argument} option in {path}")
            if argument in {"-b", "--cookie"}:
                captured["cookie"] = arguments[index]
            else:
                header = arguments[index]
        elif argument.startswith("--header="):
            header = argument.partition("=")[2]
        elif argument.startswith("--cookie="):
            captured["cookie"] = argument.partition("=")[2]
        if header and ":" in header:
            name, value = header.split(":", 1)
            name = name.strip().lower()
            if name in SESSION_HEADER_ALLOWLIST:
                captured[name] = value.strip()
        index += 1

    if not captured.get("cookie"):
        raise ValueError(
            f"{path} contains no Cookie header; copy a successful Zepto search API request"
        )
    return captured


def write_csv(path: Path, rows: Iterable[ProductRow]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow(row.as_csv_row())


def read_csv(path: Path) -> list[ProductRow]:
    if not path.exists():
        return []
    rows: list[ProductRow] = []
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            rows.append(
                ProductRow(
                    locality=row[CSV_COLUMNS[0]],
                    keyword=row[CSV_COLUMNS[1]],
                    position=int(row[CSV_COLUMNS[2]]),
                    product=row[CSV_COLUMNS[3]],
                    brand=row[CSV_COLUMNS[4]],
                    sponsored=row[CSV_COLUMNS[5]],
                    price=row[CSV_COLUMNS[6]],
                    in_stock=row[CSV_COLUMNS[7]],
                    units_available=row[CSV_COLUMNS[8]],
                    store_id=row[CSV_COLUMNS[9]],
                    crawled_at=row[CSV_COLUMNS[10]],
                )
            )
    return rows


def _save_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(sanitise(value), handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")


def _location_config(path: Path | None) -> dict[str, StoreContext]:
    if path is None:
        return {}
    with path.open(encoding="utf-8") as handle:
        content = json.load(handle)
    contexts: dict[str, StoreContext] = {}
    for locality, item in content.items():
        if not isinstance(item, Mapping):
            raise ValueError(f"location config for {locality!r} must be an object")
        store_id = str(item["store_id"])
        headers = {str(key): str(value) for key, value in item.get("headers", {}).items()}
        headers.setdefault("storeId", store_id)
        headers.setdefault("store_id", store_id)
        headers.setdefault("store_ids", store_id)
        contexts[locality] = StoreContext(
            locality=locality,
            latitude=float(item["latitude"]),
            longitude=float(item["longitude"]),
            store_id=store_id,
            headers=headers,
        )
    return contexts


def run_collection(
    client: ZeptoClient,
    *,
    output_dir: Path,
    location_config: Path | None = None,
    max_pages: int = 50,
    request_delay: float = 0.75,
    raw_sample_limit: int = 6,
    resume: bool = False,
) -> dict[str, Any]:
    configured = _location_config(location_config)
    csv_path = output_dir / "zepto_search_results.csv"
    rows = read_csv(csv_path) if resume else []
    completed_scopes = {(row.locality, row.keyword) for row in rows}
    failures: list[dict[str, Any]] = []
    samples_saved = min(
        len(list((output_dir / "raw").glob("*.json"))) if resume else 0,
        raw_sample_limit,
    )
    successful_scopes = len(completed_scopes)
    truncated_scopes = len(completed_scopes) if max_pages == 1 else 0

    for locality, location_query in LOCATIONS:
        missing_keywords = [
            keyword for keyword in KEYWORDS if (locality, keyword) not in completed_scopes
        ]
        if not missing_keywords:
            continue
        context = configured.get(locality)
        try:
            if context is None:
                context, location_evidence = client.resolve_location(locality, location_query)
                if samples_saved < raw_sample_limit:
                    _save_json(
                        output_dir / "raw" / f"location-{_slug(locality)}.json",
                        location_evidence,
                    )
                    samples_saved += 1
        except ZeptoError as exc:
            failures.append({"locality": locality, "keyword": "*", "error": str(exc)})
            continue

        for keyword in missing_keywords:
            scope_rows: list[ProductRow] = []
            try:
                reached_end = False
                for page_number in range(max_pages):
                    crawled_at = dt.datetime.now(dt.timezone.utc).isoformat()
                    response, _ = client.search_page(context, keyword, page_number)
                    page_rows = normalise_products(
                        response,
                        locality=locality,
                        keyword=keyword,
                        store_id=context.store_id,
                        crawled_at=crawled_at,
                        position_offset=len(scope_rows),
                    )
                    declared_page_count = _number(
                        _find_first_value(response, {"pageProductCount", "page_product_count"})
                    )
                    if declared_page_count and not page_rows:
                        raise ResponseShapeError(
                            "Zepto declared products but none could be normalized; "
                            "the response parser needs updating"
                        )
                    if page_number == 0 and samples_saved < raw_sample_limit:
                        _save_json(
                            output_dir
                            / "raw"
                            / f"search-{_slug(locality)}-{_slug(keyword)}-p0.json",
                            response,
                        )
                        samples_saved += 1
                    scope_rows.extend(page_rows)
                    if has_reached_end(response, page_number, len(page_rows)):
                        reached_end = True
                        break
                    if request_delay:
                        client.sleeper(request_delay)
                if not reached_end:
                    truncated_scopes += 1
                rows.extend(scope_rows)
                successful_scopes += 1
            except ZeptoError as exc:
                failures.append({"locality": locality, "keyword": keyword, "error": str(exc)})
            if request_delay:
                client.sleeper(request_delay)

    write_csv(csv_path, rows)
    summary = {
        "chosen_brand": "Yoga Bar",
        "expected_scopes": len(LOCATIONS) * len(KEYWORDS),
        "successful_scopes": successful_scopes,
        "failed_scopes": len(failures),
        "rows": len(rows),
        "raw_samples": samples_saved,
        "page_limit": max_pages,
        "truncated_scopes": truncated_scopes,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "failures": failures,
    }
    _save_json(output_dir / "run_summary.json", summary)
    return summary


def _slug(value: str) -> str:
    compact = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    digest = hashlib.sha1(value.encode("utf-8"), usedforsecurity=False).hexdigest()[:7]
    return f"{compact[:48]}-{digest}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("outputs/part1"))
    parser.add_argument(
        "--location-config",
        type=Path,
        help="optional local JSON with verified coordinates, store ids, and store headers",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=1,
        help="pages per locality-keyword scope (default: 1 to respect Zepto rate limits)",
    )
    parser.add_argument("--request-delay", type=float, default=0.75)
    parser.add_argument("--raw-samples", type=int, default=6)
    parser.add_argument("--timeout", type=float, default=20.0)
    parser.add_argument(
        "--session-curl",
        type=Path,
        help="local Chrome 'Copy as cURL' file; parsed but never executed",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="preserve completed CSV scopes and fetch only missing locality-keyword pairs",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    browser_headers = load_curl_session(args.session_curl) if args.session_curl else {}
    cookie = browser_headers.pop("cookie", os.environ.get("ZEPTO_COOKIE", ""))
    client = ZeptoClient(
        cookie=cookie,
        timeout=args.timeout,
        device_id=os.environ.get("ZEPTO_DEVICE_ID"),
        session_id=os.environ.get("ZEPTO_SESSION_ID"),
        browser_headers=browser_headers,
    )
    summary = run_collection(
        client,
        output_dir=args.output_dir,
        location_config=args.location_config,
        max_pages=args.max_pages,
        request_delay=args.request_delay,
        raw_sample_limit=args.raw_samples,
        resume=args.resume,
    )
    print(json.dumps(summary, indent=2))
    if summary["successful_scopes"] != summary["expected_scopes"]:
        print(
            "Collection is incomplete. Review outputs/part1/run_summary.json; "
            "if AWS WAF challenged the request, export a valid Zepto session into "
            "ZEPTO_COOKIE locally and rerun. Never commit that value.",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
