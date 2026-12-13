"""Bounded historical polling; no daemon, destination or attendance policy."""

from dataclasses import dataclass
from datetime import timedelta
import sqlite3

from .access_logs import CollectionError, Window, collect
from .errors import BridgeError
from .events import read_utc, utc
from .normalization import from_access


@dataclass(frozen=True)
class PollOptions:
    window_seconds: int = 3600
    overlap_seconds: int = 60
    reconcile_seconds: int = 86400
    reconcile_interval_seconds: int = 86400
    settle_seconds: int = 30
    page_size: int = 100
    max_pages: int = 1000
    max_records: int = 100000

    def __post_init__(self):
        positive = (self.window_seconds, self.overlap_seconds, self.reconcile_seconds,
                    self.reconcile_interval_seconds, self.page_size, self.max_pages, self.max_records)
        seconds = (self.window_seconds, self.overlap_seconds, self.reconcile_seconds,
                   self.reconcile_interval_seconds, self.settle_seconds)
        if (any(type(v) is not int or v < 1 for v in positive)
                or type(self.settle_seconds) is not int or self.settle_seconds < 0
                or any(v > 315360000 for v in seconds)
                or self.reconcile_seconds < self.overlap_seconds or self.page_size > 1000):
            raise BridgeError("invalid_poll_options")


def _with_health(result, store, instance, now, limits):
    """A health read must not turn a committed batch into a failed batch."""
    try:
        result["health"] = store.health("unifi_access", instance, now, **limits)
    except (BridgeError, OSError, sqlite3.Error) as exc:
        result["health_error"] = exc.code if isinstance(exc, BridgeError) else "local_state_error"
    return result


def _collect_split(reader, instance, window, options):
    """Collect a reconciliation range, halving it while one query exceeds the limits.

    Parts never shrink below the regular window, so reconciliation is no more
    likely than regular collection to stop progress on the per-query limits.
    Inclusive part boundaries can repeat an event; the store deduplicates it.
    """
    try:
        return [collect(reader, instance, window, page_size=options.page_size,
                        max_pages=options.max_pages, max_records=options.max_records)]
    except CollectionError as exc:
        span = int((window.end - window.start).total_seconds())
        if exc.code != "collection_limit" or span <= options.window_seconds:
            raise
    middle = window.start + timedelta(seconds=span // 2)
    return (_collect_split(reader, instance, Window(window.start, middle), options)
            + _collect_split(reader, instance, Window(middle, window.end), options))


def poll_once(store, reader, instance, now, *, start=None, history_floor=None, options=None,
              stale_seconds=3600, buffer_limit=10000):
    """One bounded step. Fetch all regular/reconciliation pages before one commit."""
    options = PollOptions() if options is None else options
    if not isinstance(options, PollOptions):
        raise BridgeError("invalid_poll_options")
    if any(type(v) is not int or v < 1 for v in (stale_seconds, buffer_limit)):
        raise BridgeError("invalid_health_limits")
    health_limits = {"stale_seconds": stale_seconds, "buffer_limit": buffer_limit}
    now = utc(now)
    kind = "unifi_access"
    if start is not None and utc(start) > now:
        raise BridgeError("invalid_collection_start")
    state = store.ensure_source(kind, instance, start)
    checkpoint = read_utc(state["checkpoint_utc"])
    beginning = read_utc(state["start_utc"])
    if history_floor is not None:
        history_floor = utc(history_floor)
        if history_floor > now or history_floor.microsecond:
            raise BridgeError("invalid_history_floor")
        store.set_history_floor(kind, instance, history_floor)
    elif state["history_floor_utc"]:
        history_floor = read_utc(state["history_floor_utc"])
    phase = "history"
    try:
        if any(state[field] and now < read_utc(state[field])
               for field in ("last_success_utc", "last_attempt_utc")):
            raise BridgeError("clock_regression")
        if history_floor is not None and checkpoint < history_floor:
            raise BridgeError("source_history_gap")
        cutoff = (now - timedelta(seconds=options.settle_seconds)).replace(microsecond=0)
        if checkpoint >= cutoff:
            return _with_health({"complete": True, "idle": True, "inserted_events": 0},
                                store, instance, now, health_limits)
        step = min(options.window_seconds, int((cutoff-checkpoint).total_seconds()))
        end = checkpoint + timedelta(seconds=step)
        floor = history_floor if history_floor is not None else beginning
        window = Window(max(beginning, floor, checkpoint-timedelta(seconds=options.overlap_seconds)), end)
        last_reconciled = state["last_reconciled_utc"]
        reconcile_due = (checkpoint > beginning and (last_reconciled is None or
            (now-read_utc(last_reconciled)).total_seconds() >= options.reconcile_interval_seconds))
        windows = [window]
        if reconcile_due:
            reconciliation_start = max(beginning, floor, checkpoint-timedelta(seconds=options.reconcile_seconds))
            # The normal overlap may already cover the entire known history.
            if reconciliation_start < window.start:
                windows.append(Window(reconciliation_start, checkpoint))
        records, summaries = [], []
        for index, item in enumerate(windows):
            if index == 0:
                phase = "collection"
                batches = [collect(reader, instance, item, page_size=options.page_size,
                                   max_pages=options.max_pages, max_records=options.max_records)]
            else:
                phase = "reconciliation"
                batches = _collect_split(reader, instance, item, options)
            summaries.extend(batch.summary for batch in batches)
            phase = "normalization"
            for batch in batches:
                records.extend(from_access(event, now) for event in batch.events)
        phase = "persistence"
        inserted = store.commit_batch(kind, instance, checkpoint, end, records, now,
                                     reconciled=reconcile_due, history_floor=history_floor)
        return _with_health({"complete": True, "idle": False, "inserted_events": inserted,
                             "queries": summaries}, store, instance, now, health_limits)
    except BridgeError as exc:
        summary = exc.summary if isinstance(exc, CollectionError) else {}
        try:
            store.record_failure(kind, instance, exc.code, now, page=summary.get("failed_page"),
                                 records=summary.get("records_validated"), history_floor=history_floor, phase=phase)
        except (BridgeError, OSError, sqlite3.Error) as recording_error:
            # Preserve the original failure and fixed diagnostics even if state
            # cannot be updated (for example a full or read-only filesystem).
            exc.failure_recording_error = (recording_error.code if isinstance(recording_error, BridgeError)
                                           else "local_state_error")
            exc.failure_context = {"failure_phase": phase, "failed_page": summary.get("failed_page"),
                                   "records_before_failure": summary.get("records_validated")}
        raise
