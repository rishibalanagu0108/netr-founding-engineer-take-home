"""Direct HTTP client for the supplied QuickShelf API."""

from __future__ import annotations

import dataclasses
import json
import time
from typing import Any, Callable, Mapping
from urllib import error, parse, request


DEFAULT_BASE_URL = "http://127.0.0.1:8765"


class QuickShelfError(RuntimeError):
    pass


class QuickShelfHTTPError(QuickShelfError):
    def __init__(self, status: int, message: str, retry_after: float | None = None) -> None:
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.retry_after = retry_after


class QuickShelfShapeError(QuickShelfError):
    pass


@dataclasses.dataclass(frozen=True)
class HTTPResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes


Transport = Callable[[str, float], HTTPResponse]
Sleep = Callable[[float], None]
Clock = Callable[[], float]


def _transport(url: str, timeout: float) -> HTTPResponse:
    try:
        with request.urlopen(url, timeout=timeout) as response:
            return HTTPResponse(
                response.status,
                {key.lower(): value for key, value in response.headers.items()},
                response.read(),
            )
    except error.HTTPError as exc:
        return HTTPResponse(
            exc.code,
            {key.lower(): value for key, value in exc.headers.items()},
            exc.read(),
        )
    except (error.URLError, TimeoutError) as exc:
        reason = exc.reason if isinstance(exc, error.URLError) else exc
        raise QuickShelfHTTPError(0, str(reason)) from exc


class QuickShelfClient:
    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        *,
        timeout: float = 5.0,
        transport: Transport = _transport,
        max_attempts: int = 4,
        backoff_base: float = 0.5,
        min_interval: float = 0.2,
        sleep: Sleep = time.sleep,
        clock: Clock = time.monotonic,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.transport = transport
        self.max_attempts = max_attempts
        self.backoff_base = backoff_base
        self.min_interval = min_interval
        self.sleep = sleep
        self.clock = clock
        self.last_request_at: float | None = None

    def _request(self, url: str) -> HTTPResponse:
        if self.last_request_at is not None:
            remaining = self.min_interval - (self.clock() - self.last_request_at)
            if remaining > 0:
                self.sleep(remaining)
        response = self.transport(url, self.timeout)
        self.last_request_at = self.clock()
        return response

    def get_json(self, path: str, params: Mapping[str, Any] | None = None) -> Any:
        url = self.base_url + "/" + path.lstrip("/")
        if params:
            url += "?" + parse.urlencode(params)
        response = None
        for attempt in range(self.max_attempts):
            try:
                response = self._request(url)
                if response.status == 200:
                    break
                retry_after = response.headers.get("retry-after")
                error_response = QuickShelfHTTPError(
                    response.status,
                    f"request failed for {path}",
                    float(retry_after) if retry_after else None,
                )
            except QuickShelfHTTPError as exc:
                error_response = exc
            if error_response.status not in {0, 429, 500, 502} or attempt + 1 == self.max_attempts:
                raise error_response
            delay = (
                error_response.retry_after
                if error_response.retry_after is not None
                else self.backoff_base * (2**attempt)
            )
            self.sleep(delay)
        assert response is not None
        try:
            return json.loads(response.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise QuickShelfShapeError(f"non-JSON response from {path}") from exc

    def discover(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        stores = self.get_json("/v1/stores").get("stores")
        keywords = self.get_json("/v1/keywords").get("keywords")
        if not isinstance(stores, list) or not isinstance(keywords, list):
            raise QuickShelfShapeError("discovery response is missing stores or keywords")
        return stores, keywords

    def fetch_search(self, job: Mapping[str, Any]) -> dict[str, Any]:
        required = {"store_id", "keyword", "day", "page", "total", "has_next", "results"}
        for attempt in range(self.max_attempts):
            payload = self.get_json(
                "/v1/search",
                {
                    "store": job["store_id"],
                    "keyword": job["keyword"],
                    "day": job["day"],
                    "page": job["page"],
                },
            )
            if isinstance(payload, dict) and required.issubset(payload):
                break
            if attempt + 1 == self.max_attempts:
                raise QuickShelfShapeError("search response is incomplete")
            self.sleep(self.backoff_base * (2**attempt))
        if not isinstance(payload["results"], list):
            raise QuickShelfShapeError("search results must be a list")
        for field in ("keyword", "day", "page"):
            if payload[field] != job[field]:
                raise QuickShelfShapeError(f"search response has the wrong {field}")
        return payload
