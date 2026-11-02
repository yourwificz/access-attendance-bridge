# Implementation plan

## 1. Read-only source spike

Collect a bounded historical window from a test UniFi Access console. Configure base URL explicitly from that installation's API documentation; do not assume a universal API port.

Verify:
- console and application version;
- timestamp units, event IDs, actor identifiers, result, authentication method, door and reader identifiers;
- whether direction is present or can be established from a specific reader;
- pagination, ordering, interval boundary semantics, and available history;
- successful credential use versus denied access, remote unlocks, anonymous exit buttons, and scheduled unlocks.

Output a redacted diagnostic summary. Synthetic fixtures should preserve schema without retaining real identities or credential data. Raw capture, if needed, must be explicitly enabled, stored outside Git, and access restricted.

Acceptance: the selected source client retrieves all pages of a known window and fails visibly on partial retrieval. Record the evaluated client revision and the actual controller version.

## 2. Controlled iTop write spike

Inspect the installed Time Tracking model; do not assume it matches the repository reference:
https://github.com/yourwificz/itop-time-tracking

Use the standard iTop API and an explicitly configured existing Activity. Do not create a ticket or Activity for every event.

Proposed TimeSpent mapping:
- user_id: mapped existing iTop User, not the API service account;
- contact_id: that user's existing contact;
- activity_id: configured existing Activity;
- org_id: explicitly verified organization appropriate for the pilot;
- start_date and end_date: both explicitly set to the source event time in the configured iTop timezone;
- duration: computed by iTop as zero;
- billable: 0;
- title: UniFi event label and door, with entry/exit only when established;
- description: human-readable source details and a deterministic machine marker;
- other required fields: valid existing model values, verified against the installed extension.

Example marker format: access-attendance-bridge:v1:<encoded-console-id>:<encoded-event-id>.
Use unambiguous encoding and escaping; treat all source text as untrusted.

Verify the API can retrieve the exact marker and return all matches. Zero matches, one match, multiple matches, and lookup failure must be distinct outcomes.

Acceptance:
- one test record belongs to the intended user;
- zero duration is stored and totals remain unchanged;
- its calendar visibility is verified without modifying iTop;
- duplicate lookup works;
- existing editing rights and reporting visibility are documented.

If zero-duration events are invisible under current settings, report that limitation before changing the representation. Do not silently create artificial worked time.

## 3. Durable collection and delivery

Proposed pilot deployment: one process with persistent SQLite storage on a local volume. Revisit storage for concurrent or hosted deployments. Avoid introducing a database server solely for this single-instance pilot.

Keep source collection, normalization, identity mapping, and destination delivery separate. Model:
- source instance and stable event identity;
- source time, receipt time, and minimal required event data;
- mapping status and normalized direction;
- destination state, attempt count, next attempt time, remote record ID, last error;
- collection checkpoint.

Use fixed bounded query windows. Persist events and checkpoint in one transaction after successful page retrieval; interrupted retrieval must be replayable. Use an overlap to capture late records and a configurable deeper reconciliation window. Unknown or malformed events require durable diagnostics, not silent loss.

Prevent concurrent runs against the same state store. A unique local event key prevents duplicate queue entries. Keep delivery state per connector so adding another destination does not require recollecting events.

For an iTop write:
1. Resolve identity and validate required fields.
2. Check the deterministic marker.
3. If exactly one record exists, verify its mapping and mark delivered.
4. If absent, create the record.
5. If the response is lost, mark delivery uncertain and reconcile before another create.
6. Multiple matches or unavailable lookup require investigation or deferred reconciliation.

This reduces duplicates but is not a claim of strict exactly-once delivery: unmodified iTop has no verified atomic uniqueness constraint for the marker. Unresolved in-flight writes must not trigger blind retries. Production acceptance depends on the tested API behavior.

## 4. Failure and recovery tests

- More than one page; failure on a later page.
- Duplicate source events and overlapping windows.
- Process termination before and after checkpoint commit.
- iTop outage while collection continues.
- iTop accepts a create but the response times out.
- Restart while a delivery is uncertain.
- Unknown or ambiguous identity mappings.
- Missing direction and anonymous events.
- Events spanning midnight and daylight-saving transitions.
- Delayed source events outside the normal overlap.
- Source history no longer covering the checkpoint.
- Repeated failures, invalid credentials, and rate limits.

Expose last successful collection, oldest undelivered event, queue size, and unresolved failures. Alert on a source gap rather than silently resetting the checkpoint.

## Out of scope

Identity provisioning; access control changes; iTop schema changes; new activity types; attendance calculations; payroll export; automatic school absences; webhook-only ingestion.

Additional systems become connector projects only after their interfaces and live test environments are available.
