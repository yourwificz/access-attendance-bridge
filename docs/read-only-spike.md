# Read-only Access log spike

This guide describes the standalone bounded diagnostic command. Opt-in persistent
polling is documented separately in [durable collection](durable-collection.md).
The diagnostic uses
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
store; certificate-chain, expiry, and hostname checks are enabled by default.
Inherited HTTP/HTTPS proxy settings
remain active. Redirects are rejected so a query cannot redirect its token or
change its method. The command has no destination connection or configuration-write path.

For an explicitly accepted untrusted-certificate connection, replace
`--ca-file /path/to/trusted-console-ca.pem` in the example with `--insecure`.
The options are mutually exclusive. `--insecure` disables certificate-chain,
expiry, and hostname verification for this invocation; it still requires HTTPS,
honors proxy settings, and rejects redirects. It does not retry automatically
after a verification failure or persist the choice for later invocations. A
verified certificate or issuing CA supplied with `--ca-file` remains preferred.

An insecure connection cannot authenticate the console. Server impersonation can
expose the bearer token and source events. When requested, insecure mode emits a
fixed warning to stderr and adds `"tls_verification": "disabled"` to JSON
diagnostics, including failure results. This marker reports the requested mode;
it does not establish that a connection succeeded or that source identity was
verified. Library callers opt in with `AccessLogReader(..., insecure=True)`;
the default remains `False`.

Both times must include `Z` or a numeric offset, have whole-second precision, and
define an increasing window at or after the Unix epoch. The reader issues only
`POST /api/v1/developer/system/logs` with `topic=door_openings`, `since` and `until`
in epoch seconds, and `page_num`/`page_size` in the query string. POST is the API's
read-only log search, not a configuration change.

The default page size is 100. `--page-size` accepts 1–1000; the installation must
support the chosen size and echo it correctly. `--max-pages` (1000 by default)
and `--max-records` (100000) bound a collection. `--timeout` (30 seconds) sets the
network socket timeout, not a deadline for the entire collection. Responses are
limited to 8 MiB per page. A declared `Content-Length` above this limit is rejected
before reading the body. Malformed lengths or a body shorter than its declared
length fail as `transport_error`, even if the received bytes form valid JSON.
Responses without a declared length remain supported within the same size limit.
There are no automatic retries, including after a rate
limit. Resolve the error or wait as appropriate, then replay the same window.

## Validation and results

The expected envelope is `code: SUCCESS`, `data.hits: [...]`, and top-level
`pagination: {page_num, page_size, total}`. Missing metadata, changed totals,
wrong counters, truncated/oversized pages, or an exactly repeated page fail the
whole run. Each hit must have a nonempty string `_id`, an offset-aware ISO 8601
`@timestamp` (up to millisecond precision), and an `_source.event` object. If
`_source.event.published` is present, it must be an integer in epoch milliseconds
and agree with `@timestamp` at its declared precision. For a whole-second ISO
timestamp, published milliseconds must fall within that same UTC second. With
one, two, or three fractional digits, agreement is within the same 100 ms, 10 ms,
or 1 ms bucket respectively. A value before the bucket or at its exclusive end
fails; this is not a symmetric one-second tolerance. Wrong units, non-integers,
null values, and disagreements still fail visibly. No field names or units are
guessed.

The client checks window membership against `@timestamp` inclusively and retains
`published` separately at its original millisecond precision. At an inclusive
end boundary, `published` can be later within the final timestamp bucket. The
controller returned an exact-second sample at both endpoints, but a visitor call
with subsecond `published` was included at the lower endpoint and excluded at the
upper endpoint of its whole-second `@timestamp`. This suggests source filtering
uses finer precision; do not assume all endpoint records are included. Use
overlapping windows and console-scoped deduplication in a future collector.
A fixed total and valid pages cannot
prove snapshot isolation: a moving source can replace records without changing
its count. Narrow historical windows and later overlapping reconciliation remain
necessary for a production collector.

The library returns an in-memory `Batch` only after every page succeeds. Minimal
events contain `(console_id, event_id)`, `occurred_at` from `@timestamp` in UTC,
optional UTC `published_at`, declared timestamp precision, source type/result
codes, category/outcome, unknown direction, optional actor ID, door/reader IDs,
and authentication method. These opaque source references support the
[neutral contract](event-contract.md); names and display messages are not retained.
Both source instants are preserved
without replacing a coarse timestamp with an inferred precise one. Duplicate IDs
within the console are counted and collapsed; a duplicate with conflicting
normalized fields is an error. Different IDs with identical
times remain separate. Identity matching is not attempted. No direction is
inferred from unlocks, target positions, or alternating events.

Classification uses exact source codes observed on the test installation:

| Source type | Category | Outcome |
| --- | --- | --- |
| `access.door.unlock` | `door_unlock` | `ACCESS` → `access`, `BLOCKED` → `blocked`, `INCOMPLETE` → `incomplete`; other results → `unknown` |
| `access.remotecall.request` | `visitor_call` | `unknown`, including result `SUCCESS` |
| Missing or other type | `unsupported` | `unknown` |

The topic `door_openings` includes visitor calls and failed attempts. Neither the
topic, a door target, nor a generic `SUCCESS` establishes successful door access.
Only a `door_unlock` with result `ACCESS` contributes to `access_reported_events`;
even that is not proof of physical passage. Visitor calls and unknown types remain
in the batch for resolution; nothing is silently dropped. Missing or null codes remain
unknown; supplied non-string, empty, control-containing, or oversized codes fail
validation. No destination mapping or delivery is implemented. Categories and
outcomes describe source records, not attendance eligibility. Consumer-specific
selection rules belong to future connectors or applications.

The CLI prints one aggregate JSON object and exits 0 on success. It never prints
the batch. Counts include validated records, unique events, duplicates, pages,
and presence of actor ID, result, authentication method, and targets typed `door`
or `reader`. These presence counters count records, not distinct people or doors;
target type vocabulary and required field availability still need live checks.
`direction_unknown` and category/outcome counters count unique events. Categories
are `door_unlock_events`, `visitor_call_events`, and `unclassified_events`;
`unsupported_events` now counts unclassified events only; known visitor calls
remain a separate classified category. Earlier spike versions combined visitor
calls and unclassified events in that metric. Outcomes are
`access_reported_events`, `blocked_events`, `incomplete_events`, and
`unknown_outcome_events`. These counters commit only after a full page validates
and do not double-count duplicate IDs. No personal names, IDs, tokens, URLs,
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
store in the standalone diagnostic. The separate `poll` command is explicitly
opt-in; see its [data and retention policy](durable-collection.md).
Diagnostic payloads and the minimal batch exist only in process memory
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

Live validation on 2026-11-02 tested this follow-up to reader revision
`50b0b8467ece54a198bd1297a47fefa1a0042ff1`; the restricted external pilot report
records a SHA-256 of the tested reader source. The operator reported **UniFi OS
5.1.33** and **Access 4.3.24** from the console UI; public metadata did not expose
recognized version fields, so these were not independently verified by API.

The developer log API responded on port 12445. An initial Integrations key
returned HTTP 401, surfaced as `unauthenticated` before any completed page. A
replacement Access application token worked. The official
[Access API guide](https://assets.identity.ui.com/unifi-access/api_reference.pdf),
section 1.1, places token creation under Access > Settings > General > Advanced >
API Token. Actual least-privilege scope assignment remains independently
unverified.

Normal TLS certificate verification failed. The operator explicitly authorized
an untrusted-TLS exception in external temporary probes; the CLI had no insecure
option at the time. The console's identity was not verified during live tests.
The current CLI verifies TLS by default and now offers the explicit `--insecure`
option described above; those earlier probes did not exercise that option.
No configuration changes or automatic retries
were performed. No token, personal identifiers, or raw events were persisted.

The initial source-reader follow-up passed **40 tests** on Python 3.14.4, including precise/coarse
timestamp agreement, wrong-unit and cross-second rejection, category/outcome
separation, unsupported-event visibility, conflicting duplicates, page-atomic
counters, synthetic delayed events on overlap, redaction, CLI, pagination,
failure/replay, and local HTTPS trust/redirect behavior. `git diff --check` passed.

Live checks passed (limited to the queried console and windows):

| Query | Pages | Unique records | Reported access | Blocked | Incomplete | Visitor calls |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Seven complete UTC days, page size 5 | 16 | 79 | 67 | 9 | 1 | 2 |
| Same window replay, page size 100 | 1 | 79 | 67 | 9 | 1 | 2 |
| Thirty-day sample, page size 100 | 4 | 310 | 262 | 26 | 4 | 18 |

- Seven-day replay returned identical IDs, both UTC timestamps, categories, and
  outcomes. No duplicates were observed; all directions remained unknown.
- A six-day overlap returned the same 63-event subset of the original window.
  This validates immediate overlap reconciliation, not real delayed arrivals or
  snapshot isolation.
- Both original timestamp blockers were `access.remotecall.request`, identified
  by the operator as visitor calls. Their published timestamps were 58 ms and
  945 ms after whole-second `@timestamp`. Both now validate in the same precision
  bucket, retain both instants, and count as distinct visitor calls. A visitor
  call's `SUCCESS` is not counted as access.
- One exact-second boundary sample was returned at both query endpoints. A
  visitor call with subsecond `published` was returned at the lower endpoint but
  excluded at the upper endpoint of its whole-second canonical timestamp. This
  limits the earlier inclusive-boundary observation; overlap is necessary.
- A locally injected page-2 transport failure after a real first page reported
  one completed page and five validated records with no batch returned. Replaying
  the full window retrieved the same 79 events. No console outage was induced.
- Two fresh interpreter processes each replayed all 79 records identically,
  compared using an ephemeral keyed digest in memory. This verifies stateless
  full-window replay across process restarts; no checkpoint or database exists.
- The thirty-day sample returned records up to 27 whole days before its end.
  This is observed availability, not a retention limit or history-completeness
  guarantee.
- In the seven-day sample, all 79 records had results and door IDs, 77 had an
  authentication provider and 67 an actor ID. No target typed `reader` with an ID
  was observed. Authentication enums included NFC, MOBILE_TAP, WALLET_NFC_IPHONE,
  and CALL; these do not establish entry/exit direction or independently certify
  a physical unlock method.

Checks still pending: trusted TLS identity; independently verified log-view-only
token scope; an operator-certified event inventory; broader source timestamp,
ordering/boundary and late-arrival behavior; actual retention settings and history
gaps; reader/direction availability; a valid token denied log permission; and
actual rate-limit behavior. No rate limit was deliberately triggered.
The [event contract](event-contract.md) and [durable collector](durable-collection.md)
now have separate synthetic validation; their persistent live acceptance remains
pending. Destination connectors and their acceptance checks are separate future
work. No hardware compatibility or delivery guarantee is claimed.

Remote, exit-button, and scheduled unlock scenarios are optional source-coverage
checks and do not block collector acceptance. They must not be interpreted as
attendance evidence; the collector does not implement attendance-selection policy.
