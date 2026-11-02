"""Temporary databases and synthetic records only; real process-crash tests."""

from dataclasses import replace
from datetime import timedelta
import os
from pathlib import Path
import subprocess
import sqlite3
import sys
import tempfile
import unittest

from attendance_bridge.access_logs import parse_time
from attendance_bridge.store import EventStore, StoreError
from tests.test_events import record


START = parse_time("2026-10-25T00:00:00Z")
END = START + timedelta(hours=1)
NOW = START + timedelta(hours=4)
KIND, INSTANCE = "unifi_access", "synthetic-console"


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "state.sqlite"

    def initialized(self):
        store = EventStore(self.path)
        store.ensure_source(KIND, INSTANCE, START)
        return store

    def test_commit_survives_close_and_reopen(self):
        with self.initialized() as store:
            self.assertEqual(store.commit_batch(KIND, INSTANCE, START, END, [record()], NOW), 1)
        with EventStore(self.path, create=False) as store:
            self.assertEqual(store.source(KIND, INSTANCE)["checkpoint_utc"], "2026-10-25T01:00:00.000Z")
            self.assertEqual(store.records(KIND, INSTANCE), (record(),))
            self.assertEqual(store.health(KIND, INSTANCE, NOW)["buffered_events"], 1)

    def test_duplicate_preserves_first_collection_time(self):
        with self.initialized() as store:
            store.commit_batch(KIND, INSTANCE, START, END, [record()], NOW)
            later = replace(record(), collected_at=NOW + timedelta(hours=1))
            count = store.commit_batch(KIND, INSTANCE, END, END+timedelta(hours=1), [later], NOW+timedelta(hours=1))
            self.assertEqual(count, 0)
            self.assertEqual(store.records(KIND, INSTANCE)[0].collected_at, NOW)

    def test_conflict_rolls_back_new_records_and_checkpoint(self):
        with self.initialized() as store:
            store.commit_batch(KIND, INSTANCE, START, END, [record()], NOW)
            bad = replace(record(), source_result="BLOCKED", outcome="blocked")
            with self.assertRaisesRegex(StoreError, "^conflicting_stored_event$"):
                store.commit_batch(KIND, INSTANCE, END, END+timedelta(hours=1),
                                   [record("new"), bad], NOW)
            self.assertEqual(len(store.records(KIND, INSTANCE)), 1)
            self.assertEqual(store.source(KIND, INSTANCE)["checkpoint_utc"], "2026-10-25T01:00:00.000Z")

    def test_database_write_failure_rolls_back_entire_batch(self):
        with self.initialized() as store:
            store.connection.execute("""CREATE TRIGGER fail_checkpoint BEFORE UPDATE ON sources
                BEGIN SELECT RAISE(ABORT,'DO_NOT_PRINT'); END""")
            with self.assertRaisesRegex(StoreError, "^state_write_failed$"):
                store.commit_batch(KIND, INSTANCE, START, END, [record()], NOW)
            self.assertEqual(store.records(KIND, INSTANCE), ())
            self.assertEqual(store.source(KIND, INSTANCE)["checkpoint_utc"], "2026-10-25T00:00:00.000Z")

    def test_scope_and_checkpoint_mismatches_do_not_write(self):
        with self.initialized() as store:
            for expected, records, code in (
                (START+timedelta(minutes=30), [record()], "checkpoint_conflict"),
                (START, [replace(record(), source_instance="other")], "source_scope_mismatch"),
                (START, [replace(record(), occurred_at=END+timedelta(seconds=1))], "event_outside_checkpoint"),
            ):
                with self.subTest(code=code), self.assertRaisesRegex(StoreError, "^"+code+"$"):
                    store.commit_batch(KIND, INSTANCE, expected, END, records, NOW)
            self.assertEqual(store.records(KIND, INSTANCE), ())
            with self.assertRaisesRegex(StoreError, "^source_start_mismatch$"):
                store.ensure_source(KIND, INSTANCE, END)

    def test_same_id_is_scoped_by_source_instance(self):
        with self.initialized() as store:
            store.ensure_source(KIND, "other", START)
            store.commit_batch(KIND, INSTANCE, START, END, [record()], NOW)
            store.commit_batch(KIND, "other", START, END,
                               [replace(record(), source_instance="other")], NOW)
            self.assertEqual(len(store.records(KIND, INSTANCE)), 1)
            self.assertEqual(len(store.records(KIND, "other")), 1)

    def test_permissions_and_lock_enforcement(self):
        with self.initialized():
            for path in (self.path, Path(str(self.path)+".lock"), Path(str(self.path)+"-wal")):
                if path.exists():
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            script = """import sys
from attendance_bridge.store import EventStore,StoreError
try:
    EventStore(sys.argv[1])
except StoreError as exc:
    print(exc.code)
"""
            child = subprocess.run([sys.executable, "-c", script, str(self.path)], capture_output=True, text=True, timeout=10)
            self.assertEqual(child.returncode, 0, child.stderr)
            self.assertEqual(child.stdout.strip(), "collector_busy")
        with EventStore(self.path):
            pass

    def test_insecure_paths_and_foreign_schema_are_rejected(self):
        public = Path(self.tmp.name)/"public"
        public.mkdir(mode=0o755)
        with self.assertRaisesRegex(StoreError, "^insecure_state_directory$"):
            EventStore(public/"state.sqlite")
        self.path.write_text("not a database")
        self.path.chmod(0o644)
        with self.assertRaisesRegex(StoreError, "^insecure_state_file$"):
            EventStore(self.path)
        link = Path(self.tmp.name)/"linked.sqlite"
        link.symlink_to(self.path)
        with self.assertRaisesRegex(StoreError, "^insecure_state_file$"):
            EventStore(link)

    def test_retention_uses_first_collection_time_and_forgetting_is_scoped(self):
        with self.initialized() as store:
            old = record("old", collected=NOW)
            late = record("late", collected=NOW+timedelta(days=2))
            store.commit_batch(KIND, INSTANCE, START, END, [old], NOW)
            store.commit_batch(KIND, INSTANCE, END, END+timedelta(hours=1),
                               [late], NOW+timedelta(days=2))
            self.assertEqual(store.prune(NOW+timedelta(days=1), NOW+timedelta(days=2)), 1)
            self.assertEqual([e.source_event_id for e in store.records(KIND, INSTANCE)], ["late"])
            self.assertEqual(store.source(KIND, INSTANCE)["checkpoint_utc"], "2026-10-25T02:00:00.000Z")
            with self.assertRaisesRegex(StoreError, "^invalid_retention_cutoff$"):
                store.prune(NOW+timedelta(seconds=1), NOW)
            store.ensure_source(KIND, "other", START)
            self.assertEqual(store.forget_source(KIND, INSTANCE), 1)
            self.assertIsNone(store.source(KIND, INSTANCE))
            self.assertIsNotNone(store.source(KIND, "other"))

    def test_foreign_database_with_same_user_version_is_not_repurposed(self):
        with sqlite3.connect(self.path) as connection:
            connection.execute("CREATE TABLE sources(kind,instance,checkpoint_utc,last_error)")
            connection.execute("CREATE TABLE events(kind,instance,event_id,record_json,content_hash)")
            connection.execute("PRAGMA user_version=1")
        self.path.chmod(0o600)
        with self.assertRaisesRegex(StoreError,"^unknown_state_schema$"):
            EventStore(self.path)
        with sqlite3.connect(self.path) as connection:
            self.assertEqual(len(connection.execute("PRAGMA table_info(sources)").fetchall()),4)

    def test_process_exit_before_and_after_commit(self):
        script = """import os,sys
from attendance_bridge.store import EventStore
from tests.test_store import START,END,NOW,KIND,INSTANCE
from tests.test_events import record
class BeforeCommit:
    def __init__(self,connection): self.connection=connection
    def __getattr__(self,name): return getattr(self.connection,name)
    def execute(self,sql,*args):
        if sql=='COMMIT': os._exit(23)
        return self.connection.execute(sql,*args)
with EventStore(sys.argv[1]) as store:
    if sys.argv[2]=='before': store.connection=BeforeCommit(store.connection)
    store.commit_batch(KIND,INSTANCE,START,END,[record()],NOW)
    os._exit(23)
"""
        for mode in ("before", "after"):
            path = Path(self.tmp.name)/(mode+".sqlite")
            with EventStore(path) as store:
                store.ensure_source(KIND, INSTANCE, START)
            child = subprocess.run([sys.executable, "-c", script, str(path), mode], capture_output=True, text=True, timeout=10)
            self.assertEqual(child.returncode, 23, child.stderr)
            with EventStore(path, create=False) as store:
                expected = 0 if mode == "before" else 1
                self.assertEqual(len(store.records(KIND, INSTANCE)), expected)
                self.assertEqual(store.source(KIND, INSTANCE)["checkpoint_utc"],
                                 "2026-10-25T0" + ("0" if mode=="before" else "1") + ":00:00.000Z")
