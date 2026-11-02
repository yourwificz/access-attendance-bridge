# Read-only Access log spike

This is a bounded diagnostic command, not a daemon or a durable collector. It uses
Python 3.11+ and the standard library; there are no packages to install. Run it
from the repository root. Tests additionally use OpenSSL to generate a temporary
localhost certificate.

## Run

Supply `UNIFI_ACCESS_TOKEN` through your secure environment configuration. Use a
test console and a token scoped to `view:system_log`; confirm the actual permission
name and endpoint in that installation's API documentation. Do not supply a token
on the command line, commit it, or paste it into a diagnostic report.

```sh
python3 -m attendance_bridge \
  --base-url https://test-console.example:14445 \
  --console-id pilot-console \
  --start 2026-10-25T00:00:00Z \
  --end 2026-10-25T03:00:00Z \
  --ca-file /path/to/trusted-console-ca.pem
```

The example hostname and port are placeholders. `--base-url` must be an explicit
HTTPS origin (scheme, hostname, optional port), without credentials, path, query,
or fragment. No universal API port is assumed. Omit `--ca-file` when the normal
trust store already trusts the console. A supplied CA augments the normal trust
store; TLS verification is always enabled. Inherited HTTP/HTTPS proxy settings
remain active. Redirects are rejected so a query cannot redirect its token or
change its method. The command has no iTop connection or configuration-write path.

Both times must include `Z` or a numeric offset, have whole-second precision, and
define an increasing window at or after the Unix epoch. The reader issues only
`POST /api/v1/developer/system/logs` with `topic=door_openings`, `since` and `until`
in epoch seconds, and `page_num`/`page_size` in the query string. POST is the API's
read-only log search, not a configuration change.

The default page size is 100. `--page-size` accepts 1–1000; the installation must
support the chosen size and echo it correctly. `--max-pages` (1000 by default)
and `--max-records` (100000) bound a collection. `--timeout` (30 seconds) sets the
network socket timeout, not a deadline for the entire collection. Responses are
limited to 8 MiB per page. There are no automatic retries, including after a rate
limit. Resolve the error or wait as appropriate, then replay the same window.

## Validation and results

The expected envelope is `code: SUCCESS`, `data.hits: [...]`, and top-level
`pagination: {page_num, page_size, total}`. Missing metadata, changed totals,
wrong counters, truncated/oversized pages, or an exactly repeated page fail the
whole run. Each hit must have a nonempty string `_id`, an offset-aware ISO 8601
`@timestamp` (up to millisecond precision), and an `_source.event` object. If
`_source.event.published` is present, it must be an integer in epoch milliseconds
and agree with `@timestamp` within one millisecond. A different source schema is a
visible validation failure, not an invitation to guess field names or units.

The client accepts both window endpoints inclusively and rejects events outside
the window. Actual controller boundary semantics, ordering, and late-arrival
behavior still require live verification. A fixed total and valid pages cannot
prove snapshot isolation: a moving source can replace records without changing
its count. Narrow historical windows and later overlapping reconciliation remain
necessary for a production collector.

The library returns an in-memory `Batch` only after every page succeeds. Minimal
events contain `(console_id, event_id)`, the source instant converted to UTC, and
unknown direction. Duplicate IDs within the console are counted and collapsed;
the same ID with a different timestamp is an error. Different IDs with identical
times remain separate. Identity matching is not attempted. No direction is
inferred from unlocks, target positions, or alternating events.

The CLI prints one aggregate JSON object and exits 0 on success. It never prints
the batch. Counts include validated records, unique events, duplicates, pages,
and presence of actor ID, result, authentication method, and targets typed `door`
or `reader`. These presence counters count records, not distinct people or doors;
target type vocabulary and required field availability still need live checks.
`direction_unknown` counts unique events. No personal names, IDs, tokens, URLs,
individual event times, result strings, or authentication values are printed.

On failure it exits 1 with `complete: false`, a fixed error code, and, for
collection failures, the failed page plus counts from fully validated earlier
pages. It emits neither exception bodies nor partial event data. For example:

```json
{"complete": false, "error": "transport_error", "failed_page": 2, "pages_completed": 1, "records_validated": 100}
```

The example abbreviates other aggregate counters. `complete: true` means all
records reported by this query passed validation; it does not claim physical
passage, retained source history completeness, hardware compatibility, or delivery.

## Data handling

There is no raw-capture mode, database, export, checkpoint, or persistent event
store in this spike. Payloads and the minimal batch exist only in process memory
for the run and are released on exit. Restrict access to the process and token;
avoid shell tracing and HTTP debug logging. Diagnostic stdout contains aggregates
only. If you choose to retain summaries, store them outside Git, restrict access,
and delete them when the pilot review is complete. Source-side logs are untouched.
Define a production retention/deletion policy before adding persistence or raw
capture. Restart recovery currently means replaying the entire explicit window.

## Verification

```sh
python3 -m unittest discover -v
```

Automated checks cover pagination, partial failures/replay, malformed envelopes,
limits, repeated pages, duplicate identities, timestamp units, UTC/DST boundaries,
anonymous events, redaction, CLI exits, HTTP errors, and local HTTPS with a trusted
CA, an untrusted certificate, and rejected redirects. The local HTTPS tests need
permission to bind a loopback socket. No test uses real people or a live console.

Live checks passed: none. Before calling this milestone live-accepted, record the
actual console and Access application versions in an external pilot report and
verify a known multi-page historical window, source IDs and timestamp units,
ordering and interval boundaries, available history, actor/result/authentication
and door/reader fields, and failed/remote/anonymous/scheduled unlock examples.
Verify that denied access and rate limits fail visibly. No controller endpoint,
credentials, or hardware was available for these checks. iTop writes and their
zero-duration/calendar checks belong to a later milestone.
