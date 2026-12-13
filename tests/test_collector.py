"""Synthetic historical polling with real private SQLite state."""

from dataclasses import replace
from datetime import timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from attendance_bridge.access_logs import CollectionError, ReadError, Window, parse_time
from attendance_bridge.collector import PollOptions, poll_once
from attendance_bridge.errors import BridgeError
from attendance_bridge.events import read_utc
from attendance_bridge.store import EventStore
from tests.test_access_logs import hit


START = parse_time("2026-10-25T00:00:00Z")
NOW = START+timedelta(hours=4)
INSTANCE = "DO_NOT_PRINT_CONSOLE"
OPTIONS = PollOptions(window_seconds=3600, overlap_seconds=60, reconcile_seconds=7200,
                      reconcile_interval_seconds=60, settle_seconds=0, page_size=1)


def source_hit(identifier, minute, *, event_type="access.door.unlock", result="ACCESS"):
    value = hit(identifier, (START+timedelta(minutes=minute)).isoformat().replace("+00:00", "Z"))
    value["_source"]["event"].update(type=event_type, result=result)
    return value


class History:
    def __init__(self, *hits):
        self.hits = list(hits)
        self.calls = []
        self.fail = None

    def fetch_page(self, window, number, size):
        self.calls.append((window, number, size))
        if self.fail and self.fail(window, number):
            raise ReadError("transport_error")
        hits = sorted((h for h in self.hits if window.start<=parse_time(h["@timestamp"])<=window.end),
                      key=lambda h: h["@timestamp"], reverse=True)
        return {"code": "SUCCESS", "pagination": {"page_num": number, "page_size": size, "total": len(hits)},
                "data": {"hits": hits[(number-1)*size:number*size]}}


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/"state.sqlite"

    def poll(self, store, reader, *, now=NOW, start=None, **kwargs):
        return poll_once(store, reader, INSTANCE, now, start=start, options=OPTIONS, **kwargs)

    def test_pagination_checkpoint_and_restart_recovery(self):
        reader = History(source_hit("a",15), source_hit("b",45), source_hit("c",75))
        with EventStore(self.path) as store:
            result = self.poll(store, reader, start=START)
            self.assertEqual(result["inserted_events"], 2)
            self.assertEqual(result["queries"][0]["pages_completed"], 2)
            self.assertEqual(result["health"]["checkpoint_utc"], "2026-10-25T01:00:00.000Z")
        with EventStore(self.path, create=False) as store:
            resumed = self.poll(store, reader)
            self.assertEqual(resumed["inserted_events"], 1)
            self.assertEqual(resumed["health"]["buffered_events"], 3)
            self.assertEqual(resumed["health"]["checkpoint_utc"], "2026-10-25T02:00:00.000Z")

    def test_failed_later_page_never_advances_or_partially_stores(self):
        reader = History(source_hit("a",15), source_hit("b",45))
        reader.fail = lambda w,n:n==2
        with EventStore(self.path) as store:
            with self.assertRaises(ReadError):
                self.poll(store, reader, start=START)
            health = store.health("unifi_access", INSTANCE, NOW)
            self.assertEqual(health["buffered_events"], 0)
            self.assertEqual(health["checkpoint_utc"], "2026-10-25T00:00:00.000Z")
            self.assertEqual(health["failed_page"], 2)
            self.assertEqual(health["records_before_failure"], 1)
            self.assertIn("collection_failure", health["alerts"])
        reader.fail = None
        with EventStore(self.path, create=False) as store:
            result = self.poll(store, reader)
            self.assertEqual(result["inserted_events"], 2)
            self.assertEqual(result["health"]["consecutive_failures"], 0)

    def test_failure_recording_error_preserves_source_exception_and_page_context(self):
        reader = History(source_hit("a", 15), source_hit("b", 45))
        reader.fail = lambda w, n: n == 2
        with EventStore(self.path) as store:
            with patch.object(store, "record_failure", side_effect=OSError("DO_NOT_PRINT")):
                with self.assertRaises(ReadError) as caught:
                    self.poll(store, reader, start=START)
            self.assertEqual(caught.exception.code, "transport_error")
            self.assertEqual(caught.exception.failure_recording_error, "local_state_error")
            self.assertEqual(caught.exception.failure_context,
                             {"failure_phase": "collection", "failed_page": 2, "records_before_failure": 1})
            self.assertEqual(store.records("unifi_access", INSTANCE), ())
            self.assertEqual(read_utc(store.source("unifi_access", INSTANCE)["checkpoint_utc"]), START)

    def test_deeper_reconciliation_finds_late_record_outside_overlap(self):
        reader = History(source_hit("a",15), source_hit("b",75))
        with EventStore(self.path) as store:
            self.poll(store, reader, start=START)
            reader.hits.append(source_hit("late",20))
            result = self.poll(store, reader)
            self.assertEqual(len(result["queries"]), 2)
            self.assertEqual(result["inserted_events"], 2)
            self.assertEqual(result["health"]["buffered_events"], 3)
            late = next(e for e in store.records("unifi_access", INSTANCE) if e.source_event_id=="late")
            self.assertEqual(late.occurred_at, START+timedelta(minutes=20))

    def test_failed_reconciliation_leaves_regular_batch_and_checkpoint_uncommitted(self):
        reader = History(source_hit("a",15), source_hit("b",75))
        with EventStore(self.path) as store:
            self.poll(store, reader, start=START)
            reader.fail = lambda w,n:w.end==START+timedelta(hours=1)
            with self.assertRaises(ReadError):
                self.poll(store, reader)
            self.assertEqual(len(store.records("unifi_access", INSTANCE)), 1)
            self.assertEqual(store.source("unifi_access", INSTANCE)["checkpoint_utc"], "2026-10-25T01:00:00.000Z")
            self.assertEqual(store.health("unifi_access", INSTANCE, NOW)["failure_phase"], "reconciliation")

    def test_oversized_reconciliation_is_split_instead_of_blocking_progress(self):
        reader = History(*(source_hit(name, minute) for name, minute in
                           (("a", 15), ("b", 45), ("c", 75), ("d", 105), ("e", 135))))
        options = replace(OPTIONS, max_records=2, max_pages=2)
        with EventStore(self.path) as store:
            poll_once(store, reader, INSTANCE, NOW, start=START, options=options)
            poll_once(store, reader, INSTANCE, NOW, options=options)
            reader.calls.clear()
            # Two hours of history hold four records; one query may return only two.
            result = poll_once(store, reader, INSTANCE, NOW+timedelta(minutes=1), options=options)
            self.assertEqual(result["inserted_events"], 1)
            self.assertEqual(len(result["queries"]), 3)
            self.assertEqual(result["health"]["checkpoint_utc"], "2026-10-25T03:00:00.000Z")
            windows = {window for window, _, _ in reader.calls}
            self.assertIn(Window(START, START+timedelta(hours=2)), windows)
            self.assertIn(Window(START, START+timedelta(hours=1)), windows)
            self.assertIn(Window(START+timedelta(hours=1), START+timedelta(hours=2)), windows)
            self.assertIsNotNone(store.source("unifi_access", INSTANCE)["last_reconciled_utc"])

    def test_reconciliation_split_stops_at_regular_window_size(self):
        reader = History(source_hit("a", 15), source_hit("c", 75))
        options = replace(OPTIONS, max_records=1, max_pages=1)
        with EventStore(self.path) as store:
            poll_once(store, reader, INSTANCE, NOW, start=START, options=options)
            poll_once(store, reader, INSTANCE, NOW, options=options)
            reader.hits += [source_hit("late-1", 20), source_hit("late-2", 30)]
            with self.assertRaises(CollectionError) as caught:
                poll_once(store, reader, INSTANCE, NOW+timedelta(minutes=1), options=options)
            self.assertEqual(caught.exception.code, "collection_limit")
            self.assertTrue(all((w.end-w.start).total_seconds() >= 3600 for w, _, _ in reader.calls))
            health = store.health("unifi_access", INSTANCE, NOW)
            self.assertEqual(health["failure_phase"], "reconciliation")
            self.assertEqual(health["checkpoint_utc"], "2026-10-25T02:00:00.000Z")

    def test_poll_health_uses_requested_thresholds(self):
        reader = History(source_hit("a", 15))
        with EventStore(self.path) as store:
            result = self.poll(store, reader, start=START, stale_seconds=100000, buffer_limit=1)
            self.assertIn("buffer_threshold", result["health"]["alerts"])
            self.assertNotIn("stale_checkpoint", result["health"]["alerts"])
            reader.calls.clear()
            for limits in ({"stale_seconds": 0}, {"buffer_limit": True}):
                with self.subTest(limits=limits), self.assertRaisesRegex(BridgeError, "^invalid_health_limits$"):
                    self.poll(store, reader, **limits)
            self.assertEqual(reader.calls, [])

    def test_reconciliation_interval_and_overlap_do_not_duplicate(self):
        reader = History(source_hit("boundary",60))
        with EventStore(self.path) as store:
            self.poll(store, reader, start=START)
            second = self.poll(store, reader)
            self.assertEqual(second["inserted_events"], 0)
            third = self.poll(store, reader, now=NOW+timedelta(seconds=30))
            self.assertEqual(len(third["queries"]), 1)
            self.assertEqual(third["health"]["buffered_events"], 1)

    def test_history_gap_is_visible_and_blocks_query_and_checkpoint(self):
        reader = History()
        with EventStore(self.path) as store:
            with self.assertRaisesRegex(BridgeError, "^source_history_gap$"):
                self.poll(store, reader, start=START, history_floor=START+timedelta(hours=1))
            self.assertEqual(reader.calls, [])
            health = store.health("unifi_access", INSTANCE, NOW)
            self.assertIn("source_history_gap", health["alerts"])
            self.assertEqual(health["checkpoint_utc"], "2026-10-25T00:00:00.000Z")
            self.assertEqual(health["history_coverage"], "operator_asserted")

    def test_empty_query_does_not_claim_complete_history(self):
        with EventStore(self.path) as store:
            result = self.poll(store, History(), start=START)
            self.assertTrue(result["complete"])
            self.assertEqual(result["health"]["history_coverage"], "unknown")
            self.assertNotIn("source_history_gap", result["health"]["alerts"])

    def test_visitor_blocked_unknown_and_anonymous_records_are_all_kept(self):
        reader = History(
            source_hit("access",5), source_hit("denied",10,result="BLOCKED"),
            source_hit("call",15,event_type="access.remotecall.request",result="SUCCESS"),
            source_hit("unknown",20,event_type="future.source.type",result="NEW_RESULT"))
        for h in reader.hits:
            h["_source"].pop("actor",None)
        with EventStore(self.path) as store:
            result = self.poll(store, reader, start=START)
            records = store.records("unifi_access", INSTANCE)
            self.assertEqual(len(records), 4)
            self.assertEqual({e.category for e in records}, {"door_unlock","visitor_call","unsupported"})
            self.assertTrue(all(e.direction=="unknown" for e in records))
            self.assertTrue(all(all(ref.kind!="actor" for ref in e.references) for e in records))
            self.assertEqual(result["health"]["unclassified_events"], 1)
            self.assertNotIn("DO_NOT_PRINT", json.dumps(result))
            self.assertNotIn("future.source.type", json.dumps(result))

    def test_changed_stored_event_stops_progress(self):
        reader = History(source_hit("a",15))
        with EventStore(self.path) as store:
            self.poll(store, reader, start=START)
            reader.hits[0]["_source"]["event"]["result"] = "BLOCKED"
            with self.assertRaisesRegex(BridgeError, "^conflicting_stored_event$"):
                self.poll(store, reader)
            self.assertEqual(store.records("unifi_access", INSTANCE)[0].outcome, "access")
            self.assertEqual(store.source("unifi_access", INSTANCE)["checkpoint_utc"], "2026-10-25T01:00:00.000Z")

    def test_health_reports_stale_checkpoint_and_buffer_threshold(self):
        with EventStore(self.path) as store:
            self.poll(store, History(source_hit("a",15)), start=START)
            health = store.health("unifi_access", INSTANCE, NOW, stale_seconds=60, buffer_limit=1)
            self.assertIn("stale_checkpoint", health["alerts"])
            self.assertIn("buffer_threshold", health["alerts"])
            self.assertNotIn(INSTANCE, json.dumps(health))

    def test_first_start_required_and_idle_does_not_query(self):
        with EventStore(self.path) as store:
            with self.assertRaisesRegex(BridgeError, "^initial_start_required$"):
                self.poll(store, History())
            reader = History()
            result = self.poll(store, reader, start=NOW)
            self.assertTrue(result["idle"])
            self.assertEqual(reader.calls, [])
            self.assertIn("never_collected", result["health"]["alerts"])

    def test_history_floor_clips_reconciliation_without_skipping_progress(self):
        reader = History(source_hit("a",15), source_hit("b",75))
        with EventStore(self.path) as store:
            self.poll(store, reader, start=START)
            reader.calls.clear()
            result = self.poll(store, reader, history_floor=START+timedelta(minutes=30))
            self.assertTrue(result["complete"])
            self.assertTrue(all(w.start>=START+timedelta(minutes=30) for w,_,_ in reader.calls))
            self.assertEqual(result["health"]["buffered_events"], 2)

    def test_idle_persists_operator_history_assertion(self):
        with EventStore(self.path) as store:
            result = self.poll(store, History(), start=NOW, history_floor=START)
            self.assertTrue(result["idle"])
            self.assertEqual(result["health"]["history_coverage"], "operator_asserted")

    def test_poll_options_reject_unsafe_bounds(self):
        for changes in ({"overlap_seconds":0},{"window_seconds":True},{"page_size":1001},
                        {"reconcile_seconds":1,"overlap_seconds":2},{"settle_seconds":-1},
                        {"window_seconds":10**100}):
            with self.subTest(changes=changes),self.assertRaises(BridgeError):
                PollOptions(**changes)

    def test_backward_collection_clock_stops_progress_and_alerts(self):
        reader = History(source_hit("a",15))
        with EventStore(self.path) as store:
            self.poll(store,reader,start=START)
            reader.calls.clear()
            with self.assertRaisesRegex(BridgeError,"^clock_regression$"):
                self.poll(store,reader,now=NOW-timedelta(seconds=1))
            self.assertEqual(reader.calls,[])
            health=store.health("unifi_access",INSTANCE,NOW-timedelta(seconds=1))
            self.assertIn("clock_regression",health["alerts"])
            self.assertEqual(health["checkpoint_utc"],"2026-10-25T01:00:00.000Z")

    def test_auth_and_rate_limit_fail_once_and_leave_checkpoint_unchanged(self):
        class Refused:
            calls = 0
            def fetch_page(self,*args):
                self.calls += 1
                raise ReadError(code)
        with EventStore(self.path) as store:
            for code in ("unauthenticated","forbidden","rate_limited"):
                reader = Refused()
                with self.subTest(code=code),self.assertRaises(ReadError):
                    self.poll(store,reader,start=START)
                self.assertEqual(reader.calls,1)
                health = store.health("unifi_access",INSTANCE,NOW)
                self.assertEqual(health["last_error"],code)
                self.assertEqual(health["checkpoint_utc"],"2026-10-25T00:00:00.000Z")

    def test_future_initial_start_does_not_register_source(self):
        reader = History()
        with EventStore(self.path) as store:
            with self.assertRaisesRegex(BridgeError, "^invalid_collection_start$"):
                self.poll(store, reader, start=NOW+timedelta(seconds=1))
            self.assertIsNone(store.source("unifi_access", INSTANCE))
            self.assertEqual(reader.calls, [])

    def test_clock_rollback_after_failure_blocks_repeated_attempts_until_recovered(self):
        reader = History(source_hit("a", 15))
        reader.fail = lambda w, n: True
        with EventStore(self.path) as store:
            with self.assertRaises(ReadError):
                self.poll(store, reader, start=START)
        with EventStore(self.path, create=False) as store:
            reader.fail = None
            reader.calls.clear()
            for seconds in (10, 5, 1):
                earlier = NOW-timedelta(seconds=seconds)
                with self.subTest(seconds=seconds):
                    with self.assertRaisesRegex(BridgeError, "^clock_regression$"):
                        self.poll(store, reader, now=earlier)
                    health = store.health("unifi_access", INSTANCE, earlier)
                    self.assertIn("clock_regression", health["alerts"])
                    self.assertEqual(read_utc(health["last_attempt_utc"]), NOW)
                    self.assertEqual(read_utc(health["checkpoint_utc"]), START)
                    self.assertEqual(health["buffered_events"], 0)
            self.assertEqual(reader.calls, [])
            recovered = self.poll(store, reader)
            self.assertEqual(recovered["inserted_events"], 1)
            self.assertEqual(recovered["health"]["consecutive_failures"], 0)
            self.assertNotIn("clock_regression", recovered["health"]["alerts"])
