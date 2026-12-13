"""Temporary databases and synthetic records only; real process-crash tests."""

from dataclasses import replace
from contextlib import closing
from datetime import timedelta
import os
from pathlib import Path
import subprocess
import sqlite3
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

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

    def test_failed_rollback_keeps_original_error(self):
        class RollbackFails:
            def __init__(self, connection):
                self.connection = connection

            @property
            def in_transaction(self):
                return self.connection.in_transaction

            def execute(self, sql, *args):
                if sql == "ROLLBACK":
                    raise sqlite3.OperationalError("DO_NOT_PRINT")
                return self.connection.execute(sql, *args)

        with self.initialized() as store:
            real = store.connection
            store.connection = RollbackFails(real)
            try:
                with self.assertRaisesRegex(StoreError, "^checkpoint_conflict$"):
                    store.commit_batch(KIND, INSTANCE, END, END+timedelta(hours=1), [record()], NOW)
            finally:
                store.connection = real
                if real.in_transaction:
                    real.execute("ROLLBACK")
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
        # mkdir's mode is filtered by the caller's umask. This fixture must be
        # public even under 077 so it exercises the directory rejection path.
        public.chmod(0o755)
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

    def test_hardlinked_state_cannot_bypass_active_collector_lock(self):
        alias = Path(self.tmp.name)/"alias.sqlite"
        with self.initialized() as store:
            # Make the committed schema visible in the database itself. Without
            # the link check, the alias opens a second SQLite connection with
            # different WAL/SHM and advisory-lock paths for this same inode.
            store.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            os.link(self.path, alias)
            with self.assertRaisesRegex(StoreError, "^insecure_state_file$"):
                EventStore(alias)
            self.assertEqual(store.source(KIND, INSTANCE)["checkpoint_utc"],
                             "2026-10-25T00:00:00.000Z")
            self.assertEqual(store.commit_batch(KIND, INSTANCE, START, END, [record()], NOW), 1)
            self.assertEqual(store.records(KIND, INSTANCE), (record(),))

    def test_hardlinked_lock_is_rejected_without_changing_original_file(self):
        original = Path(self.tmp.name)/"original"
        original.write_bytes(b"DO_NOT_MODIFY")
        original.chmod(0o640)
        os.link(original, str(self.path)+".lock")
        with self.assertRaisesRegex(StoreError, "^invalid_state_file$"):
            EventStore(self.path)
        self.assertEqual(original.stat().st_mode & 0o777, 0o640)
        self.assertEqual(original.read_bytes(), b"DO_NOT_MODIFY")
        self.assertFalse(self.path.exists())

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
        with closing(sqlite3.connect(self.path, isolation_level=None)) as connection:
            connection.execute("CREATE TABLE sources(kind,instance,checkpoint_utc,last_error)")
            connection.execute("CREATE TABLE events(kind,instance,event_id,record_json,content_hash)")
            connection.execute("PRAGMA user_version=1")
        self.path.chmod(0o600)
        with self.assertRaisesRegex(StoreError,"^unknown_state_schema$"):
            EventStore(self.path)
        with closing(sqlite3.connect(self.path, isolation_level=None)) as connection:
            self.assertEqual(len(connection.execute("PRAGMA table_info(sources)").fetchall()),4)

    def test_same_columns_with_missing_storage_constraints_are_rejected(self):
        with self.initialized() as store:
            schemas = {row[0]: row[1] for row in store.connection.execute(
                "SELECT name,sql FROM sqlite_master WHERE type='table'")}
        cases = (
            ("sources", "PRIMARY KEY(kind, instance)", "UNIQUE(kind, instance)"),
            ("events", "PRIMARY KEY(kind, instance, event_id)", "UNIQUE(kind, instance, event_id)"),
            ("events", "ON DELETE CASCADE", "ON DELETE NO ACTION"),
            ("events", "event_id TEXT NOT NULL", "event_id TEXT"),
            ("sources", "checkpoint_utc TEXT NOT NULL", "checkpoint_utc BLOB NOT NULL"),
        )
        for index, (table, before, after) in enumerate(cases):
            path = Path(self.tmp.name)/(str(index)+".sqlite")
            with closing(sqlite3.connect(path, isolation_level=None)) as connection:
                for name, sql in schemas.items():
                    connection.execute(sql.replace(before, after) if name == table else sql)
                connection.execute("PRAGMA user_version=1")
            path.chmod(0o600)
            with self.subTest(constraint=before):
                with self.assertRaisesRegex(StoreError, "^unknown_state_schema$"):
                    EventStore(path, create=False)
                with closing(sqlite3.connect(path)) as connection:
                    self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0], "delete")
                    self.assertIn(after, connection.execute(
                        "SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0])

    def test_unknown_database_versions_are_rejected_without_rewriting_state(self):
        for version in (-1, 2, 99):
            path = Path(self.tmp.name)/("version"+str(version)+".sqlite")
            with closing(sqlite3.connect(path, isolation_level=None)) as connection:
                connection.execute("PRAGMA user_version="+str(version))
                connection.execute("CREATE TABLE sentinel(value TEXT)")
                connection.execute("INSERT INTO sentinel VALUES ('synthetic')")
            path.chmod(0o600)
            with self.subTest(version=version):
                with self.assertRaisesRegex(StoreError, "^unsupported_state_version$"):
                    EventStore(path, create=False)
                with closing(sqlite3.connect(path)) as connection:
                    self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], version)
                    self.assertEqual(connection.execute("SELECT value FROM sentinel").fetchone()[0], "synthetic")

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

    def test_backup_preserves_committed_wal_records_and_all_source_state(self):
        snapshot = Path(self.tmp.name)/"backups"/"snapshot.sqlite"
        with self.initialized() as store:
            store.commit_batch(KIND, INSTANCE, START, END, [record()], NOW)
            store.ensure_source(KIND, "other", START)
            store.set_history_floor(KIND, INSTANCE, START)
            store.record_failure(KIND, INSTANCE, "transport_error", NOW,
                                 page=2, records=1, phase="reconciliation")
            expected = dict(store.source(KIND, INSTANCE))
            store.backup(snapshot)
            self.assertEqual(snapshot.stat().st_mode & 0o777, 0o600)
            self.assertEqual(snapshot.parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual(list(snapshot.parent.iterdir()), [snapshot])
            # Later source changes must not change the snapshot.
            store.forget_source(KIND, INSTANCE)
        with EventStore(snapshot, create=False) as restored:
            self.assertEqual(dict(restored.source(KIND, INSTANCE)), expected)
            self.assertIsNotNone(restored.source(KIND, "other"))
            self.assertEqual(restored.records(KIND, INSTANCE), (record(),))
            restored.commit_batch(KIND, INSTANCE, END, END+timedelta(hours=1),
                                  [record(), record("new")], NOW)
            self.assertEqual(len(restored.records(KIND, INSTANCE)), 2)
            self.assertIsNone(restored.health(KIND, INSTANCE, NOW)["last_error"])

    def test_backup_refuses_existing_files_symlinks_and_public_directory(self):
        target = Path(self.tmp.name)/"existing.sqlite"
        target.write_bytes(b"DO_NOT_OVERWRITE")
        link = Path(self.tmp.name)/"link.sqlite"
        link.symlink_to(Path(self.tmp.name)/"missing.sqlite")
        public = Path(self.tmp.name)/"public"
        public.mkdir(mode=0o755)
        public.chmod(0o755)
        with self.initialized() as store:
            for path in (target, link, self.path):
                with self.subTest(path=path), self.assertRaisesRegex(StoreError, "^backup_already_exists$"):
                    store.backup(path)
            with self.assertRaisesRegex(StoreError, "^insecure_state_directory$"):
                store.backup(public/"snapshot.sqlite")
        self.assertEqual(target.read_bytes(), b"DO_NOT_OVERWRITE")
        self.assertTrue(link.is_symlink())
        self.assertFalse((public/"snapshot.sqlite").exists())

    def test_backup_failure_does_not_publish_partial_snapshot(self):
        snapshot = Path(self.tmp.name)/"snapshot.sqlite"
        with self.initialized() as store:
            with patch("attendance_bridge.store.os.fsync", side_effect=OSError("DO_NOT_PRINT")):
                with self.assertRaisesRegex(StoreError, "^backup_failed$"):
                    store.backup(snapshot)
            self.assertFalse(snapshot.exists())
            self.assertEqual(list(Path(self.tmp.name).glob(".bridge-backup-*")), [])
            self.assertIsNotNone(store.source(KIND, INSTANCE))

    def test_backup_syncs_directory_entry_or_publishes_nothing(self):
        snapshot = Path(self.tmp.name)/"snapshot.sqlite"
        real_fsync = os.fsync
        synced = []

        def record_fsync(descriptor):
            synced.append(stat.S_ISDIR(os.fstat(descriptor).st_mode))
            real_fsync(descriptor)

        def fail_directory(descriptor):
            if stat.S_ISDIR(os.fstat(descriptor).st_mode):
                raise OSError("DO_NOT_PRINT")
            real_fsync(descriptor)

        with self.initialized() as store:
            with patch("attendance_bridge.store.os.fsync", side_effect=fail_directory):
                with self.assertRaisesRegex(StoreError, "^backup_failed$"):
                    store.backup(snapshot)
            self.assertFalse(snapshot.exists())
            self.assertEqual(list(Path(self.tmp.name).glob(".bridge-backup-*")), [])
            with patch("attendance_bridge.store.os.fsync", side_effect=record_fsync):
                store.backup(snapshot)
        self.assertEqual(synced, [False, True])
        self.assertEqual(snapshot.stat().st_nlink, 1)

    def test_backup_refuses_active_transaction(self):
        snapshot = Path(self.tmp.name)/"snapshot.sqlite"
        with self.initialized() as store:
            with store.transaction():
                with self.assertRaisesRegex(StoreError, "^backup_during_transaction$"):
                    store.backup(snapshot)
            self.assertFalse(snapshot.exists())
