# Repository instructions

## Scope

Build UniFi Access Attendance Collector: collect and normalize UniFi Access
events relevant to attendance tracking for future attendance-system integrations.
This project owns source collection, normalization, and an event boundary
independent of attendance-system vendors. Keep UniFi API behavior in the source
adapter. Attendance-system connectors and destination vendor choices are separate
future work; the collector must not depend on a particular attendance system.

- Do not implement destination connectors, destination-specific field mappings,
  business models, or writes as part of the current collector work.
- Do not name proposed destination products in the README, roadmap, contract,
  or core configuration. Retain product names where needed for accurate source
  documentation, upstream provenance, and licenses.
- Do not synchronize identities, create users, change access policies, or unlock doors.
- Do not calculate work sessions, attendance totals, payroll, or absences.
- Do not encode attendance eligibility in the collector. Future consumers define
  their own event-selection policies.
- Use historical polling as the primary collection mechanism. Webhooks are out of scope for the initial version.
- Use English for code, documentation, and commit messages.
- The first agent-created commit must use exactly: Initial commit.

## Before implementation

Read docs/implementation-plan.md and docs/library-assessment.md.
Evaluate existing clients before implementing another general-purpose UniFi API client.
Verify library versions and licenses from source; record the evaluated revision.
Do not claim hardware compatibility or delivery guarantees from documentation alone.

## Reliability

- Use stable source event identity scoped by console; do not deduplicate by person and timestamp alone.
- Persist each batch and its checkpoint atomically. Do not advance over a failed page.
- Keep source collection and normalized events independent from future connectors.
- Keep unmatched or unsupported events visible for resolution.
- Preserve UTC source timestamps and their reported precision. Presentation and
  destination serialization belong to future consumers.
- Unknown direction must remain unknown; never alternate entry and exit as a heuristic.
- Do not claim delivery guarantees for connectors that have not been implemented
  and verified.
- Alert on collection failure, stale checkpoints, growing queues, and source history gaps.

## Security and data

Verify TLS by default and support a trusted CA. Certificate verification may be
disabled only through the explicitly requested `--insecure` option (or its
library equivalent). Never fall back silently or persist that choice in state;
keep HTTPS and redirect blocking, and make insecure mode visible in diagnostics.
Use read-only source permissions. The collector must not require destination credentials.
Never commit credentials, raw production events, personal identifiers, local databases, or exports.
Do not log authentication headers or full event payloads by default.
Use synthetic fixtures. Provide retention and deletion policies before production deployment.

## Validation

Test pagination, mid-batch failure, restart recovery, duplicates, delayed events,
unknown source identities, unsupported event types, clock boundaries, and source
history gaps. Destination-specific acceptance checks belong to later connector work.
Report separately: automated checks passed, live checks passed, and checks still pending.
Keep the README short and accurate about what actually works.
