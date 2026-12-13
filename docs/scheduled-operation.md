# Scheduled operation with systemd (examples)

The files in [`deploy/`](../deploy) are **examples** for running the collector
unattended on a Linux host with systemd. Nothing is installed by this repository.
Review and adapt them, then test them on the target host: see
[what has been tested](#what-has-been-tested). Run the
[pilot runbook](pilot-runbook.md) first; unattended collection should follow
recorded retention, access, and TLS decisions.

| File | Purpose |
| --- | --- |
| `deploy/attendance-bridge-job` | POSIX `sh` wrapper for the `poll`, `backup`, and `prune` jobs |
| `deploy/attendance-bridge-alert` | Failure hook: reports the failed job and host, never event data |
| `deploy/pilot_summary.py` | Aggregate-only summary of a backup snapshot, for pilot checks |
| `deploy/systemd/attendance-bridge@.service` | Template service; instances `poll`, `backup`, `prune` |
| `deploy/systemd/attendance-bridge-alert@.service` | Started by `OnFailure=` of the job service |
| `deploy/systemd/attendance-bridge-{poll,backup,prune}.timer` | Every 5 minutes; daily; daily |
| `deploy/systemd/bridge.env.example` | Non-secret configuration read by both services |

## Install

Run as root. Paths match the examples; change them consistently if needed.

1. Create a dedicated system account:

   ```sh
   useradd --system --home-dir /var/lib/attendance-bridge --no-create-home \
     --shell /usr/sbin/nologin attendance-bridge
   ```

2. Check out the reviewed revision of this repository at `/opt/attendance-bridge`,
   owned by root and readable by the service account. Run the test suite there
   (see the runbook) before relying on that runtime.

3. Create the configuration directory, environment file, token file, and CA file.
   The token file must be owned by the service account with mode 0600; the
   collector rejects any other owner or group/other permissions.

   ```sh
   install -d -m 0750 -o root -g attendance-bridge /etc/attendance-bridge
   install -m 0640 -o root -g attendance-bridge \
     /opt/attendance-bridge/deploy/systemd/bridge.env.example /etc/attendance-bridge/bridge.env
   install -m 0600 -o attendance-bridge -g attendance-bridge /dev/null /etc/attendance-bridge/token
   sh -c 'stty -echo; IFS= read -r t; stty echo; printf "%s\n" "$t" > /etc/attendance-bridge/token'
   install -m 0644 -o root -g root /path/to/verified-console-ca.pem /etc/attendance-bridge/console-ca.pem
   ```

   The `read` line takes the token from the keyboard without echoing it or
   leaving it in shell history. Then edit `/etc/attendance-bridge/bridge.env`.

4. Install the units:

   ```sh
   install -m 0644 -t /etc/systemd/system \
     /opt/attendance-bridge/deploy/systemd/*.service /opt/attendance-bridge/deploy/systemd/*.timer
   systemctl daemon-reload
   ```

5. First run and catch-up. Set `BRIDGE_START` (and, if independently verified,
   `BRIDGE_HISTORY_START`) in `bridge.env`, then run the poll job by hand and
   read its result:

   ```sh
   systemctl start attendance-bridge@poll.service
   journalctl -u attendance-bridge@poll.service -n 50 --no-pager
   ```

   Each run polls up to `BRIDGE_MAX_CYCLES` windows and stops early once a poll
   reports `"idle": true`. Repeat until it does. While the checkpoint is behind,
   `status` reports `stale_checkpoint`, so these runs fail and trigger the alert
   hook; that is expected during catch-up. After the first successful run,
   remove `BRIDGE_START` from `bridge.env` so a deleted scope can never be
   re-registered silently.

6. Enable the timers. Enable backup only after `BRIDGE_BACKUP_KEEP_DAYS` is set,
   and prune only after the retention period is decided and
   `BRIDGE_RETENTION_DAYS` is set; until then those jobs fail with a
   configuration error by design.

   ```sh
   systemctl enable --now attendance-bridge-poll.timer
   systemctl enable --now attendance-bridge-backup.timer
   systemctl enable --now attendance-bridge-prune.timer
   systemctl list-timers 'attendance-bridge*'
   ```

## Monitoring and alerts

A job service fails, and `OnFailure=` starts `attendance-bridge-alert@JOB.service`,
when the job script exits non-zero:

| Exit | Meaning |
| --- | --- |
| 1 | The collector failed: source, TLS, token, history gap, clock regression, or local state error. The JSON result in the journal has the fixed error code and health. |
| 2 | Poll succeeded, but `status` reported alerts: `stale_checkpoint`, `buffer_threshold`, `collection_failure`, `source_history_gap`, `clock_regression`, or `never_collected`. Also used by argparse for invalid options. |
| 3 | Configuration error in `bridge.env`, shown on stderr. |
| 4 | Another job held the job lock for `BRIDGE_LOCK_WAIT_SECONDS` (default 900). |

A run killed by `TimeoutStartSec=` (2 hours) also fails; it commits nothing and
leaves the checkpoint unchanged.

- **Alert delivery** is site-specific. Set `BRIDGE_ALERT_COMMAND` to a command that
  reads the message on stdin; without it, the alert is logged to the journal at
  critical priority only. The alert unit runs with `ProtectSystem=strict`, so a
  command that writes locally (for example a mail spool) may need a drop-in with
  `ReadWritePaths=` (`systemctl edit attendance-bridge-alert@.service`). Test it
  with `systemctl start attendance-bridge-alert@poll.service`.
- **Silence is not health.** If the host, systemd, or the timer stops, no job
  fails and no alert is sent. Set `BRIDGE_SUCCESS_COMMAND` to ping an external
  heartbeat monitor that alerts when pings stop.
- **Storage growth.** `buffer_threshold` counts stored events. Also monitor disk
  space for `/var/lib/attendance-bridge`, which holds state and local backups.
- **Logs.** The journal receives the collector's JSON results: aggregate counts,
  fixed codes, and checkpoint/attempt times, never tokens, console IDs, or event
  data. Restrict journal access and retention like other operational logs.

To check health by hand without polling, run `status` as the service account
while no job is running:

```sh
sudo -u attendance-bridge sh -c 'cd /opt/attendance-bridge && python3 -m attendance_bridge status \
  --state-file /var/lib/attendance-bridge/state/events.sqlite --console-id pilot-console'
```

## Retention and backups

- **Prune** deletes events first collected before now minus
  `BRIDGE_RETENTION_DAYS`. Keep retention longer than the reconciliation horizon
  (`--reconcile-seconds`, one day by default) plus any catch-up lag; otherwise
  reconciliation can collect pruned events again as new ones.
- **Backup** writes `events-YYYYMMDDTHHMMSSZ.sqlite` snapshots to
  `BRIDGE_BACKUP_DIR` and deletes snapshots older than `BRIDGE_BACKUP_KEEP_DAYS`.
  An event can therefore persist in snapshots for up to the retention period
  plus the keep period; set both with that in mind. Local snapshots share the
  host and disk with live state: copying them off-host is a separate,
  site-specific step that must follow the same retention and access rules.
- **Restore** follows the procedure in
  [durable collection](durable-collection.md#backup-and-recovery). Stop the
  timers first (`systemctl stop 'attendance-bridge-*.timer'`), and run prune on
  the restored state before re-enabling them.

## Behavior notes

- All jobs serialize on `BRIDGE_JOB_LOCK`, a lock separate from the collector's
  own state lock. Collector commands run by hand bypass it and fail with
  `collector_busy` while a job runs; stop the timers or retry.
- systemd never starts a second poll while one is still running, so polls never
  overlap.
- TLS uses `BRIDGE_CA_FILE` with normal verification. `--insecure` is
  deliberately not a configuration variable. Passing it through
  `BRIDGE_POLL_OPTIONS` (with `BRIDGE_CA_FILE` empty) disables certificate and
  hostname checks on every unattended run and does not satisfy the trusted
  source-identity check.
- Backup file names have one-second resolution; a second backup within the same
  second fails without replacing the first.

## What has been tested

- `systemd-analyze verify` (systemd 255) accepts the service and timer files with
  no warnings; `systemd-analyze calendar` confirms the timer schedules.
- The job and alert scripts ran under `dash` against a local HTTPS test console
  with a generated certificate: catch-up to idle, a health alert (exit 2),
  backup and snapshot expiry, prune, configuration errors (exit 3), lock timeout
  (exit 4), an untrusted certificate (exit 1), and both alert delivery paths.
  `pilot_summary.py` ran on the resulting snapshot and printed no identifiers.
- **Not tested:** running under systemd as services, the hardening options on a
  real host, `useradd` and `install` steps, mail or heartbeat delivery, and any
  live console.
