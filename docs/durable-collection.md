# Durable bridge collection

The `poll` command performs one bounded historical collection step into an
explicitly selected local SQLite file. It is opt-in and uses the existing
read-only UniFi log reader. The default diagnostic command remains memory-only.
No background service, schedule, destination writer, or production deployment is
created. Runtime dependencies remain Python 3.11+ standard library, including
SQLite. Durable mode requires POSIX file locking and a local filesystem; testing
is on Linux. Do not use a network filesystem or share the file across hosts.

## First run and resume

Use a trusted HTTPS origin and CA, a stable scope for one console, and a token
restricted to log viewing. The token file must be regular, owner-only, and at most
32 KiB; symlinks are rejected. Alternatively use `UNIFI_ACCESS_TOKEN`. Neither the
token nor response bodies are printed. No insecure-TLS option is available.

Example paths, origin, IDs, and dates below are placeholders:

```sh
python3 -m attendance_bridge poll \
  --state-file /path/to/private-bridge-state/events.sqlite \
  --base-url https://test-console.example:14445 \
  --console-id pilot-console \
  --token-file /path/to/private-token \
  --ca-file /path/to/trusted-console-ca.pem \
  --start 2026-10-25T00:00:00Z
```

The state directory must be owned by the running account and have no group/other
permissions. A missing final directory is created with mode 0700; database and
lock files use mode 0600. Insecure existing files/directories are rejected. Keep
the directory outside Git and restrict backups as well.

The first run requires an offset-aware, whole-second `--start`. It registers an
initial boundary, not a claim that anything has been collected. Subsequent runs
omit `--start` and resume from the persisted checkpoint. Supplying a different
start for an existing scope fails visibly; the checkpoint is never silently reset.

Each run advances by at most `--window-seconds` (default 3600) and stops at the
current UTC time minus `--settle-seconds` (default 30). It adds
`--overlap-seconds` (default 60) before the checkpoint. A caught-up run is idle.
Repeated invocations are needed for catch-up and ongoing polling; scheduling is
a deployment concern that has not been configured.
Configured time intervals are bounded to 315360000 seconds (ten 365-day years) to
reject nonsensical or overflowing arithmetic. A collection clock earlier than
the last successful cycle stops progress visibly instead of backdating a batch.

`--reconcile-seconds` (default 86400) bounds a deeper historical recheck, scheduled
by `--reconcile-interval-seconds` (default 86400). The first resumed cycle may
recheck the known earlier history immediately. The regular and deeper queries
both must finish before that cycle commits. Reconciliation is clipped to the
configured beginning and any independently asserted source-history floor.
Events delayed beyond this horizon are not guaranteed to be discovered.

`--page-size`, `--max-pages`, `--max-records`, and `--timeout` retain the source
reader's bounds. Limits apply per query; a cycle can issue a regular query and
one reconciliation query. There are no automatic retries after source errors or
rate limits. Successful earlier cycles remain committed; a failed cycle does not
advance past its failed page.

## Atomic state and recovery

One OS advisory lock covers the collector's entire lifetime, including network
retrieval. A second opener reports `collector_busy`; status and maintenance also
take this lock and may need to wait for the polling process to exit. SQLite uses
WAL, `synchronous=FULL`, foreign keys, and explicit transactions. Review the
[Python transaction API](https://docs.python.org/3.11/library/sqlite3.html#transaction-control)
and [SQLite WAL documentation](https://www.sqlite.org/wal.html) for their scope and
filesystem assumptions; process-crash tests are not hardware durability proof.

All source pages validate before normalized records enter one database
transaction. Records and checkpoint advancement commit together. Failure before
commit leaves neither partial records nor progress from that cycle; restart
replays it. A committed cycle survives a process restart. The only separately
committed metadata is source registration, operator-supplied history coverage,
and redacted failure diagnostics.

Records use [contract v1](event-contract.md). The primary key is source kind,
instance, and event ID. Re-observation keeps the original collection time and
updates the last-seen time without another event row. A different normalized
payload for an existing key is a visible conflict: it rolls back the whole cycle
and leaves the checkpoint unchanged. Investigate the source/adapter rather than
silently replacing a stored event. The database format is independently versioned;
unknown versions are rejected without automatic migration.

Visitor calls, blocked/incomplete attempts, unknown types, and anonymous events
are all stored. Known visitor calls are classified records, not unsupported
business cases. Only unclassified source types contribute to the current
`unsupported_events`/`unclassified_events` diagnostic counts; this narrows the
earlier spike's `unsupported_events` metric, which also included visitor calls.
There is no attendance-selection policy or destination mapping.

## Health and history gaps

```sh
python3 -m attendance_bridge status \
  --state-file /path/to/private-bridge-state/events.sqlite \
  --console-id pilot-console
```

Status prints checkpoint lag, last attempt/success, buffered and unclassified
counts, oldest collection age, consecutive failures, and fixed diagnostic codes.
It never prints console IDs, source URLs, individual event timestamps, reference
IDs, or record bodies. Operational checkpoint/attempt times are included.

Alert codes are `never_collected`, `collection_failure`, `stale_checkpoint`,
`buffer_threshold`, `source_history_gap`, and `clock_regression`. `--stale-seconds` defaults to 3600;
`--buffer-limit` defaults to 10000. Counts and buffer-threshold alerts expose
backlog growth without claiming a consumer has delivered anything. No external
alerting service is connected.

`status` exits 2 when alerts are present, 0 otherwise, and 1 on command/state
failure. `poll` exits 0 after a committed or idle cycle and 1 on failure; its JSON
also includes health alerts, so catch-up can succeed while the checkpoint is
still stale. Collection failures record the phase, failed page and prior validated
record count where available, without event data.

`--history-start` accepts an independently verified earliest available history
boundary in whole-second ISO 8601. A checkpoint older than that boundary triggers
`source_history_gap`, issues no log query, and remains unchanged. An assertion is
persisted and reused until explicitly refreshed. It is not automatically verified
or updated by the source, so keep it current from independent information.

Without such an assertion, coverage is explicitly `unknown`. Empty queries, the
oldest returned record, or a successful bounded query cannot establish a retention
limit or prove that source history is complete. The collector does not infer a
gap from an empty period and does not silently jump a known gap.

## Retention and deletion policy

Persistence contains opaque personal/source references and must remain opt-in.
Before production, the operator must choose a documented retention period, define
who may read state and backups, arrange deletion, verify source-history coverage,
and resolve TLS trust. No automatic deletion is enabled by default. Current
storage validation uses synthetic data only; no live events have been persisted
by this milestone.

Retention is based on first collection time so newly discovered old events are
not immediately deleted. The following explicit command deletes records across
all scopes in this state file that were first collected before the cutoff:

```sh
python3 -m attendance_bridge prune \
  --state-file /path/to/private-bridge-state/events.sqlite \
  --before 2026-10-01T00:00:00Z
```

It preserves checkpoints and rejects future cutoffs. Choose retention longer than
the reconciliation horizon and catch-up lag: otherwise replay can reintroduce
deleted source records with a new first-collection time. There is no consumer
acknowledgement or delivery-state guarantee in this buffer.

To remove one scope's records and checkpoint, first stop scheduled invocations
for that scope, then explicitly run:

```sh
python3 -m attendance_bridge forget-source \
  --state-file /path/to/private-bridge-state/events.sqlite \
  --console-id pilot-console
```

Another poll would require an explicit initial start and could recollect history;
remove its deployment configuration as part of deletion. Apply equivalent deletion
to backups and snapshots. To decommission the whole bridge, stop its processes,
remove its private state directory and backups, and separately revoke its token.
No command here changes the source console.

Deletion uses SQLite secure deletion and requests WAL truncation. These provide
logical record deletion and reduce ordinary file remnants, not certified erasure
of storage devices, snapshots or backups. See
[SQLite's secure-delete limitations](https://www.sqlite.org/pragma.html#pragma_secure_delete).

## Validation

Synthetic checks cover contract round trips, minimal references, unknown values,
source-scoped duplicates, late events, reconciliation failure, checkpoint
conflicts, database write rollback, concurrent processes, permissions, retention,
source deletion, and actual process exits immediately before/after commit. A
trusted local HTTPS test exercises the durable CLI across fresh processes.
The full suite passed **83 tests** on Python 3.14.4 with SQLite 3.46.1; no
third-party Python package was installed. `git diff --check` and local Markdown
link checks passed.

Live checks for the new persistent collector are pending; earlier
[source-reader live observations](read-only-spike.md) do not prove storage or
deployment acceptance. No destination connector is included.
