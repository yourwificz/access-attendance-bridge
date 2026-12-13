# Pilot runbook for a testing VM

This runbook closes the pending checks in
[validation status](validation-status.md#remaining-pilot-and-deployment-checks)
on a testing VM that can reach the console. Each step lists commands and what to
record. Run it before [scheduled operation](scheduled-operation.md).

**Record results redacted.** Never record or share tokens, console IDs, hostnames,
URLs, names, event IDs, or raw events. The collector's outputs are aggregate by
design; keep any private working notes (such as times of test events) off-repo.

Placeholders used below: `console.example:12445` for the console's API origin,
`pilot-console` for the scope, and dates. Replace them consistently.

## 0. Prepare the VM

From a checkout of the reviewed revision of this repository:

```sh
git rev-parse HEAD
python3 --version
python3 -c 'import sqlite3; print(sqlite3.sqlite_version)'
openssl version
(umask 022; python3 -W error::ResourceWarning -m unittest discover)
(umask 077; python3 -W error::ResourceWarning -m unittest discover)
```

Python 3.11 or later is required. **Record:** commit, Python, SQLite and OpenSSL
versions, and the test count and result for each mask (*Runtime compatibility*).

Create a private pilot directory, separate from any later production state, and
store the token in it without echoing it or leaving it in shell history:

```sh
P=~/bridge-pilot
install -d -m 0700 "$P"
(umask 077; stty -echo; IFS= read -r t; stty echo; printf '%s\n' "$t" > "$P/token")
```

## 1. Trusted TLS and a read-only token

1. Inspect the console certificate. The name used in `--base-url` must appear in
   its subject alternative names (as an IP entry if you connect by address):

   ```sh
   openssl s_client -connect console.example:12445 -servername console.example </dev/null 2>/dev/null \
     | openssl x509 -noout -subject -issuer -dates -ext subjectAltName
   ```

2. Obtain the certificate to trust. If an internal CA issued it, use that CA's
   certificate. If it is self-signed, save it, then compare its fingerprint with
   one obtained independently (for example from the console itself), because a
   certificate fetched over the network proves nothing by itself:

   ```sh
   openssl s_client -connect console.example:12445 -servername console.example </dev/null 2>/dev/null \
     | openssl x509 > "$P/console-ca.pem"
   openssl x509 -in "$P/console-ca.pem" -noout -fingerprint -sha256
   ```

   If the certificate does not cover the name or address you use, verification
   fails by design. Options: connect by a name the certificate does cover (for
   example through a hosts entry for the console address), or install a
   certificate with the right names on the console if it supports that.
   `--insecure` does not satisfy this check.

3. Confirm OpenSSL verifies the chain and name:

   ```sh
   openssl s_client -connect console.example:12445 -servername console.example \
     -CAfile "$P/console-ca.pem" -verify_return_error -verify_hostname console.example </dev/null 2>&1 \
     | grep 'Verify return code'
   ```

   Expect `Verify return code: 0 (ok)`.

4. Run a bounded read with normal verification over a recent hour:

   ```sh
   export UNIFI_ACCESS_TOKEN="$(cat "$P/token")"
   python3 -m attendance_bridge --base-url https://console.example:12445 --console-id pilot-console \
     --start 2026-12-14T08:00:00Z --end 2026-12-14T09:00:00Z --ca-file "$P/console-ca.pem"
   ```

   **Record:** exit 0, `"complete": true`, no `tls_verification` marker
   (*Trusted source identity*).

5. Check the token's permissions in the console's settings: it should allow only
   log viewing (`view:system_log` in the API documentation; confirm the name on
   this installation). Then create a temporary token **without** log permission
   and repeat step 4 with it; expect `"error": "forbidden"` (or
   `unauthenticated`). Delete the temporary token afterwards, and
   `unset UNIFI_ACCESS_TOKEN` when finished.
   **Record:** the permission set and both outcomes (*Read-only permissions*,
   part of *Source denial/throttling*).

## 2. Source behavior

With the operator's agreement, create known test activity and note the times
privately: an unlock with a test credential, a denied attempt, and a visitor
call if the installation has one.

1. **Categories.** Run the bounded read over a window containing them. Check
   `door_unlock_events`, `access_reported_events`, `blocked_events`,
   `incomplete_events`, `visitor_call_events`, and `unclassified_events`
   against what you did.
2. **Pagination.** Repeat the same window with `--page-size 1`, `2`, and `100`.
   `unique_events`, `duplicates`, and the category counts must not change.
3. **Window boundaries.** Query windows that end exactly at, and start exactly
   at, a test event's second. Record whether it is included at each endpoint.
   An earlier probe saw an event excluded at the upper endpoint; the
   collector's overlap is meant to cover that.
4. **Timestamp precision.** Read `precision_ms` from the pilot summary in step 4.
5. **History and retention.** Find the console's log-retention setting and
   record it. A query over a window near the claimed earliest date that returns
   records shows data exists; an empty result does not prove absence. Base
   `--history-start` on the independent setting, not on queries.
6. **Delayed arrivals.** After several days of steady polling (step 4), use the
   pilot summary's `discovery_delay` and `max_discovery_delay_seconds`. Delay
   up to the poll interval plus `--settle-seconds` is normal; events found much
   later were delivered late by the source (or polling stopped meanwhile;
   check the poll history). Choose `--overlap-seconds` and
   `--reconcile-seconds` with margin above what you observe.
7. **Rate limits.** Do not try to provoke throttling on a production console. If
   the API documentation states a limit and a test console exists, a short
   controlled burst may confirm `"error": "rate_limited"`; otherwise record "not
   tested live; fixed-code behavior covered by synthetic tests".

**Record:** the counts and outcomes above (*Installation behavior*, *Actual
history coverage*, *Real delayed arrivals*, *Source denial/throttling*).

## 3. Decisions to record

- Initial collection date (`--start`) and verified history start (`--history-start`).
- State directory, who may read it, retention period in days (longer than the
  reconciliation horizon plus catch-up lag), backup location, how long
  snapshots are kept, and any off-host copies.
- The Python and SQLite versions from step 0.

## 4. Persistent pilot

Use the job script by hand with a private pilot configuration; it repeats polls
while catching up, exactly as the scheduled job does:

```sh
cat > "$P/pilot.env" <<EOF
BRIDGE_HOME=$PWD
BRIDGE_STATE_FILE=$P/state/events.sqlite
BRIDGE_BACKUP_DIR=$P/backups
BRIDGE_JOB_LOCK=$P/job.lock
BRIDGE_BASE_URL=https://console.example:12445
BRIDGE_CONSOLE_ID=pilot-console
BRIDGE_TOKEN_FILE=$P/token
BRIDGE_CA_FILE=$P/console-ca.pem
BRIDGE_START=2026-12-07T00:00:00Z
BRIDGE_MAX_CYCLES=500
BRIDGE_BACKUP_KEEP_DAYS=30
EOF
set -a; . "$P/pilot.env"; set +a
deploy/attendance-bridge-job poll | tee -a "$P/poll.log"
```

Run it from the repository root. The last line is the `status` result.

1. **Bounded backfill.** Repeat until a poll reports `"idle": true` and `status`
   exits 0. **Record:** the number of polls, total `inserted_events`, and the
   final health.
2. **Restart and checkpoint recovery.** Do this during the backfill, while the
   checkpoint is still hours behind, so the poll has many pages to fetch. Note
   `checkpoint_utc` and `buffered_events` from `status`, then kill a poll
   mid-collection:

   ```sh
   python3 -m attendance_bridge status --state-file "$BRIDGE_STATE_FILE" --console-id pilot-console
   timeout -s KILL 5 python3 -m attendance_bridge poll --state-file "$BRIDGE_STATE_FILE" \
     --console-id pilot-console --base-url "$BRIDGE_BASE_URL" --token-file "$BRIDGE_TOKEN_FILE" \
     --ca-file "$BRIDGE_CA_FILE" --page-size 1
   python3 -m attendance_bridge status --state-file "$BRIDGE_STATE_FILE" --console-id pilot-console
   ```

   Expect an unchanged checkpoint and count after the kill, then a normal next
   run of the job script. If the poll finished within the 5 seconds, it simply
   succeeded; repeat with a busier window or a shorter timeout.
3. **Overlap without duplicates.** Run the job again soon after an idle result,
   and once with `BRIDGE_POLL_OPTIONS="--reconcile-interval-seconds 1"` to force
   reconciliation. Expect `"inserted_events": 0` unless events truly arrived
   late, and a `buffered_events` count that grows only by new events.
4. **A failed query leaves progress unchanged.** When at least two events are
   pending, run one poll with `--max-records 1` (same arguments as above,
   without `timeout`). Expect `"error": "collection_limit"`, then `status`
   showing that error, the same checkpoint, and the same count. Failures in the
   middle of pagination are covered by synthetic tests and an earlier live probe.
5. **Pilot summary.** Back up and summarize, counting delays only for events
   after steady polling began:

   ```sh
   deploy/attendance-bridge-job backup
   python3 -I deploy/pilot_summary.py "$(ls -1 "$P"/backups/events-*.sqlite | tail -n 1)" \
     --since 2026-12-14T00:00:00Z
   ```

   `re_observed_after_first_collection` above zero shows overlap re-reading
   events without duplicate rows.

**Record:** each outcome (*Persistent pilot*).

## 5. Recovery and deletion rehearsal

Rehearse on a restored copy, not on the pilot state itself:

```sh
R="$P/restored"
install -d -m 0700 "$R"
install -m 0600 "$(ls -1 "$P"/backups/events-*.sqlite | tail -n 1)" "$R/events.sqlite"
python3 -m attendance_bridge status --state-file "$R/events.sqlite" --console-id pilot-console
BRIDGE_STATE_FILE="$R/events.sqlite" BRIDGE_START= deploy/attendance-bridge-job poll
python3 -m attendance_bridge prune --state-file "$R/events.sqlite" --before 2026-12-14T00:00:00Z
python3 -m attendance_bridge forget-source --state-file "$R/events.sqlite" --console-id pilot-console
```

1. **Restore and resume.** `status` shows the snapshot's checkpoint; the poll
   resumes from it and deduplicates overlapping events.
2. **Pruning.** Expect `deleted_events` for events first collected before the
   cutoff, and an unchanged checkpoint in `status`. Pruning recent events and
   then polling with forced reconciliation shows why retention must exceed the
   reconciliation horizon: they are collected again.
3. **Source deletion.** Expect `deleted_events` with the scope's count; `status`
   then fails with `source_not_found`.
4. **Backups.** Apply the retention decision to snapshots and any off-host copies.

When the pilot is complete, delete it: `rm -rf "$P"` (pilot state, backups,
token, and logs), and delete any temporary console tokens.
**Record:** each outcome (*Recovery and deletion*).

## Recording results

Add the redacted evidence to [validation status](validation-status.md): date,
commit, runtime versions, and the outcome of each pending check, keeping the
remaining checks listed. Then continue with [scheduled operation](scheduled-operation.md).
