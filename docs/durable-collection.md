# Durable attendance collection

The `poll` command performs one bounded historical collection step into an
explicitly selected local SQLite file. Storage uses the neutral event contract
and has no destination-vendor dependency. The current polling command is wired
to the read-only UniFi Access source adapter; the examples below are specific to
that adapter. The default diagnostic command remains memory-only.
No background service, schedule, destination writer, or production deployment is
created. Runtime dependencies remain Python 3.11+ standard library, including
SQLite. Durable mode requires POSIX file locking and a local filesystem; testing
is on Linux. Do not use a network filesystem or share the file across hosts.

## First run and resume

Prefer a trusted HTTPS origin and CA, a stable scope for one console, and a token
restricted to log viewing. The token file must be regular, owned by the running
account, owner-only, and at most 32 KiB; symlinks are rejected. Alternatively use
`UNIFI_ACCESS_TOKEN`. Surrounding whitespace is ignored in either source. Neither the
token nor response bodies are printed. TLS verification is enabled by default.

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

For a connection whose certificate you explicitly choose not to verify, replace
the `--ca-file` argument with `--insecure`. These options cannot be combined.
Insecure mode disables certificate-chain, expiry, and hostname verification,
allowing server impersonation that can expose the bearer token and source events.
HTTPS, inherited proxy settings, and redirect blocking remain in effect.
The CLI prints a fixed warning to stderr and marks JSON results, including
failures, with `"tls_verification": "disabled"`. This describes the requested
mode, not a verified source identity or successful connection.

The insecure choice is not saved in SQLite or inferred from a previous failure.
Supply it on every `poll` invocation that needs it; later calls without the flag
verify certificates normally. It does not alter the event contract, checkpoint
rules, or partial-failure behavior. A verified certificate or issuing CA supplied
with `--ca-file` remains preferred. An insecure poll does not satisfy the trusted
source-identity acceptance check.

The state directory must be owned by the running account and have no group/other
permissions. A missing final directory is created with mode 0700; database and
lock files use mode 0600. Insecure existing files/directories are rejected.
Database and lock files must have a single filesystem link; hardlink aliases
are rejected to prevent bypassing the per-path lock or creating conflicting
SQLite WAL files. Keep the directory outside Git and restrict backups as well.

The first run requires an offset-aware, whole-second `--start` no later than the
current collection time. A future start fails without registering a source.
An accepted start registers an initial boundary, not a claim that anything has
been collected. Subsequent runs
omit `--start` and resume from the persisted checkpoint. Supplying a different
start for an existing scope fails visibly; the checkpoint is never silently reset.

Each run advances by at most `--window-seconds` (default 3600) and stops at the
current UTC time minus `--settle-seconds` (default 30). It adds
`--overlap-seconds` (default 60) before the checkpoint. A caught-up run is idle.
Repeated invocations are needed for catch-up and ongoing polling; scheduling is
a deployment concern that has not been configured. Untested
[systemd examples](scheduled-operation.md) show one way to do it.
Configured time intervals are bounded to 315360000 seconds (ten 365-day years) to
reject nonsensical or overflowing arithmetic. A collection clock earlier than
the last successful cycle or recorded failed attempt stops progress visibly
instead of backdating a batch. Failed attempts preserve the latest recorded
attempt time across retries and restarts; collection resumes when the clock
catches up. Health status also reports this clock regression.

`--reconcile-seconds` (default 86400) bounds a deeper historical recheck, scheduled
by `--reconcile-interval-seconds` (default 86400). The first resumed cycle may
recheck the known earlier history immediately. The regular and deeper queries
both must finish before that cycle commits. Reconciliation is clipped to the
configured beginning and any independently asserted source-history floor.
Events delayed beyond this horizon are not guaranteed to be discovered.

`--page-size`, `--max-pages`, `--max-records`, and `--timeout` retain the source
reader's bounds. Limits apply per query. A cycle issues one regular query and,
when due, one reconciliation query. A reconciliation range that exceeds the limits
is split in half, repeatedly, down to `--window-seconds`; every part must finish
before the cycle commits. A part no longer than the regular window that still
exceeds the limits fails the cycle with `collection_limit`, as a regular query
would. There are no automatic retries after source errors or
rate limits. Successful earlier cycles remain committed; a failed cycle does not
advance past its failed page.

## Atomic state and recovery

One OS advisory lock covers the collector's entire lifetime, including network
retrieval. A second opener using the same path reports `collector_busy`; status and maintenance also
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
unknown versions are rejected without automatic migration. Version 1 state is
also checked for expected column types, nullability, primary keys, and the
source-scoped cascading foreign key. A file with matching column names but
missing these constraints is rejected before changing its journal mode or data.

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
`--buffer-limit` defaults to 10000. `poll` accepts the same two options for the
health report in its output. Counts and buffer-threshold alerts expose
backlog growth without claiming a consumer has delivered anything. No external
alerting service is connected.

`status` exits 2 when alerts are present, 0 otherwise, and 1 on command/state
failure. `poll` exits 0 after a committed or idle cycle with an available health
report and 1 on collection or health-report failure. Its JSON also includes
health alerts, so catch-up can succeed while the checkpoint is still stale.
Collection failures record the phase, failed page and prior validated record
count where available, without event data.

Source-reader setup failures, including missing/invalid tokens, unreadable token
files, invalid origins, and CA-loading failures, are recorded with phase `setup`
for an already registered source. A later `status` exposes the failure until a
collection cycle succeeds. Setup performs no source request; it preserves stored
events, checkpoints, and history assertions. CA/context-loading errors use the
fixed `source_setup_failed` code rather than printing local paths or TLS details.
Invalid polling options and malformed time arguments fail before source setup.

A failed setup does not create a state file, directory, or new source registration.
When state does not yet exist, monitor the poll result directly. If existing state
is locked, corrupt, or cannot accept the diagnostic, the original setup error
remains visible alongside `failure_recording_error`. No checkpoint is reset to
recover from a setup error.

If persisting a failure diagnostic also fails, the command preserves the original
`error` and reports `failure_recording_error` separately. The current attempt's
`failure_phase`, `failed_page`, and `records_before_failure` appear at the top
level in this case; unavailable page details are null. Any included `health`
describes the last persisted state and may not contain this new failure. Monitor
each poll's exit status and result as well as periodic health: a later `status`
cannot report an error that could not be stored.

If reading health fails, `health_error` replaces the unavailable `health` report
without replacing an original collection error. A committed or idle cycle still
reports `complete: true`, with `health_error` and exit code 1. For a committed
cycle its records and checkpoint remain committed; a health-read failure does
not increment collection-failure counters or roll back progress. Resume from
the persisted checkpoint after resolving the local state problem. Health errors
alone do not establish a source-history gap or justify resetting a checkpoint.

`--history-start` accepts an independently verified earliest available history
boundary in whole-second ISO 8601. A checkpoint older than that boundary triggers
`source_history_gap`, issues no log query, and remains unchanged. An assertion is
persisted and reused until explicitly refreshed. It is not automatically verified
or updated by the source, so keep it current from independent information.

Without such an assertion, coverage is explicitly `unknown`. Empty queries, the
oldest returned record, or a successful bounded query cannot establish a retention
limit or prove that source history is complete. The collector does not infer a
gap from an empty period and does not silently jump a known gap.

## Backup and recovery

Use the explicit backup command to make a consistent snapshot of **all source
scopes**, events, checkpoints, history assertions, and failure diagnostics:

```sh
python3 -m attendance_bridge backup \
  --state-file /path/to/private-bridge-state/events.sqlite \
  --output-file /path/to/private-bridge-backups/snapshot.sqlite
```

The source state must already be initialized. Maintenance commands reject empty
or unrecognized databases instead of initializing them. Backup takes the same
exclusive collector lock as polling; if collection is running, retry after it
finishes. No source token, network request, or source change is needed.

The output directory follows the same owner-only rules as the state directory;
a missing final directory is created with mode 0700. The snapshot uses mode 0600.
Existing output files, directories, and symlinks are rejected without replacement.
The command uses SQLite's backup API to include committed WAL data, converts the
snapshot to a standalone database, checks SQLite structure and foreign keys,
publishes the completed file atomically, and syncs the output directory before
reporting completion. If that sync fails, the published file is removed and the
command fails. Stdout reports only completion or a fixed error code. Do not copy an active database file by itself: committed
records may still be in its WAL.

Backup is operator-triggered; there is no automatic schedule or rotation. Store
snapshots outside Git, protect any off-host copies, and apply the same retention,
access, and deletion policies as live state. A killed backup process can leave
an owner-only `.bridge-backup-*` temporary directory beside its output; after
confirming that no backup is running, remove such abandoned copies under the
same deletion policy. Process tests do not establish storage-device durability.

To restore:

1. Stop all scheduled polling and maintenance invocations for the state file.
2. Preserve the failed state's entire private directory for diagnosis, subject
   to its retention policy. Do not overwrite its database or mix a snapshot with
   its old `-wal` or `-shm` files.
3. Place a copy of the standalone snapshot in a new owner-only local directory,
   with mode 0600, and select that file with `--state-file`. Keep the original
   backup protected until recovery is verified.
4. Run `status` for each configured console scope. Review restored checkpoint
   ages, history assertions, and alerts. Independently refresh source-history
   coverage: the restored checkpoint may now precede available source history.
5. Resume bounded `poll` invocations without `--start`, using the same console
   scope and trusted source configuration. Overlapping source records deduplicate
   by their original identity; later history is collected again from the restored
   checkpoint. A known source-history gap still blocks progress visibly.
6. Verify resumed collection and health before restoring the schedule.

A snapshot can predate retention or source-deletion actions. Restoring it can
reintroduce deleted records and source registrations; reapply applicable deletions
before resuming and remove obsolete backup copies. Data no longer retained by
the source and absent from the snapshot cannot be recovered by the collector.
No automated in-place restore or source-history reset is provided.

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
to backups and snapshots. To decommission the collector, stop its processes,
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
source deletion, consistent WAL-inclusive backups, snapshot recovery/resume,
backup permissions and failure cleanup, simultaneous collection/diagnostic-write/
health-read failures, health failures after commit or while idle, and actual process exits immediately
before/after commit. A
trusted local HTTPS test exercises the durable CLI across fresh processes.
An additional trusted local HTTPS case sends a truncated later response whose
received body is still valid JSON. The reader rejects it, leaves records and the
checkpoint unchanged, and successfully replays after transport recovery.
The earlier suite passed 107 tests on Python 3.14.4 with SQLite 3.46.1. After the
hardlink review and regression fix, the full suite passed **109 tests** on Python
3.12.14 with SQLite 3.53.1 under both `umask 022` and `077`. Hardlinked database
and lock paths are rejected without damaging the active collector or changing
the linked file's permissions. No third-party Python package was installed.
`git diff --check` and local Markdown link checks passed.

The later explicit TLS-option update passed all 121 tests under both permission
masks, including a real local HTTPS polling process that succeeds with
`--insecure` and a fresh process that fails verification without it. The first
process's committed records remain intact and the failed cycle does not advance
the checkpoint. No live persistent pilot was performed for this update.

Live checks for the new persistent collector are pending; earlier
[source-reader live observations](read-only-spike.md) do not prove storage or
deployment acceptance. No destination connector is included.
See the [acceptance status](validation-status.md) for the consolidated evidence
and outstanding pilot checks.
