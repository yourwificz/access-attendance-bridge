# Collector acceptance status

Validation snapshot: 2026-11-04. UniFi Access Attendance Collector collects source
history, normalizes events, and stores batches with atomic checkpoints. It has
no destination connector or attendance-selection policy. Local synthetic
acceptance is complete for the scenarios below; production acceptance remains
pending. This report describes the working tree, not a released artifact.

## Automated checks passed

The earlier 2026-11-02 run passed **107 tests** on Linux, Python **3.14.4**, and
SQLite **3.46.1** using:

```sh
python3 -W error::ResourceWarning -m unittest discover
git diff --check
```

The suite requires OpenSSL and permission to bind local loopback sockets. It
uses synthetic source data, temporary local state, generated TLS certificates,
and child processes. It does not require a production token or controller.
The completed run emitted no resource warnings. No third-party Python package
was installed. Relative Markdown file links were checked locally as well.

Follow-up validation on 2026-11-04 passed all **107 tests** on Linux, Python
**3.12.14**, and SQLite **3.53.1**, under both `umask 022` and `umask 077`, with
resource warnings treated as errors. The permission fixtures now explicitly set
their public-directory mode after creation, so the checks exercise directory
rejection regardless of the inherited umask. CI runs the complete suite under
both masks on Python 3.11, 3.12, and 3.14. Current CI results must be checked on
the PR; configuring that matrix alone is not a passing result.

The pre-merge security review on 2026-11-04 found that a hardlink alias could
bypass the per-path process lock and give one database conflicting WAL paths.
Database and lock files now require a single filesystem link. Two regression
tests verify rejection without damaging the active collector or changing the
linked original's permissions. All **109 tests** passed locally under both
permission masks on Python 3.12.14 / SQLite 3.53.1 with resource warnings treated
as errors. The review also checked source TLS/token handling, redirects,
redaction, pagination bounds, contract validation, transactional recovery, and
backup/retention paths. This code review does not replace live deployment or
credential-scope checks.

The explicit TLS-option update passed **121 tests** under both permission masks
on Python 3.12.14 / SQLite 3.53.1 with resource warnings treated as errors.
Generated local certificates verify that untrusted and hostname-mismatched
certificates fail by default and succeed only with explicit insecure mode;
redirects remain blocked. CLI subprocesses exercise warnings, redacted mode
markers, partial failures, and a fresh polling process that resumes normal
verification after an insecure run. No live console was contacted for this update.

The collector review fixes passed **130 tests** under both permission masks on
Python 3.11.18 and 3.12.3 / SQLite 3.45.1 and Python 3.13.18 / SQLite 3.53.1, with
resource warnings treated as errors. New tests cover
splitting an oversized reconciliation range, the window-sized lower bound of that
split, poll health thresholds, early rejection of records with too many references,
token file ownership and whitespace, a failed rollback that keeps the original
error, and backup directory sync. Eight of the nine new tests fail against the
previous code; the ninth checks the lower bound of the new split.
No live console was contacted for this update.

| Acceptance area | Verified behavior | Evidence |
| --- | --- | --- |
| Bounded collection | Every reported page must validate; changing totals, repeated pages, limits, malformed records, and partial retrieval fail visibly | [Source tests](../tests/test_access_logs.py) |
| HTTP/TLS | Trusted local CA succeeds; untrusted/mismatched certificates fail by default and require explicit insecure mode; redirects remain blocked; bounded and truncated-response checks stay active | [HTTPS and transport tests](../tests/test_access_logs.py) |
| Neutral contract | Console-scoped identity, both UTC source instants and precision survive; unnecessary display names are dropped; unknowns stay unknown | [Contract tests](../tests/test_events.py) |
| Batch atomicity | Page, normalization, or persistence failure cannot commit partial events or advance the checkpoint | [Collector tests](../tests/test_collector.py), [storage tests](../tests/test_store.py) |
| Restart recovery | Committed state survives close/reopen; actual process exits before and after commit leave the expected records and checkpoint | [Storage tests](../tests/test_store.py) |
| Overlap and late records | Normal overlap and deeper reconciliation find synthetic late events; an oversized reconciliation range is split down to the regular window size; stable identities deduplicate; conflicting contents stop progress | [Collector tests](../tests/test_collector.py) |
| Event visibility | Visitor calls, blocked/incomplete outcomes, anonymous records, and unsupported source types remain represented without consumer eligibility rules | [Collector tests](../tests/test_collector.py), [contract tests](../tests/test_events.py) |
| History coverage | Operator-asserted history gaps block polling; empty queries do not establish complete history | [Collector tests](../tests/test_collector.py) |
| Clock safety | Future starts fail; rollback after a successful or failed attempt is detected across restarts without advancing progress | [Collector tests](../tests/test_collector.py) |
| State safety | Private permissions, process locking, hardlink/symlink rejection, schema constraints, foreign keys, and unknown database-version rejection are checked | [Storage tests](../tests/test_store.py) |
| Retention and recovery | Explicit pruning preserves checkpoints; source deletion is scoped; standalone WAL-inclusive snapshots preserve state and support resumed collection | [Storage tests](../tests/test_store.py), [CLI tests](../tests/test_collector_cli.py) |
| Failure observability | Setup failures persist for existing sources; original errors survive failed diagnostic writes or health reads; health failures cannot relabel a committed batch | [CLI tests](../tests/test_collector_cli.py) |
| CLI privacy | Diagnostics expose fixed codes and aggregate counts; tests check that synthetic token, identity, payload, and path markers do not appear | [CLI tests](../tests/test_collector_cli.py), [source tests](../tests/test_access_logs.py) |

These tests establish behavior under the tested conditions. They do not establish
hardware durability, source snapshot isolation, exhaustive source retention,
physical passage, or delivery to a future consumer. The local validation runs
used Python 3.12 and 3.14; Python 3.11 coverage is provided by the CI matrix when
its checks pass. Record deployment-specific runtime builds separately.

## Earlier live checks passed, with limits

The [source-reader report](read-only-spike.md#validation-and-results) records
bounded reads, immediate replay/overlap, observed categories and timestamps,
and an injected later-page failure on one installation. The operator reported
UniFi OS 5.1.33 / Access 4.3.24. Those probes used an explicitly authorized TLS
exception outside the repository CLI; the console's TLS identity and actual
least-privilege token assignment were not verified.

Those earlier observations are not live acceptance of the current working tree
or persistent collector. No new live query, persistent pilot, or production
deployment was performed for this validation snapshot. The repository reader
continues to verify TLS by default. Its current explicit `--insecure` option can
disable certificate and hostname checks for a requested invocation; it does not
verify source identity or change the limits of those earlier live observations.

## Remaining pilot and deployment checks

| Pending check | Required evidence |
| --- | --- |
| Trusted source identity | Successful bounded CLI read using the intended HTTPS origin and trusted CA, with normal TLS verification |
| Read-only permissions | Independently verified log-view-only token configuration; successful history reads without source management permissions |
| Installation behavior | Redacted findings for source ordering, interval boundaries, timestamp precision, labeled event categories, and available reader/direction fields |
| Actual history coverage | Independently established source retention settings and earliest available history; refreshed operator history assertion |
| Real delayed arrivals | Observation of delayed source records against overlap and reconciliation horizons; documented remaining discovery limits |
| Persistent pilot | Authorized retention period, private state location and backups, then bounded collection, restart/resume, duplicate replay, and recovery checked on the installation |
| Operational alerts | A selected scheduler and monitor that inspect every poll exit/result and periodic status, including stale checkpoints, queue thresholds, and failed diagnostic writes |
| Recovery and deletion | Restore rehearsal, applicable deletion reapplication, and verification that backup/snapshot handling follows the chosen retention policy |
| Runtime compatibility | Record the actual deployment Python/SQLite builds and execute the suite there before relying on that runtime |
| Source denial/throttling | Actual permission-denied and rate-limit behavior remains unverified; fixed-code behavior is covered synthetically |

The next installation step is a trusted, read-only bounded query. Persistent
collection follows only after deployment-specific retention and access decisions
are recorded. Use the [collection and recovery guide](durable-collection.md) and
the [pilot runbook](pilot-runbook.md), which lists the commands and the evidence
to record for each pending check. No scheduler, service, external alert delivery,
or automatic retention job has been installed by the current implementation;
[example systemd units and job scripts](scheduled-operation.md) are provided but
have not run on a real host.

Destination mappings, writes, provisioning, access policy changes, door controls,
attendance calculations, and connector delivery guarantees remain outside this
collector milestone.
