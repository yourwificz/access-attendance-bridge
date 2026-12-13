"""Synthetic fixtures only. No production controller or destination is contacted."""

from datetime import timedelta, timezone
from io import BytesIO, StringIO
import json
import os
import ssl
import subprocess
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

from attendance_bridge.access_logs import (
    AccessLogReader, CollectionError, ReadError, Window, collect, parse_time,
)
from attendance_bridge.__main__ import main
from attendance_bridge.normalization import from_access


START = "2026-10-25T00:00:00Z"
END = "2026-10-25T03:00:00Z"
WINDOW = Window(parse_time(START), parse_time(END))


def hit(identifier="synthetic-event-1", timestamp="2026-10-25T01:30:00Z"):
    return {"_id": identifier, "@timestamp": timestamp, "_source": {
        "actor": {"id": "synthetic-actor", "display_name": "DO_NOT_PRINT_PERSON"},
        "event": {"published": round(parse_time(timestamp).timestamp() * 1000), "result": "SUCCESS"},
        "authentication": {"credential_provider": "NFC"},
        "target": [{"type": "door", "id": "DO_NOT_PRINT_DOOR"}],
    }}


def page(hits, number=1, total=None, size=2):
    return {"code": "SUCCESS", "data": {"hits": hits}, "pagination": {
        "page_num": number, "page_size": size, "total": len(hits) if total is None else total,
    }}


class FakeReader:
    def __init__(self, *pages):
        self.pages = iter(pages)
        self.calls = []

    def fetch_page(self, window, number, size):
        self.calls.append((window, number, size))
        result = next(self.pages)
        if isinstance(result, Exception):
            raise result
        return result


class CollectionTests(unittest.TestCase):
    def run_reader(self, reader, **kwargs):
        return collect(reader, "DO_NOT_PRINT_CONSOLE", WINDOW, page_size=2, **kwargs)

    def failure(self, pages, code, **kwargs):
        with self.assertRaises(CollectionError) as caught:
            self.run_reader(FakeReader(*pages), **kwargs)
        self.assertEqual(caught.exception.code, code)
        self.assertFalse(caught.exception.summary["complete"])
        return caught.exception.summary

    def test_multiple_pages_and_short_last_page(self):
        reader = FakeReader(page([hit("a"), hit("b")], total=3), page([hit("c")], 2, 3))
        batch = self.run_reader(reader)
        self.assertEqual([call[1] for call in reader.calls], [1, 2])
        self.assertTrue(all(call[0] == WINDOW for call in reader.calls))
        self.assertEqual(len(batch.events), 3)
        self.assertTrue(batch.summary["complete"])
        self.assertEqual(batch.summary["pages_completed"], 2)
        self.assertEqual(batch.summary["door_id_present"], 3)
        self.assertEqual(batch.summary["direction_unknown"], 3)

    def test_exact_full_page_needs_no_extra_request(self):
        self.assertEqual(len(self.run_reader(FakeReader(page([hit("a"), hit("b")]))).events), 2)

    def test_empty_window(self):
        batch = self.run_reader(FakeReader(page([])))
        self.assertEqual(batch.events, ())
        self.assertTrue(batch.summary["complete"])

    def test_partial_transport_failure_and_replay(self):
        first = page([hit("a"), hit("b")], total=3)
        summary = self.failure([first, ReadError("transport_error")], "transport_error")
        self.assertEqual(summary["pages_completed"], 1)
        self.assertEqual(summary["records_validated"], 2)
        self.assertEqual(summary["failed_page"], 2)
        replay = self.run_reader(FakeReader(first, page([hit("c")], 2, 3)))
        self.assertEqual(len(replay.events), 3)

    def test_later_api_refusal_does_not_return_batch(self):
        self.failure([page([hit("a"), hit("b")], total=3),
                      {"code": "DENIED", "msg": "DO_NOT_PRINT_SECRET"}], "api_refusal")

    def test_missing_pagination_is_failure(self):
        data = page([])
        del data["pagination"]
        self.failure([data], "invalid_page_schema")

    def test_bad_pagination_values(self):
        for key, value in (("page_num", 2), ("page_num", True), ("page_size", 1),
                           ("total", -1), ("total", "2"), ("total", True)):
            with self.subTest(key=key, value=value):
                data = page([hit("a"), hit("b")])
                data["pagination"][key] = value
                self.failure([data], "invalid_pagination")

    def test_total_changes_and_early_empty_page_fail(self):
        first = page([hit("a"), hit("b")], total=3)
        self.failure([first, page([], 2, 4)], "total_changed")
        self.failure([first, page([], 2, 3)], "incomplete_page")

    def test_oversized_and_short_page_fail(self):
        self.failure([page([hit("a"), hit("b"), hit("c")])], "incomplete_page")
        self.failure([page([hit("a")], total=3)], "incomplete_page")

    def test_repeated_page_fails(self):
        self.failure([page([hit("a"), hit("b")], total=4),
                      page([hit("a"), hit("b")], 2, 4)], "repeated_page")

    def test_limits_prevent_further_fetches(self):
        self.failure([page([hit("a"), hit("b")], total=3)], "collection_limit", max_pages=1)
        self.failure([page([hit("a"), hit("b")], total=3)], "collection_limit", max_records=2)

    def test_duplicates_use_console_and_event_id(self):
        batch = self.run_reader(FakeReader(page([hit("a"), hit("b")], total=3), page([hit("b")], 2, 3)))
        self.assertEqual(batch.summary["duplicates"], 1)
        self.assertEqual(len(batch.events), 2)
        other = collect(FakeReader(page([hit("a")])), "another-console", WINDOW, page_size=2)
        self.assertNotEqual(batch.events[0], other.events[0])

    def test_conflicting_duplicate_fails(self):
        self.failure([page([hit("a"), hit("a", "2026-10-25T02:00:00Z")])], "conflicting_duplicate")

    def test_invalid_identifiers_fail(self):
        for identifier in (None, "", "  ", 1, "a\nb", "a" * 1025):
            with self.subTest(identifier=repr(identifier)[:20]):
                self.failure([page([hit(identifier)])], "invalid_event_id")

    def test_bad_timestamps_and_millisecond_units(self):
        for timestamp in (None, 1792891800, "2026-10-25T01:30:00", "2026-02-30T00:00:00Z",
                          "2026-10-25T01:30:00+00:60", "0001-01-01T00:00:00+23:59"):
            data = hit()
            data["@timestamp"] = timestamp
            self.failure([page([data])], "invalid_timestamp")
        for published in (1792891800, "1792891800000", True, -1):
            data = hit()
            data["_source"]["event"]["published"] = published
            self.failure([page([data])], "invalid_published_milliseconds")

    def test_published_preserves_milliseconds_with_coarse_timestamp(self):
        for extra in (0, 58, 945, 999):
            with self.subTest(extra=extra):
                data = hit()
                data["_source"]["event"]["published"] += extra
                event = self.run_reader(FakeReader(page([data]))).events[0]
                self.assertEqual(event.occurred_at, parse_time(data["@timestamp"]))
                self.assertEqual(event.published_at, event.occurred_at + timedelta(milliseconds=extra))
                self.assertEqual(event.timestamp_precision_ms, 1000)
                self.assertEqual(event.published_at.tzinfo, timezone.utc)

    def test_published_agreement_uses_declared_fractional_precision(self):
        for timestamp, precision, accepted_extra, rejected_extra in (
            ("2026-10-25T01:30:00.1Z", 100, 99, 100),
            ("2026-10-25T01:30:00.12Z", 10, 9, 10),
            ("2026-10-25T01:30:00.123Z", 1, 0, 1),
            ("2026-10-25T02:30:00+02:00", 1000, 999, 1000),
        ):
            with self.subTest(timestamp=timestamp):
                data = hit(timestamp=timestamp)
                data["_source"]["event"]["published"] += accepted_extra
                event = self.run_reader(FakeReader(page([data]))).events[0]
                self.assertEqual(event.timestamp_precision_ms, precision)
                data["_source"]["event"]["published"] += rejected_extra - accepted_extra
                self.failure([page([data])], "invalid_published_milliseconds")

    def test_published_rejects_other_second_and_invalid_values(self):
        for value in (-1, None, True, 1792891800, "1792891800000", 1792891800000.0,
                      10 ** 100, 1792891799999, 1792891801000):
            with self.subTest(value=value):
                data = hit()
                data["_source"]["event"]["published"] = value
                self.failure([page([data])], "invalid_published_milliseconds")

    def test_window_uses_canonical_timestamp_and_keeps_boundary_precision(self):
        data = hit(timestamp=END)
        data["_source"]["event"]["published"] += 945
        event = self.run_reader(FakeReader(page([data]))).events[0]
        self.assertEqual(event.occurred_at, WINDOW.end)
        self.assertEqual(event.published_at, WINDOW.end + timedelta(milliseconds=945))
        missing = hit()
        del missing["_source"]["event"]["published"]
        self.assertIsNone(self.run_reader(FakeReader(page([missing]))).events[0].published_at)

    def test_categories_and_results_are_exact_and_unsupported_stays_visible(self):
        values = [
            ("access.door.unlock", "ACCESS", "door_unlock", "access"),
            ("access.door.unlock", "BLOCKED", "door_unlock", "blocked"),
            ("access.door.unlock", "INCOMPLETE", "door_unlock", "incomplete"),
            ("access.door.unlock", "SUCCESS", "door_unlock", "unknown"),
            ("access.remotecall.request", "SUCCESS", "visitor_call", "unknown"),
            ("access.door.unlock.new_type", "ACCESS", "unsupported", "unknown"),
            (None, "ACCESS", "unsupported", "unknown"),
        ]
        hits = []
        for number, (event_type, result, _, _) in enumerate(values):
            data = hit(str(number))
            data["_source"]["event"].update(type=event_type, result=result)
            hits.append(data)
        batch = collect(FakeReader(page(hits, size=10)), "synthetic-console", WINDOW, page_size=10)
        for event, (event_type, result, category, outcome) in zip(batch.events, values):
            self.assertEqual((event.event_type, event.result, event.category, event.outcome),
                             (event_type, result, category, outcome))
            self.assertEqual(event.direction, "unknown")
        self.assertEqual(batch.summary["door_unlock_events"], 4)
        self.assertEqual(batch.summary["visitor_call_events"], 1)
        self.assertEqual(batch.summary["unclassified_events"], 2)
        self.assertEqual(batch.summary["unsupported_events"], 2)
        self.assertEqual(batch.summary["access_reported_events"], 1)
        self.assertEqual(batch.summary["blocked_events"], 1)
        self.assertEqual(batch.summary["incomplete_events"], 1)
        self.assertEqual(batch.summary["unknown_outcome_events"], 4)

    def test_untrusted_event_codes_are_not_diagnostic_keys(self):
        data = hit()
        data["_source"]["event"].update(type="DO_NOT_PRINT_TYPE", result="DO_NOT_PRINT_RESULT")
        batch = self.run_reader(FakeReader(page([data])))
        self.assertEqual(batch.summary["unclassified_events"], 1)
        self.assertNotIn("DO_NOT_PRINT", json.dumps(batch.summary))
        for key in ("type", "result"):
            for value in ([], 1, "", "x" * 257, "x\ny"):
                with self.subTest(key=key, value=repr(value)[:20]):
                    bad = hit()
                    bad["_source"]["event"][key] = value
                    self.failure([page([bad])], "invalid_event_" + key)

    def test_duplicate_conflicting_precise_time_or_category_fails(self):
        first = hit("same")
        for key, value in (("published", first["_source"]["event"]["published"] + 58),
                           ("type", "access.remotecall.request"), ("result", "BLOCKED")):
            with self.subTest(key=key):
                changed = hit("same")
                changed["_source"]["event"][key] = value
                self.failure([page([first, changed])], "conflicting_duplicate")

    def test_category_counters_deduplicate_and_failed_page_is_atomic(self):
        data = hit("same")
        data["_source"]["event"].update(type="access.remotecall.request", result="SUCCESS")
        batch = self.run_reader(FakeReader(page([data, data])))
        self.assertEqual(batch.summary["visitor_call_events"], 1)
        self.assertEqual(batch.summary["unsupported_events"], 0)
        self.assertEqual(batch.summary["duplicates"], 1)
        broken = hit("bad")
        broken["_source"]["event"]["published"] += 1000
        summary = self.failure([page([data, data], total=4),
                                page([hit("good"), broken], 2, 4)], "invalid_published_milliseconds")
        self.assertEqual(summary["pages_completed"], 1)
        self.assertEqual(summary["records_validated"], 2)
        self.assertEqual(summary["visitor_call_events"], 1)
        self.assertEqual(summary["unclassified_events"], 0)

    def test_overlap_replay_includes_delayed_source_event(self):
        initial = self.run_reader(FakeReader(page([hit("a"), hit("b")])))
        later = self.run_reader(FakeReader(page([hit("a"), hit("b")], total=3),
                                          page([hit("late", "2026-10-25T00:30:00Z")], 2, 3)))
        self.assertTrue(set(initial.events).issubset(set(later.events)))
        self.assertEqual(len(later.events), 3)

    def test_offset_dst_boundaries_and_utc_preserved(self):
        batch = self.run_reader(FakeReader(page([hit("a", "2026-10-25T02:30:00+02:00"),
                                                hit("b", "2026-10-25T02:30:00+01:00")])))
        self.assertEqual(batch.events[0].occurred_at.tzinfo, timezone.utc)
        self.assertEqual((batch.events[1].occurred_at - batch.events[0].occurred_at).total_seconds(), 3600)
        self.run_reader(FakeReader(page([hit("a", START), hit("b", END)])))
        self.failure([page([hit("old", "2026-10-24T23:59:59Z")])], "event_outside_window")
        self.failure([page([hit("new", "2026-10-25T03:00:01Z")])], "event_outside_window")

    def test_unknown_identity_and_no_auth_or_direction_are_visible(self):
        data = hit()
        data["_source"] = {"event": {}, "authentication": None, "target": []}
        batch = self.run_reader(FakeReader(page([data])))
        self.assertEqual(batch.summary["actor_id_present"], 0)
        self.assertEqual(batch.summary["authentication_present"], 0)
        self.assertEqual(batch.events[0].direction, "unknown")

    def test_invalid_source_or_targets_fail_atomically(self):
        for source, code in ((None, "invalid_event_source"), ({"event": {}, "target": {}}, "invalid_targets")):
            data = hit()
            data["_source"] = source
            summary = self.failure([page([hit("good"), data])], code)
            self.assertEqual(summary["records_validated"], 0)
            self.assertEqual(summary["unique_events"], 0)

    def test_references_beyond_contract_limit_fail_at_collection(self):
        data = hit("wide")
        # One actor plus 100 doors is one reference more than contract v1 allows.
        data["_source"]["target"] = [{"type": "door", "id": f"door-{i}"} for i in range(100)]
        summary = self.failure([page([hit("good"), data])], "too_many_references")
        self.assertEqual(summary["failed_page"], 1)
        self.assertEqual(summary["records_validated"], 0)
        data["_source"]["target"].pop()
        batch = self.run_reader(FakeReader(page([data])))
        record = from_access(batch.events[0], parse_time("2026-10-25T04:00:00Z"))
        self.assertEqual(len(record.references), 100)

    def test_redaction_and_no_payloads_in_summary(self):
        batch = self.run_reader(FakeReader(page([hit()])))
        text = json.dumps(batch.summary)
        for marker in ("DO_NOT_PRINT", "synthetic-event", "synthetic-actor", "NFC", "2026-"):
            self.assertNotIn(marker, text)
        summary = self.failure([{"code": "DENIED", "msg": "DO_NOT_PRINT_SECRET"}], "api_refusal")
        self.assertNotIn("DO_NOT_PRINT", json.dumps(summary))

    def test_invalid_windows_and_limits(self):
        for start, end in ((END, START), (START, START), (START, "2026-10-25T03:00:00.001Z")):
            with self.assertRaises(ReadError):
                Window(parse_time(start), parse_time(end))
        for limit in (0, -1, True):
            with self.assertRaises(ReadError):
                self.run_reader(FakeReader(), max_pages=limit)


class TransportTests(unittest.TestCase):
    def test_request_is_only_log_search_with_query_pagination(self):
        reader = AccessLogReader("https://console.example:14445", "synthetic-token")
        response = Mock()
        response.getheader.return_value = None
        response.read.return_value = json.dumps(page([])).encode()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        reader._opener = Mock()
        reader._opener.open.return_value = response
        reader.fetch_page(WINDOW, 2, 100)
        req = reader._opener.open.call_args.args[0]
        self.assertEqual(req.full_url, "https://console.example:14445/api/v1/developer/system/logs?page_num=2&page_size=100")
        self.assertEqual(req.method, "POST")
        self.assertEqual(json.loads(req.data), {"topic": "door_openings", "since": int(WINDOW.start.timestamp()),
                                               "until": int(WINDOW.end.timestamp())})
        self.assertEqual(req.get_header("Authorization"), "Bearer synthetic-token")

    def test_http_and_transport_errors_have_fixed_codes(self):
        reader = AccessLogReader("https://console.example", "synthetic-token")
        for status, code in ((401, "unauthenticated"), (403, "forbidden"), (429, "rate_limited"),
                             (500, "http_error"), (302, "http_error")):
            reader._opener = Mock()
            reader._opener.open.side_effect = HTTPError("secret-url", status, "secret-body", {}, BytesIO())
            with self.assertRaises(ReadError) as caught:
                reader.fetch_page(WINDOW, 1, 2)
            self.assertEqual(str(caught.exception), code)
        for failure in (URLError("secret-host"), TimeoutError("secret-host")):
            reader._opener.open.side_effect = failure
            with self.assertRaisesRegex(ReadError, "^transport_error$"):
                reader.fetch_page(WINDOW, 1, 2)

    def test_invalid_json_and_response_size(self):
        reader = AccessLogReader("https://console.example", "synthetic-token")
        for body, code in ((b"secret-not-json", "invalid_json"), (b"x" * (8 * 1024 * 1024 + 1), "response_too_large")):
            response = Mock()
            response.getheader.return_value = None
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            response.read.return_value = body
            reader._opener = Mock()
            reader._opener.open.return_value = response
            with self.assertRaisesRegex(ReadError, "^" + code + "$"):
                reader.fetch_page(WINDOW, 1, 2)

    def test_unsafe_config_rejected(self):
        for url in ("http://console.example", "https://user:pass@console.example", "https://console.example/path",
                    "https://console.example?token=x", "https://console.example#fragment", "https://console.example:bad"):
            with self.assertRaises(ReadError):
                AccessLogReader(url, "token")
        for token in ("", "a\nb", "a b", "a\x7fb", "tökén"):
            with self.assertRaises(ReadError):
                AccessLogReader("https://console.example", token)
        for timeout in (0, -1, float("nan"), float("inf")):
            with self.assertRaises(ReadError):
                AccessLogReader("https://console.example", "token", timeout=timeout)

    def test_insecure_requires_explicit_boolean_and_conflicts_with_ca_file(self):
        for insecure in (None, 0, 1, "false", "true"):
            with self.subTest(insecure=insecure):
                with self.assertRaisesRegex(ReadError, "^invalid_tls_options$"):
                    AccessLogReader("https://console.example", "token", insecure=insecure)
        with self.assertRaisesRegex(ReadError, "^invalid_tls_options$"):
            AccessLogReader("https://console.example", "token", insecure=True,
                            ca_file="DO_NOT_OPEN_CA.pem")
        with self.assertRaisesRegex(ReadError, "^invalid_base_url$"):
            AccessLogReader("http://console.example", "token", insecure=True)

    def test_response_length_validation_and_early_size_limit(self):
        reader = AccessLogReader("https://console.example", "synthetic-token")
        raw = json.dumps(page([])).encode()
        for length, code in ((str(len(raw)), None), (None, None),
                             (str(len(raw)+1), "transport_error"),
                             ("bad", "transport_error"), ("-1", "transport_error"),
                             ("12, 12", "transport_error"),
                             (str(8*1024*1024+1), "response_too_large")):
            with self.subTest(length=length):
                response = Mock()
                response.__enter__ = Mock(return_value=response)
                response.__exit__ = Mock(return_value=False)
                response.getheader.return_value = length
                response.read.return_value = raw
                reader._opener = Mock()
                reader._opener.open.return_value = response
                if code:
                    with self.assertRaisesRegex(ReadError, "^"+code+"$"):
                        reader.fetch_page(WINDOW, 1, 2)
                else:
                    self.assertEqual(reader.fetch_page(WINDOW, 1, 2), page([]))
                if code == "response_too_large":
                    response.read.assert_not_called()


class CliTests(unittest.TestCase):
    args = ["--base-url", "https://console.example", "--console-id", "DO_NOT_PRINT_CONSOLE", "--start", START, "--end", END]

    def invoke(self, reader, extra=()):
        output = StringIO()
        with patch("attendance_bridge.__main__.AccessLogReader", return_value=reader), redirect_stdout(output):
            status = main(self.args + list(extra))
        return status, json.loads(output.getvalue())

    def test_success_exit_and_redaction(self):
        status, summary = self.invoke(FakeReader(page([hit()], size=100)))
        self.assertEqual(status, 0)
        self.assertTrue(summary["complete"])
        self.assertNotIn("DO_NOT_PRINT", json.dumps(summary))

    def test_partial_failure_exits_nonzero_with_counts(self):
        status, summary = self.invoke(FakeReader(page([hit("a"), hit("b")], total=3), ReadError("transport_error")),
                                      ["--page-size", "2"])
        self.assertEqual(status, 1)
        self.assertEqual(summary["failed_page"], 2)
        self.assertFalse(summary["complete"])

    def test_missing_token_fails_without_network(self):
        with patch.dict(os.environ, {}, clear=True), redirect_stdout(StringIO()) as output:
            self.assertEqual(main(self.args), 1)
        self.assertEqual(json.loads(output.getvalue())["error"], "invalid_token")

    def test_environment_token_surrounding_whitespace_is_ignored(self):
        with (patch.dict(os.environ, {"UNIFI_ACCESS_TOKEN": " synthetic-token\n"}),
              patch("attendance_bridge.__main__.AccessLogReader",
                    return_value=FakeReader(page([hit()], size=100))) as reader,
              redirect_stdout(StringIO())):
            self.assertEqual(main(self.args), 0)
        self.assertEqual(reader.call_args.args[1], "synthetic-token")

    def test_insecure_warning_and_diagnostics_on_success_or_partial_failure(self):
        readers = (
            FakeReader(page([hit()], size=100)),
            FakeReader(page([hit("a"), hit("b")], total=3), ReadError("transport_error")),
        )
        for reader, extra, expected in ((readers[0], [], 0), (readers[1], ["--page-size", "2"], 1)):
            with self.subTest(exit_code=expected):
                output, errors = StringIO(), StringIO()
                with (patch("attendance_bridge.__main__.AccessLogReader", return_value=reader) as constructor,
                      redirect_stdout(output), redirect_stderr(errors)):
                    status = main(self.args + extra + ["--insecure"])
                summary = json.loads(output.getvalue())
                self.assertEqual(status, expected)
                self.assertEqual(summary["tls_verification"], "disabled")
                self.assertEqual(constructor.call_args.kwargs["insecure"], True)
                self.assertEqual(errors.getvalue().count("WARNING:"), 1)
                self.assertIn("--insecure", errors.getvalue())
                self.assertIn("verification", errors.getvalue())
                self.assertNotIn("DO_NOT_PRINT", output.getvalue() + errors.getvalue())
                self.assertNotIn("console.example", output.getvalue() + errors.getvalue())

    def test_insecure_setup_failure_is_redacted_and_marked(self):
        output, errors = StringIO(), StringIO()
        with (patch.dict(os.environ, {}, clear=True), redirect_stdout(output), redirect_stderr(errors)):
            status = main(self.args + ["--insecure"])
        self.assertEqual(status, 1)
        self.assertEqual(json.loads(output.getvalue()), {
            "complete": False, "error": "invalid_token", "tls_verification": "disabled",
        })
        self.assertIn("--insecure", errors.getvalue())
        self.assertNotIn("DO_NOT_PRINT", output.getvalue() + errors.getvalue())

    def test_ca_file_and_insecure_conflict_before_reader_creation(self):
        output, errors = StringIO(), StringIO()
        with (patch("attendance_bridge.__main__.AccessLogReader") as constructor,
              redirect_stdout(output), redirect_stderr(errors)):
            with self.assertRaises(SystemExit) as caught:
                main(self.args + ["--insecure", "--ca-file", "unused.pem"])
        self.assertEqual(caught.exception.code, 2)
        constructor.assert_not_called()
        self.assertEqual(output.getvalue(), "")
        self.assertNotIn("WARNING:", errors.getvalue())


class HttpsIntegrationTests(unittest.TestCase):
    """Real local TLS, generated temporary certificate, and real HTTP serialization."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.cert = str(Path(cls.tmp.name) / "cert.pem")
        key = str(Path(cls.tmp.name) / "key.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-keyout", key, "-out", cls.cert, "-subj", "/CN=localhost",
                        "-addext", "subjectAltName=DNS:localhost"], check=True, capture_output=True)
        cls.requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                cls.requests.append((self.path, body, self.headers.get("Authorization")))
                if cls.redirect:
                    self.send_response(302)
                    self.send_header("Location", "/forbidden-mutation")
                    self.end_headers()
                    return
                query = parse_qs(urlsplit(self.path).query)
                number = int(query["page_num"][0])
                size = int(query["page_size"][0])
                available = [h for h in (hit("a"),hit("b"),hit("c"))
                             if body["since"]<=parse_time(h["@timestamp"]).timestamp()<=body["until"]]
                data = page(available[(number-1)*size:number*size], number, len(available), size)
                encoded = json.dumps(data).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                extra = 10 if number == cls.truncated_page else 0
                self.send_header("Content-Length", str(len(encoded)+extra))
                self.end_headers()
                self.wfile.write(encoded)

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cls.cert, key)
        cls.server.socket = context.wrap_socket(cls.server.socket, server_side=True)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"https://localhost:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        cls.tmp.cleanup()

    def setUp(self):
        self.requests.clear()
        type(self).redirect = False
        type(self).truncated_page = None

    def test_trusted_ca_fetches_all_pages(self):
        batch = collect(AccessLogReader(self.url, "synthetic-token", ca_file=self.cert), "synthetic-console", WINDOW, page_size=2)
        self.assertEqual(len(batch.events), 3)
        self.assertEqual(len(self.requests), 2)
        for path, body, auth in self.requests:
            self.assertTrue(path.startswith("/api/v1/developer/system/logs?"))
            self.assertEqual(body["since"], int(WINDOW.start.timestamp()))
            self.assertEqual(auth, "Bearer synthetic-token")

    def test_untrusted_certificate_is_rejected(self):
        with self.assertRaisesRegex(ReadError, "^transport_error$"):
            AccessLogReader(self.url, "synthetic-token").fetch_page(WINDOW, 1, 2)
        self.assertEqual(self.requests, [])

    def test_insecure_accepts_untrusted_certificate_without_changing_default(self):
        batch = collect(AccessLogReader(self.url, "synthetic-token", insecure=True),
                        "synthetic-console", WINDOW, page_size=2)
        self.assertEqual(len(batch.events), 3)
        self.assertEqual(len(self.requests), 2)
        # The exception is local to this reader, not a global SSL change.
        with self.assertRaisesRegex(ReadError, "^transport_error$"):
            AccessLogReader(self.url, "synthetic-token").fetch_page(WINDOW, 1, 2)
        self.assertEqual(len(self.requests), 2)

    def test_hostname_mismatch_is_rejected_unless_explicitly_insecure(self):
        ip_url = self.url.replace("localhost", "127.0.0.1")
        # The generated certificate trusts localhost only, not this IP address.
        with self.assertRaisesRegex(ReadError, "^transport_error$"):
            AccessLogReader(ip_url, "synthetic-token", ca_file=self.cert).fetch_page(WINDOW, 1, 2)
        self.assertEqual(self.requests, [])
        result = AccessLogReader(ip_url, "synthetic-token", insecure=True).fetch_page(WINDOW, 1, 2)
        self.assertEqual(len(result["data"]["hits"]), 2)
        self.assertEqual(len(self.requests), 1)

    def test_insecure_mode_still_rejects_redirects(self):
        type(self).redirect = True
        with self.assertRaisesRegex(ReadError, "^http_error$"):
            AccessLogReader(self.url, "synthetic-token", insecure=True).fetch_page(WINDOW, 1, 2)
        self.assertEqual(len(self.requests), 1)

    def test_truncated_later_page_preserves_checkpoint_and_replays(self):
        from attendance_bridge.collector import PollOptions, poll_once
        from attendance_bridge.store import EventStore
        type(self).truncated_page = 2
        reader = AccessLogReader(self.url, "synthetic-token", ca_file=self.cert)
        options = PollOptions(window_seconds=10800, settle_seconds=0, page_size=2)
        with tempfile.TemporaryDirectory() as folder:
            with EventStore(Path(folder)/"state.sqlite") as store:
                with self.assertRaisesRegex(CollectionError, "^transport_error$"):
                    poll_once(store, reader, "synthetic-console", WINDOW.end,
                              start=WINDOW.start, options=options)
                health = store.health("unifi_access", "synthetic-console", WINDOW.end)
                self.assertEqual(health["failed_page"], 2)
                self.assertEqual(health["records_before_failure"], 2)
                self.assertEqual(health["buffered_events"], 0)
                self.assertEqual(health["checkpoint_utc"], "2026-10-25T00:00:00.000Z")
                type(self).truncated_page = None
                result = poll_once(store, reader, "synthetic-console", WINDOW.end, options=options)
                self.assertEqual(result["inserted_events"], 3)
                self.assertEqual(result["health"]["consecutive_failures"], 0)

    def test_redirect_is_not_followed(self):
        type(self).redirect = True
        with self.assertRaisesRegex(ReadError, "^http_error$"):
            AccessLogReader(self.url, "synthetic-token", ca_file=self.cert).fetch_page(WINDOW, 1, 2)
        self.assertEqual(len(self.requests), 1)

    def test_cli_against_synthetic_https_endpoint(self):
        result = subprocess.run([
            os.sys.executable, "-m", "attendance_bridge", "--base-url", self.url,
            "--console-id", "DO_NOT_PRINT_CONSOLE", "--start", START, "--end", END,
            "--ca-file", self.cert, "--page-size", "2",
        ], env={**os.environ, "UNIFI_ACCESS_TOKEN": "synthetic-token"},
            capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        summary = json.loads(result.stdout)
        self.assertTrue(summary["complete"])
        self.assertEqual(summary["records_validated"], 3)
        self.assertEqual(len(self.requests), 2)
        self.assertNotIn("DO_NOT_PRINT", result.stdout + result.stderr)
        self.assertNotIn("synthetic-token", result.stdout + result.stderr)

    def test_insecure_cli_against_untrusted_https_endpoint_and_partial_failure(self):
        args = [os.sys.executable, "-m", "attendance_bridge", "--base-url", self.url,
                "--console-id", "DO_NOT_PRINT_CONSOLE", "--start", START, "--end", END,
                "--page-size", "2", "--insecure"]
        for truncated_page, expected in ((None, 0), (2, 1)):
            with self.subTest(truncated_page=truncated_page):
                type(self).truncated_page = truncated_page
                result = subprocess.run(args, env={**os.environ, "UNIFI_ACCESS_TOKEN": "synthetic-token"},
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, expected, result.stderr)
                summary = json.loads(result.stdout)
                self.assertEqual(summary["tls_verification"], "disabled")
                self.assertEqual(summary["complete"], expected == 0)
                if expected:
                    self.assertEqual(summary["error"], "transport_error")
                    self.assertEqual(summary["failed_page"], 2)
                self.assertEqual(result.stderr.count("WARNING:"), 1)
                for marker in ("DO_NOT_PRINT", "synthetic-token", self.url):
                    self.assertNotIn(marker, result.stdout + result.stderr)

    def test_durable_cli_https_and_restart_with_private_token_file(self):
        from attendance_bridge.store import EventStore
        with tempfile.TemporaryDirectory() as folder:
            state = str(Path(folder)/"state.sqlite")
            token = Path(folder)/"token"
            token.write_text("synthetic-token")
            token.chmod(0o600)
            args = [os.sys.executable,"-m","attendance_bridge","poll",
                    "--state-file",state,"--base-url",self.url,"--console-id","DO_NOT_PRINT_CONSOLE",
                    "--token-file",str(token),"--ca-file",self.cert,"--page-size","2",
                    "--window-seconds","10800"]
            first = subprocess.run(args+["--start",START],capture_output=True,text=True,timeout=10)
            self.assertEqual(first.returncode,0,first.stderr)
            self.assertEqual(json.loads(first.stdout)["inserted_events"],3)
            resumed = subprocess.run(args,capture_output=True,text=True,timeout=10)
            self.assertEqual(resumed.returncode,0,resumed.stderr)
            self.assertEqual(json.loads(resumed.stdout)["inserted_events"],0)
            for result in (first,resumed):
                self.assertNotIn("DO_NOT_PRINT",result.stdout+result.stderr)
                self.assertNotIn("synthetic-token",result.stdout+result.stderr)
            with EventStore(state,create=False) as store:
                self.assertEqual(len(store.records("unifi_access","DO_NOT_PRINT_CONSOLE")),3)
                self.assertEqual(store.source("unifi_access","DO_NOT_PRINT_CONSOLE")["checkpoint_utc"],
                                 "2026-10-25T06:00:00.000Z")

    def test_durable_cli_insecure_opt_in_is_not_persisted(self):
        from attendance_bridge.store import EventStore
        with tempfile.TemporaryDirectory() as folder:
            state = str(Path(folder)/"state.sqlite")
            args = [os.sys.executable, "-m", "attendance_bridge", "poll",
                    "--state-file", state, "--base-url", self.url, "--console-id", "DO_NOT_PRINT_CONSOLE",
                    "--page-size", "2", "--window-seconds", "10800"]
            environment = {**os.environ, "UNIFI_ACCESS_TOKEN": "synthetic-token"}
            first = subprocess.run(args + ["--start", START, "--insecure"],
                                   env=environment, capture_output=True, text=True, timeout=10)
            self.assertEqual(first.returncode, 0, first.stderr)
            summary = json.loads(first.stdout)
            self.assertEqual(summary["inserted_events"], 3)
            self.assertEqual(summary["tls_verification"], "disabled")
            self.assertEqual(first.stderr.count("WARNING:"), 1)
            # A fresh process must opt in again; state stores no TLS exception.
            normal = subprocess.run(args, env=environment, capture_output=True, text=True, timeout=10)
            self.assertEqual(normal.returncode, 1)
            failed = json.loads(normal.stdout)
            self.assertEqual(failed["error"], "transport_error")
            self.assertNotIn("tls_verification", failed)
            self.assertEqual(normal.stderr, "")
            with EventStore(state, create=False) as store:
                self.assertEqual(len(store.records("unifi_access", "DO_NOT_PRINT_CONSOLE")), 3)
                self.assertEqual(store.source("unifi_access", "DO_NOT_PRINT_CONSOLE")["checkpoint_utc"],
                                 "2026-10-25T03:00:00.000Z")
            for result in (first, normal):
                for marker in ("DO_NOT_PRINT", "synthetic-token", self.url):
                    self.assertNotIn(marker, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
