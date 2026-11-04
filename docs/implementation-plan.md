# Implementation plan

Build UniFi Access Attendance Collector to collect and normalize UniFi Access
events relevant to attendance tracking. Prepare source collection and a
destination-neutral event boundary first, keeping UniFi API behavior in the
source adapter. Future attendance-system connectors will complete the bridge to
destinations. Their vendor choices and business behavior are separate future
work; the shared contract must not depend on a particular attendance system.

## 1. Read-only source spike

Collect a bounded historical window from a test UniFi Access console. Configure
the base URL explicitly from that installation's API documentation; do not assume
a universal API port.

Verify:

- Console and application versions.
- Source event IDs, timestamp units and precision, actor identifiers, results,
  authentication methods, and door/reader fields.
- Event type codes, including visitor calls and unsuccessful attempts returned
  by the queried topic. Keep unsupported and unclassified records visible.
- Whether direction is explicitly present; never infer it by alternating events.
- Pagination, ordering, interval boundaries, overlapping queries, and available
  history.
- Observed source categories and outcomes against available labeled examples.
  Cover reported access, blocked/incomplete attempts, visitor calls, and unknown
  types without requiring examples of every unlock method.

Emit redacted aggregate diagnostics. Use synthetic fixtures; never commit real
identifiers or raw source events. Any explicitly authorized raw capture must
remain outside Git with restricted access and a defined deletion policy.

Acceptance: retrieve all reported pages of a bounded window and fail visibly on
partial retrieval. Record the evaluated client revision, actual installation
versions, live findings, and remaining checks. See [the spike guide](read-only-spike.md)
for implemented behavior and results.

## 2. Connector-neutral event contract

Define a versioned event contract based on the validated source data. The current
in-memory `Event` is a diagnostic model, not a finalized public connector API.
Contract v1 is now implemented separately as `BridgeEvent`; see
[its versioning, fields and privacy rules](event-contract.md). Consumer transport
APIs and destination connectors remain deferred.

The contract should preserve:

- Source instance and stable source event identity.
- UTC source timestamps, their reported precision, and collection time.
- Source type/result codes and normalized category/outcome.
- Explicitly known direction, with an unknown value otherwise.
- Minimal necessary source references and an unresolved/unsupported status where
  source data cannot be classified safely.

Keep source normalization separate from consumer decisions. Do not embed
destination field names, destination identities, record schemas, calendar
representations, business activities, or attendance calculations. Define data
minimization, compatibility, and versioning before making the contract public.
Keep product-specific API fields and classification rules at the source adapter
boundary; carry source kind and opaque codes in the contract without selecting a
destination vendor.
Attendance eligibility is a consumer policy, not a collector classification. Remote,
exit-button, and scheduled events are optional source-coverage cases, not required
collector acceptance scenarios. Retain their source meaning when encountered; do not
turn an unlock method into evidence of attendance.

Acceptance: synthetic contract examples preserve source identity and timestamps,
distinguish visitor calls and unsuccessful attempts from reported access, and
retain unknown values without a destination dependency.

## 3. Durable collection and health

Proposed pilot deployment: one process with SQLite storage on a local volume.
Revisit storage for concurrent or hosted deployments. Opt-in one-cycle polling
and private SQLite state are now implemented; the standalone diagnostic remains
memory-only. See [collection and retention](durable-collection.md). No background
service or live persistent deployment has been configured.

Use fixed bounded historical query windows. Persist each batch and its checkpoint
in one transaction only after all pages validate. Interrupted or failed retrieval
must replay without advancing the checkpoint. Use overlap and a configurable
deeper reconciliation window to capture delayed events.

Deduplicate by source instance and stable event ID. Preserve unsupported records
for resolution and keep diagnostics for malformed records without silently
losing source history. Prevent concurrent collectors from advancing the same
checkpoint. Keep collection independent of future connector availability.

Expose the last successful collection, checkpoint age, buffered event count, and
unresolved source failures. Alert on collection failures, stale checkpoints,
growing buffers, and history gaps rather than silently resetting progress.

Explicit consistent backups and a restore procedure are now implemented and
tested with synthetic state; see [backup and recovery](durable-collection.md#backup-and-recovery).
Choose deployment-specific retention, deletion, access controls, and recovery
procedures before persisting real data or deploying to production.

Acceptance: a failed batch leaves the checkpoint unchanged; a committed batch
survives restart; overlapping queries retain new late events without duplicating
existing records; source gaps remain visible.

## 4. Failure and recovery tests

- Multiple pages, including a later-page failure and replay.
- Duplicate events, conflicting duplicates, and overlapping windows.
- Process termination before and after batch/checkpoint commit.
- Unknown source identities and unsupported event categories.
- Timestamp precision, midnight, timezone offsets, and daylight-saving changes.
- Missing direction and anonymous events.
- Delayed events outside the normal overlap.
- Source history no longer covering the checkpoint.
- Repeated failures, invalid credentials, denied log permission, and rate limits.
- Retention/deletion and collection-health reporting once persistence exists.

Keep automated results, live observations, and pending checks separate. Do not
claim hardware compatibility, complete source history, or connector delivery
guarantees from source documentation or a successful bounded query alone.

## Deferred work

Destination connectors will consume the collector's event contract later. Each will
define its own mapping, permissions, delivery behavior, reconciliation, and
acceptance checks. No destination implementation is part of this plan.

Identity provisioning, access policy changes, door controls, attendance/work-time
calculations, payroll, absence rules, and webhook-only collection remain outside
the collector's scope.
