"""Private local SQLite state; batches and checkpoints commit together."""

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile

from .errors import BridgeError
from .events import BridgeEvent, format_utc, identifier, read_utc, utc


class StoreError(BridgeError):
    pass


def fingerprint(event):
    value = event.to_dict()
    # Re-observation time changes on replay; source content must not change.
    del value["time"]["collected_at"]
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode()).hexdigest()


class EventStore:
    """One collector per local state file, protected by an advisory OS lock.

    The parent directory must be private and owned by the running account.
    Network filesystems and multiple hosts are not supported.
    """

    def __init__(self, path, *, create=True):
        self.connection = None
        self._lock_fd = None
        path = Path(path).absolute()
        try:
            if not create and not path.exists():
                raise StoreError("state_not_found")
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            parent = path.parent.stat()
            if parent.st_uid != os.geteuid() or parent.st_mode & 0o077:
                raise StoreError("insecure_state_directory")
            lock_path = str(path) + ".lock"
            self._lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            lock_info = os.fstat(self._lock_fd)
            if not stat.S_ISREG(lock_info.st_mode) or lock_info.st_nlink != 1:
                raise StoreError("invalid_state_file")
            os.fchmod(self._lock_fd, 0o600)
            try:
                fcntl.flock(self._lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise StoreError("collector_busy") from None
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
                os.close(fd)
            except FileExistsError:
                info = path.lstat()
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or info.st_uid != os.geteuid()
                        or info.st_mode & 0o077):
                    raise StoreError("insecure_state_file")
            self.connection = sqlite3.connect(str(path), timeout=5, isolation_level=None)
            self.connection.row_factory = sqlite3.Row
            self.connection.execute("PRAGMA foreign_keys = ON")
            version = self.connection.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1):
                raise StoreError("unsupported_state_version")
            if version == 0 and not create:
                raise StoreError("unknown_state_schema")
            if version == 0 and self.connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' LIMIT 1").fetchone():
                raise StoreError("unknown_state_schema")
            if version == 1:
                for table, required in (
                    ("sources", {"kind", "instance", "start_utc", "checkpoint_utc", "last_success_utc",
                                 "last_reconciled_utc", "last_attempt_utc", "last_error", "failed_page",
                                 "records_before_failure", "failure_phase", "consecutive_failures",
                                 "history_floor_utc", "history_gap"}),
                    ("events", {"kind", "instance", "event_id", "occurred_utc", "collected_utc",
                                "last_seen_utc", "category", "record_json", "content_hash"}),
                ):
                    columns = {row[1]: row for row in self.connection.execute("PRAGMA table_info("+table+")")}
                    primary_key = tuple(row[1] for row in sorted(columns.values(), key=lambda row: row[5]) if row[5])
                    expected_key = ("kind", "instance") if table == "sources" else ("kind", "instance", "event_id")
                    if required != columns.keys() or primary_key != expected_key:
                        raise StoreError("unknown_state_schema")
                    integer_columns = {"failed_page", "records_before_failure", "consecutive_failures", "history_gap"}
                    nonnullable = ({"kind", "instance", "start_utc", "checkpoint_utc",
                                    "consecutive_failures", "history_gap"} if table == "sources" else required)
                    for name, column in columns.items():
                        expected_type = "INTEGER" if name in integer_columns else "TEXT"
                        if column[2].upper() != expected_type or bool(column[3]) != (name in nonnullable):
                            raise StoreError("unknown_state_schema")
                source_keys = self.connection.execute("PRAGMA foreign_key_list(sources)").fetchall()
                event_keys = self.connection.execute("PRAGMA foreign_key_list(events)").fetchall()
                expected_foreign_key = [(0, 0, "sources", "kind", "kind", "NO ACTION", "CASCADE", "NONE"),
                                        (0, 1, "sources", "instance", "instance", "NO ACTION", "CASCADE", "NONE")]
                if source_keys or [tuple(row) for row in event_keys] != expected_foreign_key:
                    raise StoreError("unknown_state_schema")
            self.connection.execute("PRAGMA journal_mode = WAL")
            self.connection.execute("PRAGMA synchronous = FULL")
            self.connection.execute("PRAGMA secure_delete = ON")
            if version == 0:
                with self.transaction():
                    self.connection.execute("""CREATE TABLE sources (
                        kind TEXT NOT NULL, instance TEXT NOT NULL,
                        start_utc TEXT NOT NULL, checkpoint_utc TEXT NOT NULL,
                        last_success_utc TEXT, last_reconciled_utc TEXT,
                        last_attempt_utc TEXT, last_error TEXT,
                        failed_page INTEGER, records_before_failure INTEGER, failure_phase TEXT,
                        consecutive_failures INTEGER NOT NULL DEFAULT 0,
                        history_floor_utc TEXT, history_gap INTEGER NOT NULL DEFAULT 0,
                        PRIMARY KEY(kind, instance))""")
                    self.connection.execute("""CREATE TABLE events (
                        kind TEXT NOT NULL, instance TEXT NOT NULL, event_id TEXT NOT NULL,
                        occurred_utc TEXT NOT NULL, collected_utc TEXT NOT NULL,
                        last_seen_utc TEXT NOT NULL, category TEXT NOT NULL,
                        content_hash TEXT NOT NULL, record_json TEXT NOT NULL,
                        PRIMARY KEY(kind, instance, event_id),
                        FOREIGN KEY(kind, instance) REFERENCES sources(kind, instance)
                        ON DELETE CASCADE)""")
                    self.connection.execute("CREATE INDEX events_retention ON events(collected_utc)")
                    self.connection.execute("PRAGMA user_version = 1")
        except BaseException as exc:
            self.close()
            if isinstance(exc, (OSError, sqlite3.Error)):
                raise StoreError("state_open_failed") from None
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        try:
            if self.connection is not None:
                self.connection.close()
        finally:
            self.connection = None
            if self._lock_fd is not None:
                os.close(self._lock_fd)
                self._lock_fd = None

    @contextmanager
    def transaction(self):
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            yield
            self.connection.execute("COMMIT")
        except BaseException as exc:
            if self.connection.in_transaction:
                try:
                    self.connection.execute("ROLLBACK")
                except sqlite3.Error:
                    # Report the original failure; SQLite discards an open
                    # transaction when the connection closes or reopens.
                    pass
            if isinstance(exc, sqlite3.Error):
                raise StoreError("state_write_failed") from None
            raise

    def source(self, kind, instance):
        return self.connection.execute(
            "SELECT * FROM sources WHERE kind=? AND instance=?", (kind, instance)).fetchone()

    def ensure_source(self, kind, instance, start=None):
        identifier(kind)
        identifier(instance)
        state = self.source(kind, instance)
        if state:
            if start is not None and format_utc(start) != state["start_utc"]:
                raise StoreError("source_start_mismatch")
            return state
        if start is None:
            raise StoreError("initial_start_required")
        start = utc(start)
        if start.microsecond:
            raise StoreError("invalid_collection_start")
        with self.transaction():
            self.connection.execute(
                "INSERT INTO sources(kind,instance,start_utc,checkpoint_utc) VALUES (?,?,?,?)",
                (kind, instance, format_utc(start), format_utc(start)))
        return self.source(kind, instance)

    def commit_batch(self, kind, instance, expected_checkpoint, end, records, now,
                     *, reconciled=False, history_floor=None):
        """No event or checkpoint from this batch survives a failed transaction."""
        expected, checkpoint, observed = map(format_utc, (expected_checkpoint, end, now))
        if end <= expected_checkpoint or end > now or end.microsecond:
            raise StoreError("invalid_checkpoint")
        inserted = 0
        with self.transaction():
            state = self.source(kind, instance)
            if not state or state["checkpoint_utc"] != expected:
                raise StoreError("checkpoint_conflict")
            for record in records:
                if not isinstance(record, BridgeEvent) or record.key[:2] != (kind, instance):
                    raise StoreError("source_scope_mismatch")
                if not read_utc(state["start_utc"]) <= record.occurred_at <= end:
                    raise StoreError("event_outside_checkpoint")
                content_hash = fingerprint(record)
                previous = self.connection.execute(
                    "SELECT content_hash FROM events WHERE kind=? AND instance=? AND event_id=?",
                    record.key).fetchone()
                if previous:
                    if previous["content_hash"] != content_hash:
                        raise StoreError("conflicting_stored_event")
                    self.connection.execute("""UPDATE events SET last_seen_utc=MAX(last_seen_utc,?)
                        WHERE kind=? AND instance=? AND event_id=?""", (observed, *record.key))
                else:
                    self.connection.execute("""INSERT INTO events
                        (kind,instance,event_id,occurred_utc,collected_utc,last_seen_utc,
                         category,content_hash,record_json) VALUES (?,?,?,?,?,?,?,?,?)""",
                        (*record.key, format_utc(record.occurred_at), format_utc(record.collected_at),
                         observed, record.category, content_hash, record.to_json()))
                    inserted += 1
            self.connection.execute("""UPDATE sources SET checkpoint_utc=?,last_success_utc=?,
                last_attempt_utc=?,last_error=NULL,failed_page=NULL,records_before_failure=NULL,failure_phase=NULL,
                consecutive_failures=0,history_gap=0,
                last_reconciled_utc=CASE WHEN ? THEN ? ELSE last_reconciled_utc END,
                history_floor_utc=COALESCE(?,history_floor_utc) WHERE kind=? AND instance=?""",
                (checkpoint, observed, observed, int(reconciled), observed,
                 format_utc(history_floor) if history_floor is not None else None, kind, instance))
        return inserted

    def set_history_floor(self, kind, instance, value):
        with self.transaction():
            self.connection.execute("UPDATE sources SET history_floor_utc=? WHERE kind=? AND instance=?",
                                    (format_utc(value), kind, instance))

    def record_failure(self, kind, instance, code, now, *, page=None, records=None,
                       history_floor=None, phase="collection"):
        # Codes originate from fixed program branches, not remote exception bodies.
        if not isinstance(code, str) or not code.isascii() or not code.replace("_", "").isalnum():
            code = "collection_failed"
        if phase not in ("setup", "history", "collection", "reconciliation", "normalization", "persistence"):
            phase = "collection"
        with self.transaction():
            self.connection.execute("""UPDATE sources SET
                last_attempt_utc=MAX(COALESCE(last_attempt_utc,?),?),last_error=?,
                failed_page=?,records_before_failure=?,failure_phase=?,consecutive_failures=consecutive_failures+1,
                history_gap=CASE WHEN ?='source_history_gap' THEN 1 ELSE history_gap END,
                history_floor_utc=COALESCE(?,history_floor_utc) WHERE kind=? AND instance=?""",
                (format_utc(now), format_utc(now), code, page, records, phase, code,
                 format_utc(history_floor) if history_floor is not None else None, kind, instance))

    def records(self, kind, instance, *, limit=1000):
        """Explicit library read of sensitive records; never used by diagnostic stdout."""
        if type(limit) is not int or not 1 <= limit <= 100000:
            raise StoreError("invalid_record_limit")
        rows = self.connection.execute("""SELECT record_json FROM events
            WHERE kind=? AND instance=? ORDER BY occurred_utc,event_id LIMIT ?""",
            (kind, instance, limit))
        return tuple(BridgeEvent.from_json(row["record_json"]) for row in rows)

    def health(self, kind, instance, now, *, stale_seconds=3600, buffer_limit=10000):
        state = self.source(kind, instance)
        if state is None:
            raise StoreError("source_not_found")
        if any(type(v) is not int or v < 1 for v in (stale_seconds, buffer_limit)):
            raise StoreError("invalid_health_limits")
        counts = self.connection.execute("""SELECT COUNT(*) AS total,
            SUM(category='unsupported') AS unclassified,MIN(collected_utc) AS oldest
            FROM events WHERE kind=? AND instance=?""", (kind, instance)).fetchone()
        now = utc(now)
        lag = max(0, int((now - read_utc(state["checkpoint_utc"])).total_seconds()))
        alerts = []
        if state["last_success_utc"] is None:
            alerts.append("never_collected")
        if state["last_error"]:
            alerts.append("collection_failure")
        if any(state[field] and now < read_utc(state[field])
               for field in ("last_success_utc", "last_attempt_utc")):
            alerts.append("clock_regression")
        if lag > stale_seconds:
            alerts.append("stale_checkpoint")
        if counts["total"] >= buffer_limit:
            alerts.append("buffer_threshold")
        if state["history_gap"]:
            alerts.append("source_history_gap")
        return {
            "checkpoint_utc": state["checkpoint_utc"], "checkpoint_lag_seconds": lag,
            "last_success_utc": state["last_success_utc"],
            "last_attempt_utc": state["last_attempt_utc"], "last_error": state["last_error"],
            "failed_page": state["failed_page"],
            "failure_phase": state["failure_phase"],
            "records_before_failure": state["records_before_failure"],
            "consecutive_failures": state["consecutive_failures"],
            "buffered_events": counts["total"], "unclassified_events": counts["unclassified"] or 0,
            "oldest_collected_age_seconds": max(0, int((now-read_utc(counts["oldest"])).total_seconds()))
                if counts["oldest"] else None,
            "history_coverage": "operator_asserted" if state["history_floor_utc"] else "unknown",
            "history_floor_utc": state["history_floor_utc"], "alerts": alerts,
        }

    def backup(self, path):
        """Publish a checked, standalone snapshot without replacing any file.

        The caller holds this store's process lock for the entire operation.
        Only a complete snapshot is linked to the requested destination.
        """
        if self.connection.in_transaction:
            raise StoreError("backup_during_transaction")
        path = Path(path).absolute()
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            parent = path.parent.stat()
            if parent.st_uid != os.geteuid() or parent.st_mode & 0o077:
                raise StoreError("insecure_state_directory")
            if os.path.lexists(path):
                raise StoreError("backup_already_exists")
            with tempfile.TemporaryDirectory(prefix=".bridge-backup-", dir=path.parent) as temporary:
                snapshot = Path(temporary)/"snapshot.sqlite"
                descriptor = os.open(snapshot, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
                os.close(descriptor)
                target = sqlite3.connect(snapshot, isolation_level=None)
                try:
                    self.connection.backup(target)
                    # The published snapshot must not depend on WAL sidecars.
                    mode = target.execute("PRAGMA journal_mode = DELETE").fetchone()[0]
                    checks = target.execute("PRAGMA quick_check").fetchall()
                    if (mode != "delete" or checks != [("ok",)]
                            or target.execute("PRAGMA foreign_key_check").fetchone()):
                        raise StoreError("backup_validation_failed")
                finally:
                    target.close()
                with snapshot.open("rb") as stream:
                    os.fsync(stream.fileno())
                # A hard link publishes atomically and fails if a target appeared.
                os.link(snapshot, path)
                # Persist the new directory entry before reporting success; a
                # failed backup publishes nothing.
                try:
                    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(directory)
                    finally:
                        os.close(directory)
                except OSError:
                    try:
                        os.unlink(path)
                    except OSError:
                        pass
                    raise
        except FileExistsError:
            raise StoreError("backup_already_exists") from None
        except (OSError, sqlite3.Error):
            raise StoreError("backup_failed") from None

    def prune(self, before, now):
        """Explicit retention by first collection time, without rewinding checkpoints."""
        if utc(before) > utc(now):
            raise StoreError("invalid_retention_cutoff")
        with self.transaction():
            count = self.connection.execute(
                "DELETE FROM events WHERE collected_utc < ?", (format_utc(before),)).rowcount
        self.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return count

    def forget_source(self, kind, instance):
        with self.transaction():
            count = self.connection.execute(
                "SELECT COUNT(*) FROM events WHERE kind=? AND instance=?", (kind, instance)).fetchone()[0]
            deleted = self.connection.execute(
                "DELETE FROM sources WHERE kind=? AND instance=?", (kind, instance)).rowcount
            if not deleted:
                raise StoreError("source_not_found")
        self.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return count
