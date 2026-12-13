"""UniFi Access Attendance Collector: print aggregate diagnostics only."""

import argparse
import json
import os
import sys

from .access_logs import AccessLogReader, CollectionError, ReadError, Window, collect, parse_time
from .cli_tls import add_tls_arguments, tls_diagnostics


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("poll", "status", "prune", "forget-source", "backup"):
        from .collector_cli import main as collector_main
        return collector_main(argv)
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Durable collection: python3 -m attendance_bridge poll --help; "
        "local health: python3 -m attendance_bridge status --help"))
    parser.add_argument("--base-url", required=True, help="Explicit HTTPS origin from the installation's API documentation")
    parser.add_argument("--console-id", required=True, help="Stable configured source scope (never printed)")
    parser.add_argument("--start", required=True, help="ISO 8601 with offset, whole seconds")
    parser.add_argument("--end", required=True, help="ISO 8601 with offset, whole seconds; inclusive")
    add_tls_arguments(parser)
    parser.add_argument("--page-size", type=int, default=100)
    parser.add_argument("--max-pages", type=int, default=1000)
    parser.add_argument("--max-records", type=int, default=100000)
    parser.add_argument("--timeout", type=float, default=30)
    args = parser.parse_args(argv)
    tls_info = tls_diagnostics(args.insecure)

    def report(result):
        print(json.dumps({**result, **tls_info}, sort_keys=True))

    try:
        window = Window(parse_time(args.start), parse_time(args.end))
        reader = AccessLogReader(args.base_url, os.environ.get("UNIFI_ACCESS_TOKEN", "").strip(),
                                 ca_file=args.ca_file, timeout=args.timeout, insecure=args.insecure)
        batch = collect(reader, args.console_id, window, page_size=args.page_size,
                        max_pages=args.max_pages, max_records=args.max_records)
        report(batch.summary)
        return 0
    except CollectionError as exc:
        report(exc.summary)
    except ReadError as exc:
        report({"complete": False, "error": exc.code})
    except (OSError, ValueError):
        report({"complete": False, "error": "local_configuration_error"})
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
