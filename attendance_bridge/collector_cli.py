"""UniFi Access Attendance Collector: local state commands and aggregate diagnostics."""

import argparse
from datetime import datetime, timezone
import json
import os
import sqlite3
import stat

from .access_logs import AccessLogReader, parse_time
from .cli_tls import add_tls_arguments, tls_diagnostics
from .collector import PollOptions, poll_once
from .errors import BridgeError
from .store import EventStore


def now_utc():
    value = datetime.now(timezone.utc)
    return value.replace(microsecond=value.microsecond // 1000 * 1000)


def load_token(path):
    if path is None:
        # Match the token file: surrounding whitespace is never part of a valid token.
        return os.environ.get("UNIFI_ACCESS_TOKEN", "").strip()
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or info.st_size > 32768):
                raise BridgeError("insecure_credential_file")
            raw = stream.read(32769)
            if len(raw) > 32768:
                raise BridgeError("credential_file_error")
            return raw.decode("ascii").strip()
    except (OSError, UnicodeError):
        raise BridgeError("credential_file_error") from None


def failure_result(exc, store=None, instance=None, now=None, health_limits=None):
    result = {"complete": False, "error": exc.code}
    if exc.failure_recording_error is not None:
        result["failure_recording_error"] = exc.failure_recording_error
        result.update(exc.failure_context)
    if store is not None:
        try:
            if store.source("unifi_access", instance) is not None:
                result["health"] = store.health("unifi_access", instance, now, **(health_limits or {}))
        except (BridgeError, OSError, sqlite3.Error) as health_error:
            result["health_error"] = (health_error.code if isinstance(health_error, BridgeError)
                                      else "local_state_error")
    return result


def setup_failure(args, exc, now, health_limits=None):
    """Record a setup failure only in an already registered source scope."""
    result = failure_result(exc)
    result["failure_phase"] = "setup"
    try:
        with EventStore(args.state_file, create=False) as store:
            if store.source("unifi_access", args.console_id) is not None:
                try:
                    store.record_failure("unifi_access", args.console_id, exc.code, now, phase="setup")
                except (BridgeError, OSError, sqlite3.Error) as recording_error:
                    exc.failure_recording_error = (recording_error.code if isinstance(recording_error, BridgeError)
                                                   else "local_state_error")
                    exc.failure_context = {"failure_phase": "setup", "failed_page": None,
                                           "records_before_failure": None}
            result.update(failure_result(exc, store, args.console_id, now, health_limits))
    except (BridgeError, OSError, sqlite3.Error) as state_error:
        if not isinstance(state_error, BridgeError) or state_error.code != "state_not_found":
            result["failure_recording_error"] = (state_error.code if isinstance(state_error, BridgeError)
                                                 else "local_state_error")
    return result


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("poll", "status", "prune", "forget-source", "backup"):
        item = commands.add_parser(command)
        item.add_argument("--state-file", required=True, help="SQLite file inside an owner-only local directory")
        if command not in ("prune", "backup"):
            item.add_argument("--console-id", required=True, help="Stable source scope; never printed")
        if command == "poll":
            item.add_argument("--base-url", required=True)
            item.add_argument("--token-file", help="Owner-only token file; otherwise use UNIFI_ACCESS_TOKEN")
            add_tls_arguments(item)
            item.add_argument("--timeout", type=float, default=30)
            item.add_argument("--start", help="Required on first run; whole-second ISO 8601 with offset")
            item.add_argument("--history-start", help="Independently verified earliest available source history; not inferred")
            for name, default in (
                ("window-seconds", 3600), ("overlap-seconds", 60),
                ("reconcile-seconds", 86400), ("reconcile-interval-seconds", 86400),
                ("settle-seconds", 30), ("page-size", 100),
                ("max-pages", 1000), ("max-records", 100000),
            ):
                item.add_argument("--" + name, type=int, default=default)
        elif command == "prune":
            item.add_argument("--before", required=True, help="Delete all stored events first collected before this UTC instant")
        elif command == "backup":
            item.add_argument("--output-file", required=True, help="New snapshot file in an owner-only local directory")
        if command in ("poll", "status"):
            # Poll output includes the same health report as status, with the same thresholds.
            item.add_argument("--stale-seconds", type=int, default=3600)
            item.add_argument("--buffer-limit", type=int, default=10000)
    args = parser.parse_args(argv)
    tls_info = tls_diagnostics(args.command == "poll" and args.insecure)

    def report(result):
        print(json.dumps({**result, **tls_info}, sort_keys=True))

    try:
        now = now_utc()
        reader = None
        if args.command == "poll":
            health_limits = {"stale_seconds": args.stale_seconds, "buffer_limit": args.buffer_limit}
            if any(value < 1 for value in health_limits.values()):
                raise BridgeError("invalid_health_limits")
            options = PollOptions(**{name: getattr(args, name) for name in (
                "window_seconds", "overlap_seconds", "reconcile_seconds", "reconcile_interval_seconds",
                "settle_seconds", "page_size", "max_pages", "max_records")})
            start = parse_time(args.start) if args.start else None
            history_floor = parse_time(args.history_start) if args.history_start else None
            try:
                reader = AccessLogReader(args.base_url, load_token(args.token_file),
                                         ca_file=args.ca_file, timeout=args.timeout, insecure=args.insecure)
            except (BridgeError, OSError, ValueError) as exc:
                error = exc if isinstance(exc, BridgeError) else BridgeError("source_setup_failed")
                report(setup_failure(args, error, now, health_limits))
                return 1
        with EventStore(args.state_file, create=args.command == "poll") as store:
            if args.command == "poll":
                try:
                    result = poll_once(store, reader, args.console_id, now, start=start,
                                       history_floor=history_floor, options=options, **health_limits)
                except BridgeError as exc:
                    result = failure_result(exc, store, args.console_id, now, health_limits)
                    report(result)
                    return 1
            elif args.command == "status":
                result = store.health("unifi_access", args.console_id, now,
                                      stale_seconds=args.stale_seconds, buffer_limit=args.buffer_limit)
                report(result)
                return 2 if result["alerts"] else 0
            elif args.command == "prune":
                result = {"complete": True, "deleted_events": store.prune(parse_time(args.before), now)}
            elif args.command == "backup":
                store.backup(args.output_file)
                result = {"complete": True}
            else:
                result = {"complete": True, "deleted_events": store.forget_source("unifi_access", args.console_id)}
        report(result)
        return 1 if "health_error" in result else 0
    except BridgeError as exc:
        result = {"complete": False, "error": exc.code}
    except (OSError, ValueError, sqlite3.Error):
        result = {"complete": False, "error": "local_state_error"}
    report(result)
    return 1
