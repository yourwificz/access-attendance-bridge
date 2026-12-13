# UniFi Access Attendance Collector

Collects UniFi Access events relevant to attendance tracking for future
attendance-system integrations.

The collector reads the `door_openings` history topic, preserving reported access,
unsuccessful attempts, visitor calls, and unknown records for context. It does
not yet apply attendance-eligibility rules. The shared event contract stays
independent of attendance-system vendors; each future connector will define its
own selection, mapping, and delivery behavior. An access event is not proof of
attendance.

**Status:** read-only source reader, versioned neutral event contract, and opt-in
SQLite collection with atomic checkpoints, overlap/reconciliation, health status,
and explicit backup/retention/deletion commands. Source reads were live-tested on
UniFi OS 5.1.33 / Access 4.3.24 using an operator-authorized TLS exception.
Persistence is tested with synthetic data only; no production service is deployed.
No destination connector is implemented.

## UniFi Access read-only diagnostic

Python 3.11+, standard library only. Supply `UNIFI_ACCESS_TOKEN` securely and run
`python3 -m attendance_bridge --help`. The command requires an explicit HTTPS
origin, console scope, and start/end window; it validates every page and prints
aggregate diagnostics. It verifies TLS by default and fails visibly on partial
retrieval. Prefer `--ca-file` for a verified self-signed console certificate or
its issuing CA. Both the diagnostic and `poll` commands also accept an explicit
`--insecure` option to disable certificate and hostname verification for that
invocation; it cannot be combined with `--ca-file`. Insecure mode permits server
impersonation that can expose the token and events, and is marked in stderr and
JSON diagnostics.
See [usage and remaining live checks](docs/read-only-spike.md) and the
[client decision](docs/library-assessment.md).

For opt-in persistence, run `python3 -m attendance_bridge poll --help` and read
[collection, health, and retention](docs/durable-collection.md). One invocation
processes one bounded step; it does not install a background service. Future
consumers can use the [neutral event contract v1](docs/event-contract.md).

Run synthetic tests with `python3 -m unittest discover -v` (OpenSSL and local
loopback sockets required). The collector reads source logs only.

## Remaining collector acceptance

Verify trusted TLS, log-view-only token scope, actual source-history coverage,
and real delayed-event behavior. Define production retention and deployment
procedures before enabling live persistence. External scheduling and alert
delivery are not configured.
See [acceptance evidence and pending checks](docs/validation-status.md), the
[pilot runbook](docs/pilot-runbook.md) for closing them on a testing VM, and
[example systemd units](docs/scheduled-operation.md) for unattended operation.

An unlock is not proof of physical passage. Unknown direction stays unknown.
The collector does not calculate attendance or working time, synchronize identities,
or implement destination-specific models, mappings, or writes.

## Implementation

Start with [the implementation plan](docs/implementation-plan.md) and [the library assessment](docs/library-assessment.md). Coding agents must follow [AGENTS.md](AGENTS.md).

Source access remains read-only. No credentials or live personal data belong in
this repository. Future connectors will consume the collector's event contract and
define their own destination behavior and acceptance checks.

## License

[Apache License 2.0](LICENSE). Preserve applicable upstream licenses and notices when incorporating third-party code.
