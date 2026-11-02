# Existing implementation candidates

Preliminary assessment, 2026-11-02. This is a shortlist, not a completed dependency audit.

## bootsie123/unifi-access-attendance

Repository: https://github.com/bootsie123/unifi-access-attendance

A TypeScript application integrating UniFi Access with SchoolPass. Its README documents Docker, dry-run mode, and matching UniFi Employee ID to SchoolPass External ID. It applies school attendance rules that are outside our scope.

Source reviewed during discovery:

- src/lib/UnifiAccessAPI.ts
- src/services/UnifiAccessService.ts

The client reads POST /api/v1/developer/system/logs with a door_openings topic, since/until filters, and page_num/page_size parameters. The service collects pages in a time window.

Issues to avoid copying:
- TLS certificate verification is disabled.
- Pagination uses an async Promise executor without an error rejection path, which can leave the outer promise pending when a request fails.

The project declares MIT licensing. Use it as a reference; do not assume its delivery model satisfies our recovery requirements. Current source and license must be rechecked before reuse.

## hjdhjd/unifi-access

Repository: https://github.com/hjdhjd/unifi-access

TypeScript client candidate. Documentation reviewed during discovery advertises token-authenticated official API support, including logs, as well as broader session-based APIs.

Before adoption, verify at a pinned release:
- official historical log query and pagination support;
- token-only operation without administrative username/password;
- timeout, cancellation, retry, and rate-limit behavior;
- configurable TLS trust and secure defaults;
- runtime requirements, packaging, license, and notices;
- real payloads from the pilot's Access version.

A realtime reconnect or topology refresh is not equivalent to recovering historical events.

## realworldtech/aiounifiaccess

Repository: https://github.com/realworldtech/aiounifiaccess

Python alternative with a documented system_logs manager and MIT license. Consider if it materially simplifies historical retrieval. Language selection remains provisional until the source-client spike.

## Decision gate

Prefer a maintained client when its historical API is suitable. A small direct official-API adapter is acceptable if the library adds unnecessary complexity or lacks required behavior; document why.

No third-party source code has been copied into this initial specification.
