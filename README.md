# Access Attendance Bridge

Collect and normalize UniFi Access events through an external modular bridge.
Destination connectors will be separate future work.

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
loopback sockets required). The current bridge reads source logs only.

## Next bridge milestones

- Define a versioned, connector-neutral event contract from the validated source data.
- Add durable historical polling with overlapping windows and restart recovery.
- Persist each collected batch and checkpoint atomically.
- Keep unsupported events visible and expose collection health and history gaps.

An unlock is not proof of physical passage. Unknown direction stays unknown.
The bridge does not calculate attendance or working time, synchronize identities,
or implement destination-specific models, mappings, or writes.

## Implementation

Start with [the implementation plan](docs/implementation-plan.md) and [the library assessment](docs/library-assessment.md). Coding agents must follow [AGENTS.md](AGENTS.md).

Source access remains read-only. No credentials or live personal data belong in
this repository. Future connectors will consume the bridge's event contract and
define their own destination behavior and acceptance checks.

## License

[Apache License 2.0](LICENSE). Preserve applicable upstream licenses and notices when incorporating third-party code.
