"""Aggregate-only summary of a collector backup snapshot, for pilot checks.

Example tool; see docs/pilot-runbook.md. Read a snapshot made by the `backup`
command, never the live state file. Prints counts and durations only: no console
scopes, event IDs, references, source codes, or event times.

Usage: python3 -I deploy/pilot_summary.py SNAPSHOT [--since ISO-8601]
"""

import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import sys


def parse_utc(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def bucket(seconds):
    for limit, label in ((60, "under_1m"), (600, "1m_to_10m"), (3600, "10m_to_1h"),
                         (86400, "1h_to_1d")):
        if seconds < limit:
            return label
    return "over_1d"


def summarize(rows, since=None):
    result = {"events": 0, "category": Counter(), "outcome": Counter(),
              "precision_ms": Counter(), "published_present": 0,
              "with_actor_reference": 0, "with_door_reference": 0, "with_reader_reference": 0,
              "re_observed_after_first_collection": 0,
              "discovery_delay": Counter(), "max_discovery_delay_seconds": None}
    scopes = set()
    for instance, occurred, collected, last_seen, record_json in rows:
        record = json.loads(record_json)
        scopes.add(instance)
        result["events"] += 1
        result["category"][record["classification"]["category"]] += 1
        result["outcome"][record["classification"]["outcome"]] += 1
        result["precision_ms"][str(record["time"]["precision_ms"])] += 1
        result["published_present"] += record["time"]["published_at"] is not None
        kinds = {reference["kind"] for reference in record["references"]}
        for kind in ("actor", "door", "reader"):
            result[f"with_{kind}_reference"] += kind in kinds
        result["re_observed_after_first_collection"] += last_seen > collected
        # Delay from occurrence to first collection, for events that occurred
        # after steady polling began (backfilled history is always "late").
        if since is not None and parse_utc(occurred) >= since:
            delay = (parse_utc(collected) - parse_utc(occurred)).total_seconds()
            result["discovery_delay"][bucket(delay)] += 1
            previous = result["max_discovery_delay_seconds"]
            result["max_discovery_delay_seconds"] = delay if previous is None else max(previous, delay)
    result["source_scopes"] = len(scopes)
    return {key: dict(value) if isinstance(value, Counter) else value for key, value in result.items()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("snapshot", help="Snapshot written by the backup command")
    parser.add_argument("--since", help="Steady polling start (ISO 8601 with offset) for delay statistics")
    args = parser.parse_args(argv)
    since = parse_utc(args.since) if args.since else None
    if since is not None and since.tzinfo is None:
        parser.error("--since needs an offset or Z")
    uri = Path(args.snapshot).resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    try:
        rows = connection.execute(
            "SELECT instance, occurred_utc, collected_utc, last_seen_utc, record_json FROM events")
        print(json.dumps(summarize(rows, since), indent=2, sort_keys=True))
    finally:
        connection.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
