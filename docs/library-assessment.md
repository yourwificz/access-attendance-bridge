# UniFi client assessment and first-spike decision

Source review: 2026-11-02. The revisions below were fetched from upstream and
their manifests and license files inspected. Versions are the manifests at those
exact commits, not a claim that a registry release or device compatibility was
verified. No third-party implementation was copied or vendored.

| Candidate | Evaluated revision | Version / license / runtime | Decision |
| --- | --- | --- | --- |
| [hjdhjd/unifi-access](https://github.com/hjdhjd/unifi-access/tree/f97f1bb97d52d1a8c40b7c66923e6bf2a154cb0c) | `f97f1bb97d52d1a8c40b7c66923e6bf2a154cb0c` | 2.0.1 / ISC (`LICENSE.md`) / Node >=22.20 | Strong future candidate; public connection lifecycle exceeds this log-only spike. |
| [realworldtech/aiounifiaccess](https://github.com/realworldtech/aiounifiaccess/tree/380f73489dc1ec901de0b576e869bcf5dde15720) | `380f73489dc1ec901de0b576e869bcf5dde15720` | 0.2.3 / MIT (`LICENSE`) / Python >=3.11 | Log method loses pagination metadata and models a different response schema. |
| [bootsie123/unifi-access-attendance](https://github.com/bootsie123/unifi-access-attendance/tree/175f943cad668994756eafe5ef68391b59591c57) | `175f943cad668994756eafe5ef68391b59591c57` | 0.0.5 / MIT (`LICENSE`) / Node >=20 | Reference application, not a suitable dependency. |

## hjdhjd/unifi-access

Reviewed `package.json`, `LICENSE.md`, `src/index.ts`,
`src/official/{logs,pages,dispatch}.ts`, `src/client/client.ts`, and
`src/transport/http.ts` at the revision above.

`OfficialSystemLogs.fetch()` supports token-authenticated historical log reads:
POST `/system/logs`, epoch-second filters in the body, pagination in the query,
and `data.hits` with `_id`, `@timestamp`, and `_source`. The documented permission
is `view:system_log`. Its types describe `event.published` in milliseconds. These
are upstream observations, not live verification against our pilot installation.

It supports cancellation and request deadlines, typed failures, and retries for
the read-only log POST, including transport/throttle handling. `verifyTls` must
be explicitly enabled (default false). The package depends on `undici` 8.11.0.

The public runtime export is `AccessClient`; the official facade and transport
are not independently constructible public exports. Token-only connection seeds
device/door state and opens notification connectivity, introducing permissions
and lifecycle requirements unrelated to a log-only probe. Its generic page
walker also treats absent pagination or an empty page as completion and accepts
changing totals. That does not meet this spike's strict partial-read diagnostics
without an additional page-validation layer. Reconsider this candidate when the
collector needs a broader client or a standalone public log transport becomes
available; do not import its private source paths.

## realworldtech/aiounifiaccess

Reviewed `pyproject.toml`, `LICENSE`, `aiounifiaccess/client.py`, `session.py`,
`api/system_logs.py`, `api/base.py`, and `models/system_log.py`.

The client uses token authentication and supports a request timeout and supplied
SSL context/CA file, but defaults to disabled verification and a fixed default
port (12445). Both can be overridden. Dependencies are `aiohttp>=3.9,<4` and
`pydantic>=2,<3`.

`SystemLogManager.fetch()` puts page counters in the JSON body, unwraps away the
top-level pagination, and parses the data as a list of models with `id`,
`timestamp`, and `source`. That differs from the hit envelope and query-string
pagination above and in the reference attendance application's client. Models also
default required identity/time fields to empty strings. Using private session
methods or replacing the log manager would lose most of the value of this dependency
for the spike.
The schema conflict needs a live controller check; no compatibility is assumed.

## bootsie123/unifi-access-attendance

Reviewed `package.json`, `LICENSE`, `src/lib/UnifiAccessAPI.ts`, and
`src/services/UnifiAccessService.ts`.

This is a TypeScript application that delivers attendance to a third-party service,
with identity matching and school rules beyond our scope. Its log query uses
`data.hits`, epoch-second bounds, query-string page counters, and top-level total.
However, its HTTPS agent sets `rejectUnauthorized: false`, errors can log response
data, and subsequent pages use async Promise executors with no rejection path.
A failed later page can leave collection pending. Do not copy this implementation
or its attendance logic.

## Decision: narrow direct historical-log adapter

Use an original Python 3.11+ standard-library adapter for this first spike, limited
to the single read-only official log endpoint. No general-purpose UniFi client,
websocket, topology discovery, user management, configuration change, or destination
writer is introduced. No external runtime dependency is required.

This choice retains the complete pagination envelope for strict validation and
keeps the token scoped to log reads. It verifies TLS by default, accepts an additional
trusted CA, honors inherited proxies, blocks redirects, bounds page count/record
count/response size, and propagates partial failures as fixed redacted codes.
Returning an in-memory batch happens only after all pages validate; the CLI emits
aggregate counts only. UTC source instants and console-scoped IDs are preserved.

The current reader also supports the user-requested explicit `insecure=True`
library option and `--insecure` CLI flag. They disable certificate and hostname
verification for the invocation without falling back silently or changing the
HTTPS-only endpoint restriction. The CLI exposes this mode in warnings and
aggregate diagnostics; a trusted CA remains preferred. See the
[spike guide](read-only-spike.md) for the security tradeoff.

The implemented schema is a testable hypothesis supported by the two TypeScript
sources, not a universal version adapter. See [the spike guide](read-only-spike.md)
for validation rules, deliberate limitations, and pending live checks. Runtime
choice and dependency selection can be revisited after the source schema is
verified on the actual console. Follow-up work now adds a
[neutral event contract](event-contract.md) and opt-in
[SQLite collection/checkpoints and retention commands](durable-collection.md),
using the same source reader and no new runtime dependency. Persistent collection
is tested with synthetic data only; production deployment remains pending.
Destination connectors and their mappings are separate future work.

## Storage runtime follow-up

The collector uses Python's built-in `sqlite3`, not an additional Python package.
The evaluated VM runs Python 3.14.4 and SQLite 3.46.1; its reported SQLite source
revision is `2024-08-13 09:16:08 c9c2ab54ba1f5f46360f1b4f35d849cd3f080e6fc2b6c60e91b16c63f69aalt1`.
This records the installed build, not an upstream-version pin or a deployment
compatibility claim. Upstream SQLite's delivered library is
[dedicated to the public domain](https://www.sqlite.org/copyright.html).
No SQLite source was copied or vendored. Production runtime versions must be
recorded separately from this test VM.
