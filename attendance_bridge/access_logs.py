"""A bounded historical-log reader; no general API or mutation interface."""

from dataclasses import dataclass
from datetime import datetime, timezone
import http.client
import json
import math
import re
import ssl
from urllib import error, parse, request


class ReadError(Exception):
    """Only fixed, non-sensitive codes may cross the diagnostic boundary."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


class CollectionError(ReadError):
    def __init__(self, code, summary):
        super().__init__(code)
        self.summary = summary


def parse_time(value):
    """Require an explicit offset, whole seconds or at most millisecond precision."""
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?(?:Z|[+-]\d{2}:\d{2})", value
    ):
        raise ReadError("invalid_timestamp")
    if not value.endswith("Z") and (int(value[-5:-3]) > 23 or int(value[-2:]) > 59):
        raise ReadError("invalid_timestamp")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise ReadError("invalid_timestamp") from None


@dataclass(frozen=True)
class Window:
    start: datetime
    end: datetime

    def __post_init__(self):
        if (self.start.tzinfo is None or self.end.tzinfo is None
                or self.start.microsecond or self.end.microsecond
                or not 0 <= self.start.timestamp() < self.end.timestamp()):
            raise ReadError("invalid_window")


@dataclass(frozen=True)
class Event:
    console_id: str
    event_id: str
    occurred_at: datetime
    direction: str = "unknown"


@dataclass(frozen=True)
class Batch:
    events: tuple[Event, ...]
    summary: dict


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class AccessLogReader:
    """Only POST /api/v1/developer/system/logs (a read-only search)."""

    def __init__(self, base_url, token, *, ca_file=None, timeout=30):
        try:
            url = parse.urlsplit(base_url)
            valid = (url.scheme == "https" and url.hostname and url.port != 0
                     and not url.username and not url.password
                     and url.path in ("", "/") and not url.query and not url.fragment)
        except ValueError:
            valid = False
        if not valid:
            raise ReadError("invalid_base_url")
        if not isinstance(token, str) or not token or any(not 33 <= ord(c) <= 126 for c in token):
            raise ReadError("invalid_token")
        if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ReadError("invalid_timeout")
        context = ssl.create_default_context()
        if ca_file:
            context.load_verify_locations(cafile=ca_file)
        # Default ProxyHandler honors inherited proxy configuration and CA trust.
        self._opener = request.build_opener(request.HTTPSHandler(context=context), NoRedirect())
        self._endpoint = base_url.rstrip("/") + "/api/v1/developer/system/logs"
        self._token = token
        self._timeout = timeout

    def fetch_page(self, window, page_num, page_size):
        url = self._endpoint + "?" + parse.urlencode({"page_num": page_num, "page_size": page_size})
        body = json.dumps({"topic": "door_openings", "since": int(window.start.timestamp()),
                           "until": int(window.end.timestamp())}).encode()
        req = request.Request(url, data=body, method="POST", headers={
            "Authorization": "Bearer " + self._token,
            "Content-Type": "application/json", "Accept": "application/json",
        })
        try:
            with self._opener.open(req, timeout=self._timeout) as response:
                raw = response.read(8 * 1024 * 1024 + 1)
                if len(raw) > 8 * 1024 * 1024:
                    raise ReadError("response_too_large")
                return json.loads(raw)
        except error.HTTPError as exc:
            status = exc.code
            exc.close()
            code = {401: "unauthenticated", 403: "forbidden", 429: "rate_limited"}.get(status, "http_error")
            raise ReadError(code) from None
        except (error.URLError, OSError, TimeoutError, http.client.HTTPException):
            raise ReadError("transport_error") from None
        except (ValueError, UnicodeError, RecursionError):
            raise ReadError("invalid_json") from None


def _integer(value, minimum):
    return type(value) is int and value >= minimum


def _event(hit, console_id, window):
    if not isinstance(hit, dict):
        raise ReadError("invalid_event")
    event_id = hit.get("_id")
    if (not isinstance(event_id, str) or not event_id.strip() or len(event_id) > 1024
            or any(ord(c) < 32 or ord(c) == 127 for c in event_id)):
        raise ReadError("invalid_event_id")
    occurred = parse_time(hit.get("@timestamp"))
    # Inclusive bounds avoid silently discarding a controller's end-boundary event.
    if not window.start <= occurred <= window.end:
        raise ReadError("event_outside_window")
    source = hit.get("_source")
    if not isinstance(source, dict) or not isinstance(source.get("event"), dict):
        raise ReadError("invalid_event_source")
    published = source["event"].get("published")
    if published is not None:
        if not _integer(published, 0) or abs(published - round(occurred.timestamp() * 1000)) > 1:
            raise ReadError("invalid_published_milliseconds")
    return Event(console_id, event_id, occurred), source


def collect(reader, console_id, window, *, page_size=100, max_pages=1000, max_records=100000):
    """Return a batch only after all pages validate; failure exposes counts only.

    No persistence or checkpoint is created. Retry/restart replays the same window.
    A stable total is required; this does not prove snapshot isolation at the source.
    """
    if not isinstance(console_id, str) or not console_id.strip():
        raise ReadError("invalid_console_id")
    if not all(_integer(v, 1) for v in (page_size, max_pages, max_records)) or page_size > 1000:
        raise ReadError("invalid_limits")
    summary = {"complete": False, "pages_completed": 0, "records_validated": 0,
               "unique_events": 0, "duplicates": 0, "expected_records": None,
               "actor_id_present": 0, "result_present": 0, "authentication_present": 0,
               "door_id_present": 0, "reader_id_present": 0, "direction_unknown": 0}
    events = {}
    signatures = set()
    total = None
    for page in range(1, max_pages + 1):
        try:
            response = reader.fetch_page(window, page, page_size)
            if not isinstance(response, dict) or response.get("code") != "SUCCESS":
                raise ReadError("api_refusal")
            pagination = response.get("pagination")
            data = response.get("data")
            if not isinstance(pagination, dict) or not isinstance(data, dict) or not isinstance(data.get("hits"), list):
                raise ReadError("invalid_page_schema")
            count = pagination.get("total")
            size = pagination.get("page_size")
            number = pagination.get("page_num")
            if (not _integer(count, 0) or not _integer(size, 1) or size != page_size
                    or not _integer(number, 1) or number != page):
                raise ReadError("invalid_pagination")
            if count > max_records or (count + size - 1) // size > max_pages:
                raise ReadError("collection_limit")
            if total is not None and total != count:
                raise ReadError("total_changed")
            total = count
            summary["expected_records"] = total
            hits = data["hits"]
            if len(hits) != min(size, max(0, total - (page - 1) * size)):
                raise ReadError("incomplete_page")
            validated = [_event(hit, console_id, window) for hit in hits]
            signature = tuple((event.event_id, event.occurred_at) for event, _ in validated)
            if signature and signature in signatures:
                raise ReadError("repeated_page")
            signatures.add(signature)
            pending = {}
            counters = {k: 0 for k in ("duplicates", "actor_id_present", "result_present",
                                      "authentication_present", "door_id_present", "reader_id_present")}
            for event, source in validated:
                key = (event.console_id, event.event_id)
                previous = pending.get(key, events.get(key))
                if previous is not None:
                    if previous != event:
                        raise ReadError("conflicting_duplicate")
                    counters["duplicates"] += 1
                pending[key] = event
                actor = source.get("actor")
                auth = source.get("authentication")
                targets = source.get("target", [])
                if not isinstance(targets, list) or not all(isinstance(t, dict) for t in targets):
                    raise ReadError("invalid_targets")
                counters["actor_id_present"] += int(isinstance(actor, dict) and bool(actor.get("id")))
                counters["result_present"] += int(bool(source["event"].get("result")))
                counters["authentication_present"] += int(isinstance(auth, dict) and bool(auth.get("credential_provider")))
                for kind in ("door", "reader"):
                    counters[kind + "_id_present"] += int(any(t.get("type") == kind and bool(t.get("id")) for t in targets))
            events.update(pending)
            for key, value in counters.items():
                summary[key] += value
            summary["pages_completed"] += 1
            summary["records_validated"] += len(hits)
            summary["unique_events"] = len(events)
            summary["direction_unknown"] = len(events)
            if summary["records_validated"] == total:
                summary["complete"] = True
                return Batch(tuple(events.values()), summary)
        except ReadError as exc:
            summary.update(error=exc.code, failed_page=page)
            raise CollectionError(exc.code, summary) from None
    raise CollectionError("collection_limit", {**summary, "error": "collection_limit", "failed_page": max_pages + 1})
