# Collector event contract v1

`attendance_bridge.events.BridgeEvent` is the collector's destination-independent
record for future attendance-system connectors. It does
not select an attendance-system vendor: `source.kind` identifies the source
adapter and source codes remain opaque outside that adapter.
`schema_version: 1` identifies its serialized format. Source normalization lives
in an adapter; the contract contains no destination model, user mapping,
attendance eligibility, business activity, duration, or worked-time calculation.

The UniFi adapter is `attendance_bridge.normalization.from_access`. It retains
every validated source event, including visitor calls, unsuccessful attempts,
unknown types, and events without an actor reference. A category or source result
is not evidence of physical passage or attendance.

## Shape

This example is entirely synthetic and illustrates the current UniFi Access
adapter. Its source kind and API codes identify that adapter, not a dependency
on a destination product:

```json
{
  "schema_version": 1,
  "source": {
    "kind": "unifi_access",
    "instance": "synthetic-console",
    "event_id": "synthetic-event",
    "type": "access.remotecall.request",
    "result": "SUCCESS"
  },
  "time": {
    "occurred_at": "2026-10-25T00:30:00.000Z",
    "published_at": "2026-10-25T00:30:00.945Z",
    "collected_at": "2026-10-25T04:00:00.000Z",
    "precision_ms": 1000
  },
  "classification": {
    "category": "visitor_call",
    "outcome": "unknown",
    "direction": "unknown"
  },
  "references": [
    {"kind": "door", "source_id": "synthetic-door"}
  ],
  "authentication_method": null
}
```

The event key is `(source.kind, source.instance, source.event_id)`. The instance
must consistently identify one source installation; the collector does not discover
or synchronize console identities. A repeated person/time is not an event key.

`occurred_at` retains the source's canonical timestamp; `published_at` preserves
its optional separate source instant. All serialized times are UTC with exactly
three fractional digits. `precision_ms` preserves the canonical source precision:
1, 10, 100, or 1000 ms. Its canonical timestamp must align with that precision.
No missing subsecond precision is invented. `collected_at` is the collection
cycle's observation time, recorded at millisecond precision; it is not an access
time. Source clock skew is not corrected or used to calculate attendance.

`source.type`, `source.result`, and `authentication_method` are bounded opaque
source codes or null. New source codes remain available for resolution even if
the adapter cannot classify them. Human-readable source messages are not retained.

| Field | v1 values |
| --- | --- |
| `category` | `door_unlock`, `visitor_call`, `unsupported` |
| `outcome` | `access`, `blocked`, `incomplete`, `unknown` |
| `direction` | `entry`, `exit`, `unknown` |
| Reference kind | `actor`, `door`, `reader` |

The current UniFi adapter always preserves unknown direction. An actor reference
is an opaque source ID, not a matched consumer identity. Names, email addresses,
display labels, credentials, and full source payloads are omitted. References are
deduplicated, deterministically ordered, and limited to 100 per record. The UniFi
adapter rejects a source record with more (actor plus door and reader targets) as
`too_many_references` during collection, reporting its page, rather than truncating
it. Missing references are allowed; identity resolution is outside the collector. The live
console represented 12 of 79 actor IDs as empty strings. The UniFi adapter treats
empty optional reference IDs as absent, while invalid reference types, whitespace
IDs, and malformed stable event IDs still fail visibly.

For UniFi, only the exact `access.door.unlock` type with result `ACCESS` yields
outcome `access`; `BLOCKED` and `INCOMPLETE` remain distinct. Visitor-call and
unclassified outcomes stay unknown, including a visitor call's `SUCCESS` result.
See [source validation](read-only-spike.md) for exact type mappings and precision
agreement rules. Known visitor calls are a supported transport category; they are
never selected or discarded by attendance policy.

## Compatibility and privacy

`to_dict`/`to_json` serialize records; `from_dict`/`from_json` validate them. The
v1 reader requires the exact documented shape, rejects unsupported versions and
invalid enums/times/references, and raises fixed error codes without input bodies.
Field additions or changes to serialized meanings require a new contract version
and an explicit migration. Unknown source codes do not require a version change:
they remain opaque codes with an unsupported category or unknown outcome.

Source references and event IDs are sensitive. Record serialization is an
explicit library/storage operation, never diagnostic stdout. The CLI prints
aggregates only. See [storage and retention](durable-collection.md) before enabling
persistence. There is no public HTTP API, export command, destination connector,
or consumer subscription interface in this milestone.

## Validation

The full synthetic suite passes 121 tests, including contract shape/version
validation, reference minimization, unknown values, precision, and storage/CLI
integration. A live in-memory check on the previously tested console round-tripped
all 79 records through v1 identically, preserving 67 actor references, 79 door
references, 77 authentication methods, and unknown direction for every record.
It used the existing operator-authorized TLS exception outside the repository;
no live event record or contract serialization was persisted or printed. This
does not establish live persistent-collector acceptance.
