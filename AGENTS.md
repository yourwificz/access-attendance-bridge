# Repository instructions

## Scope

Build an external modular bridge. The first source is UniFi Access and the first destination is the existing iTop Time Tracking extension.

- Do not modify iTop or its Time Tracking extension in this repository.
- Do not add activity types to iTop; that belongs to a separate project.
- Do not synchronize identities, create users, change access policies, or unlock doors.
- Do not calculate work sessions, attendance totals, payroll, or absences.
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
- Keep collection independent from destination delivery.
- Treat a destination timeout as an unknown outcome; reconcile before retrying.
- Keep unmatched or unsupported events visible for resolution.
- Preserve UTC source timestamps and use an explicit configured timezone for iTop serialization.
- Unknown direction must remain unknown; never alternate entry and exit as a heuristic.
- Use one destination writer initially. Do not claim exactly-once delivery without destination-side enforcement.
- Alert on collection failure, stale checkpoints, growing queues, and source history gaps.

## Security and data

Verify TLS; support a trusted CA rather than disabling certificate verification.
Use read-only source permissions and narrowly scoped destination permissions.
Never commit credentials, raw production events, personal identifiers, local databases, or exports.
Do not log authentication headers or full event payloads by default.
Use synthetic fixtures. Provide retention and deletion policies before production deployment.

## Validation

Test pagination, mid-batch failure, restart recovery, duplicates, delayed events, unknown identities, clock boundaries, and ambiguous successful destination writes.
Confirm zero-duration calendar rendering and unchanged work totals in a test iTop instance.
Report separately: automated checks passed, live checks passed, and checks still pending.
Keep the README short and accurate about what actually works.
