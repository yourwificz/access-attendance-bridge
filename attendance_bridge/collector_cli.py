"""Explicit local state commands; stdout is always redacted aggregates."""

import argparse
from datetime import datetime, timezone
import json
import os
import sqlite3
import stat

from .access_logs import AccessLogReader, parse_time
from .collector import PollOptions, poll_once
from .errors import BridgeError
from .store import EventStore


def now_utc():
    value = datetime.now(timezone.utc)
    return value.replace(microsecond=value.microsecond // 1000 * 1000)


def load_token(path):
    if path is None:
        return os.environ.get("UNIFI_ACCESS_TOKEN", "")
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size > 32768:
                raise BridgeError("insecure_credential_file")
            raw = stream.read(32769)
            if len(raw) > 32768:
                raise BridgeError("credential_file_error")
            return raw.decode("ascii").strip()
    except (OSError, UnicodeError):
        raise BridgeError("credential_file_error") from None


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("poll", "status", "prune", "forget-source"):
        item = commands.add_parser(command)
        item.add_argument("--state-file", required=True, help="SQLite file inside an owner-only local directory")
        if command != "prune":
            item.add_argument("--console-id", required=True, help="Stable source scope; never printed")
        if command == "poll":
            item.add_argument("--base-url", required=True)
            item.add_argument("--token-file", help="Owner-only token file; otherwise use UNIFI_ACCESS_TOKEN")
            item.add_argument("--ca-file")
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
        elif command == "status":
            item.add_argument("--stale-seconds", type=int, default=3600)
            item.add_argument("--buffer-limit", type=int, default=10000)
        elif command == "prune":
            item.add_argument("--before", required=True, help="Delete all stored events first collected before this UTC instant")
    args = parser.parse_args(argv)
    try:
        now = now_utc()
        reader = None
        if args.command == "poll":
            options = PollOptions(**{name: getattr(args, name) for name in (
                "window_seconds", "overlap_seconds", "reconcile_seconds", "reconcile_interval_seconds",
                "settle_seconds", "page_size", "max_pages", "max_records")})
            start = parse_time(args.start) if args.start else None
            history_floor = parse_time(args.history_start) if args.history_start else None
            reader = AccessLogReader(args.base_url, load_token(args.token_file),
                                     ca_file=args.ca_file, timeout=args.timeout)
        with EventStore(args.state_file, create=args.command == "poll") as store:
            if args.command == "poll":
                try:
                    result = poll_once(store, reader, args.console_id, now, start=start,
                                       history_floor=history_floor, options=options)
                except BridgeError as exc:
                    result = {"complete": False, "error": exc.code}
                    if store.source("unifi_access", args.console_id) is not None:
                        result["health"] = store.health("unifi_access", args.console_id, now)
                    print(json.dumps(result, sort_keys=True))
                    return 1
            elif args.command == "status":
                result = store.health("unifi_access", args.console_id, now,
                                      stale_seconds=args.stale_seconds, buffer_limit=args.buffer_limit)
                print(json.dumps(result, sort_keys=True))
                return 2 if result["alerts"] else 0
            elif args.command == "prune":
                result = {"complete": True, "deleted_events": store.prune(parse_time(args.before), now)}
            else:
                result = {"complete": True, "deleted_events": store.forget_source("unifi_access", args.console_id)}
        print(json.dumps(result, sort_keys=True))
        return 0
    except BridgeError as exc:
        result = {"complete": False, "error": exc.code}
    except (OSError, ValueError, sqlite3.Error):
        result = {"complete": False, "error": "local_state_error"}
    print(json.dumps(result, sort_keys=True))
    return 1
