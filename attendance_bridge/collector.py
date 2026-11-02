"""Bounded historical polling; no daemon, destination or attendance policy."""

from dataclasses import dataclass
from datetime import timedelta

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


def poll_once(store, reader, instance, now, *, start=None, history_floor=None, options=None):
    """One bounded step. Fetch all regular/reconciliation pages before one commit."""
    options = PollOptions() if options is None else options
    if not isinstance(options, PollOptions):
        raise BridgeError("invalid_poll_options")
    now = utc(now)
    kind = "unifi_access"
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
        if state["last_success_utc"] and now < read_utc(state["last_success_utc"]):
            raise BridgeError("clock_regression")
        if history_floor is not None and checkpoint < history_floor:
            raise BridgeError("source_history_gap")
        cutoff = (now - timedelta(seconds=options.settle_seconds)).replace(microsecond=0)
        if checkpoint >= cutoff:
            return {"complete": True, "idle": True, "inserted_events": 0,
                    "health": store.health(kind, instance, now)}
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
            phase = "collection" if index == 0 else "reconciliation"
            batch = collect(reader, instance, item, page_size=options.page_size,
                            max_pages=options.max_pages, max_records=options.max_records)
            summaries.append(batch.summary)
            phase = "normalization"
            records.extend(from_access(event, now) for event in batch.events)
        phase = "persistence"
        inserted = store.commit_batch(kind, instance, checkpoint, end, records, now,
                                     reconciled=reconcile_due, history_floor=history_floor)
        return {"complete": True, "idle": False, "inserted_events": inserted,
                "queries": summaries, "health": store.health(kind, instance, now)}
    except BridgeError as exc:
        summary = exc.summary if isinstance(exc, CollectionError) else {}
        store.record_failure(kind, instance, exc.code, now, page=summary.get("failed_page"),
                             records=summary.get("records_validated"), history_floor=history_floor, phase=phase)
        raise
