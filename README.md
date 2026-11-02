# Access Attendance Bridge

Collect UniFi Access events and deliver them to time-tracking, attendance, and school systems through modular connectors.

**Status:** read-only historical-log diagnostic spike with synthetic tests. Live
pagination, replay, and event classification passed for bounded windows on
UniFi OS 5.1.33 / Access 4.3.24. Timestamp precision is preserved; visitor calls,
blocked attempts, and incomplete attempts remain separate from reported access.
Live tests used an operator-authorized TLS exception; full acceptance remains
pending. No durable collector or destination connector yet.

## Read-only diagnostic

Python 3.11+, standard library only. Supply `UNIFI_ACCESS_TOKEN` securely and run
`python3 -m attendance_bridge --help`. The command requires an explicit HTTPS
origin, console scope, and start/end window; it validates every page and prints
aggregate diagnostics. It verifies TLS and fails visibly on partial retrieval.
See [usage and remaining live checks](docs/read-only-spike.md) and the
[client decision](docs/library-assessment.md).

Run synthetic tests with `python3 -m unittest discover -v` (OpenSSL and local
loopback sockets required). No iTop writes or UniFi configuration changes occur.

## First milestone

Read historical UniFi Access logs through the official API, then deliver individual events to the existing iTop Time Tracking extension without modifying iTop.

- Poll history with pagination, overlapping time windows, and recovery after interruption.
- Persist collected events before advancing the collection checkpoint.
- Match existing identities using explicit mappings; do not create or synchronize accounts.
- Represent each accepted event as a non-billable, zero-duration `TimeSpent` record.
- Preserve source identifiers for duplicate detection and recovery after an ambiguous write.
- Do not calculate attendance, working time, overtime, payroll, or school absences.

An unlock is not proof of physical passage. Direction remains unknown unless source data or an explicit reader configuration establishes it.

## Implementation

Start with [the implementation plan](docs/implementation-plan.md) and [the library assessment](docs/library-assessment.md). Coding agents must follow [AGENTS.md](AGENTS.md).

The first implementation must be read-only against UniFi. iTop writes follow only after the source schema and a controlled zero-duration test record have been verified. No credentials or live personal data belong in this repository.

## Future connectors

Eurofaktura, school systems, and other attendance applications are candidates, not supported integrations. Each connector must have a verified interface for the data it accepts. Payroll systems accepting only calculated summaries require a separate attendance processor outside this project's scope.

## License

[Apache License 2.0](LICENSE). Preserve applicable upstream licenses and notices when incorporating third-party code.
