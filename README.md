# Access Attendance Bridge

Collect UniFi Access events and deliver them to time-tracking, attendance, and school systems through modular connectors.

**Status:** project specification. No runnable bridge or production-ready connectors yet.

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
