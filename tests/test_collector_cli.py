"""CLI safety and redaction using synthetic sources and temporary state only."""

from contextlib import redirect_stderr, redirect_stdout
from datetime import timedelta
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from attendance_bridge.__main__ import main
from attendance_bridge.access_logs import AccessLogReader
from attendance_bridge.collector_cli import load_token
from attendance_bridge.errors import BridgeError
from attendance_bridge.store import EventStore
from tests.test_collector import History, INSTANCE, NOW, START, source_hit


class DurableCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/"state.sqlite"
        self.common = ["--state-file",str(self.path),"--console-id",INSTANCE]

    def invoke(self, args, *, reader=None, now=NOW, real_reader=False, setup_error=None):
        output = StringIO()
        with (patch("attendance_bridge.collector_cli.now_utc",return_value=now),
              patch("attendance_bridge.collector_cli.AccessLogReader", return_value=reader,
                    side_effect=AccessLogReader if real_reader else setup_error),
              patch.dict(os.environ,{"UNIFI_ACCESS_TOKEN":"DO_NOT_PRINT_TOKEN"}),
              redirect_stdout(output)):
            status = main(args)
        text = output.getvalue()
        self.assertNotIn("DO_NOT_PRINT",text)
        self.assertNotIn("console.example",text)
        self.assertNotIn("00:15:00",text)
        return status,json.loads(text)

    def poll_args(self, *, first=True):
        args = ["poll",*self.common,"--base-url","https://console.example:14445","--page-size","1"]
        return args+["--start",START.isoformat()] if first else args

    def test_poll_status_and_resume_have_no_source_payloads(self):
        reader = History(source_hit("DO_NOT_PRINT_EVENT",15))
        status,result = self.invoke(self.poll_args(),reader=reader)
        self.assertEqual(status,0)
        self.assertEqual(result["inserted_events"],1)
        status,health = self.invoke(["status",*self.common,"--stale-seconds","20000"])
        self.assertEqual(status,0)
        self.assertEqual(health["buffered_events"],1)
        status,_ = self.invoke(["status",*self.common,"--buffer-limit","1"])
        self.assertEqual(status,2)
        status,result = self.invoke(self.poll_args(first=False),reader=reader)
        self.assertEqual(status,0)
        self.assertEqual(result["inserted_events"],0)

    def test_partial_failure_exit_includes_durable_health(self):
        reader = History(source_hit("a",15),source_hit("b",45))
        reader.fail = lambda w,n:n==2
        status,result = self.invoke(self.poll_args(),reader=reader)
        self.assertEqual(status,1)
        self.assertEqual(result["error"],"transport_error")
        self.assertEqual(result["health"]["failed_page"],2)
        self.assertEqual(result["health"]["buffered_events"],0)
        self.assertEqual(result["health"]["failure_phase"],"collection")

    def test_insecure_poll_warns_and_marks_success_or_setup_failure(self):
        for reader, setup_error, expected in ((History(source_hit("a", 15)), None, 0),
                                              (None, BridgeError("invalid_token"), 1)):
            with self.subTest(exit_code=expected), redirect_stderr(StringIO()) as errors:
                status, result = self.invoke(self.poll_args() + ["--insecure"],
                                             reader=reader, setup_error=setup_error)
            self.assertEqual(status, expected)
            self.assertEqual(result["tls_verification"], "disabled")
            self.assertEqual(errors.getvalue().count("WARNING:"), 1)
            self.assertIn("--insecure", errors.getvalue())
            self.assertNotIn("DO_NOT_PRINT", errors.getvalue())
            if expected:
                self.assertEqual(result["error"], "invalid_token")
                self.assertEqual(result["failure_phase"], "setup")

    def test_insecure_poll_failure_keeps_mode_visible_and_checkpoint_unchanged(self):
        reader = History(source_hit("a", 15), source_hit("b", 45))
        reader.fail = lambda window, number: number == 2
        with redirect_stderr(StringIO()) as errors:
            status, result = self.invoke(self.poll_args() + ["--insecure"], reader=reader)
        self.assertEqual(status, 1)
        self.assertEqual(result["tls_verification"], "disabled")
        self.assertEqual(result["error"], "transport_error")
        self.assertEqual(result["health"]["buffered_events"], 0)
        self.assertEqual(result["health"]["checkpoint_utc"], "2026-10-25T00:00:00.000Z")
        self.assertEqual(errors.getvalue().count("WARNING:"), 1)

    def test_tls_option_conflict_and_offline_insecure_flag_fail_before_io(self):
        cases = [self.poll_args() + ["--insecure", "--ca-file", "unused.pem"],
                 ["status", *self.common, "--insecure"],
                 ["forget-source", *self.common, "--insecure"],
                 ["prune", "--state-file", str(self.path), "--before", START.isoformat(), "--insecure"],
                 ["backup", "--state-file", str(self.path), "--output-file", str(self.path)+".bak", "--insecure"]]
        for args in cases:
            with self.subTest(command=args[0]):
                output, errors = StringIO(), StringIO()
                with (patch("attendance_bridge.collector_cli.AccessLogReader") as constructor,
                      redirect_stdout(output), redirect_stderr(errors)):
                    with self.assertRaises(SystemExit) as caught:
                        main(args)
                self.assertEqual(caught.exception.code, 2)
                constructor.assert_not_called()
                self.assertEqual(output.getvalue(), "")
                self.assertNotIn("WARNING:", errors.getvalue())
                self.assertFalse(self.path.exists())

    def block_source_updates(self):
        with EventStore(self.path) as store:
            store.ensure_source("unifi_access", INSTANCE, START)
            store.connection.execute("""CREATE TRIGGER fail_source_update BEFORE UPDATE ON sources
                BEGIN SELECT RAISE(ABORT,'DO_NOT_PRINT_DATABASE_DETAILS'); END""")

    def test_source_failure_and_diagnostic_write_failure_are_both_reported(self):
        self.block_source_updates()
        reader = History(source_hit("a", 15), source_hit("b", 45))
        reader.fail = lambda w, n: n == 2
        status, result = self.invoke(self.poll_args(first=False), reader=reader)
        self.assertEqual(status, 1)
        self.assertEqual(result["error"], "transport_error")
        self.assertEqual(result["failure_recording_error"], "state_write_failed")
        self.assertEqual(result["failure_phase"], "collection")
        self.assertEqual(result["failed_page"], 2)
        self.assertEqual(result["records_before_failure"], 1)
        self.assertEqual(result["health"]["buffered_events"], 0)
        self.assertIsNone(result["health"]["last_error"])
        with EventStore(self.path, create=False) as store:
            self.assertEqual(store.source("unifi_access", INSTANCE)["checkpoint_utc"],
                             "2026-10-25T00:00:00.000Z")
            store.connection.execute("DROP TRIGGER fail_source_update")
        reader.fail = None
        status, result = self.invoke(self.poll_args(first=False), reader=reader)
        self.assertEqual(status, 0)
        self.assertEqual(result["inserted_events"], 2)

    def test_failed_commit_and_failed_diagnostic_write_leave_no_partial_records(self):
        self.block_source_updates()
        status, result = self.invoke(self.poll_args(first=False), reader=History(source_hit("a", 15)))
        self.assertEqual(status, 1)
        self.assertEqual(result["error"], "state_write_failed")
        self.assertEqual(result["failure_recording_error"], "state_write_failed")
        self.assertEqual(result["failure_phase"], "persistence")
        self.assertEqual(result["health"]["buffered_events"], 0)
        with EventStore(self.path, create=False) as store:
            self.assertEqual(store.records("unifi_access", INSTANCE), ())
            self.assertEqual(store.source("unifi_access", INSTANCE)["checkpoint_utc"],
                             "2026-10-25T00:00:00.000Z")

    def test_health_read_failure_cannot_replace_original_collection_error(self):
        self.block_source_updates()
        reader = History(source_hit("a", 15), source_hit("b", 45))
        reader.fail = lambda w, n: n == 2
        with patch.object(EventStore, "health", side_effect=sqlite3.DatabaseError("DO_NOT_PRINT_DETAILS")):
            status, result = self.invoke(self.poll_args(first=False), reader=reader)
        self.assertEqual(status, 1)
        self.assertEqual(result["error"], "transport_error")
        self.assertEqual(result["failure_recording_error"], "state_write_failed")
        self.assertEqual(result["health_error"], "local_state_error")
        self.assertNotIn("health", result)
        self.assertEqual(result["failed_page"], 2)

    def test_health_failure_after_commit_reports_completed_collection(self):
        reader = History(source_hit("a", 15))
        with patch.object(EventStore, "health", side_effect=BridgeError("state_read_failed")):
            status, result = self.invoke(self.poll_args(), reader=reader)
        self.assertEqual(status, 1)
        self.assertTrue(result["complete"])
        self.assertEqual(result["inserted_events"], 1)
        self.assertEqual(result["health_error"], "state_read_failed")
        self.assertNotIn("error", result)
        with EventStore(self.path, create=False) as store:
            health = store.health("unifi_access", INSTANCE, NOW)
            self.assertEqual(health["buffered_events"], 1)
            self.assertEqual(health["checkpoint_utc"], "2026-10-25T01:00:00.000Z")
            self.assertEqual(health["consecutive_failures"], 0)
            self.assertIsNone(health["last_error"])
        status, result = self.invoke(self.poll_args(first=False), reader=reader)
        self.assertEqual(status, 0)
        self.assertEqual(result["inserted_events"], 0)

    def test_idle_health_failure_does_not_record_collection_failure(self):
        args = self.poll_args()
        args[args.index("--start")+1] = NOW.isoformat()
        reader = History()
        with patch.object(EventStore, "health", side_effect=sqlite3.DatabaseError("DO_NOT_PRINT_DETAILS")):
            status, result = self.invoke(args, reader=reader)
        self.assertEqual(status, 1)
        self.assertTrue(result["complete"])
        self.assertTrue(result["idle"])
        self.assertEqual(result["health_error"], "local_state_error")
        self.assertEqual(reader.calls, [])
        with EventStore(self.path, create=False) as store:
            state = store.source("unifi_access", INSTANCE)
            self.assertEqual(state["consecutive_failures"], 0)
            self.assertIsNone(state["last_attempt_utc"])

    def test_missing_state_status_does_not_create_files(self):
        status,result = self.invoke(["status",*self.common])
        self.assertEqual(status,1)
        self.assertEqual(result["error"],"state_not_found")
        self.assertFalse(self.path.exists())

    def test_real_setup_failures_persist_and_recovery_clears_alert(self):
        reader = History(source_hit("a", 15))
        self.invoke(self.poll_args(), reader=reader)
        cases = (
            (["--token-file", str(Path(self.tmp.name)/"DO_NOT_PRINT_MISSING_TOKEN")], "credential_file_error"),
            (["--token-file", str(Path(self.tmp.name)/"empty-token")], "invalid_token"),
            (["--ca-file", str(Path(self.tmp.name)/"DO_NOT_PRINT_MISSING_CA")], "source_setup_failed"),
            (["--base-url", "http://DO_NOT_PRINT_INVALID_ORIGIN"], "invalid_base_url"),
        )
        token = Path(self.tmp.name)/"empty-token"
        token.touch(mode=0o600)
        for count, (extra, code) in enumerate(cases, 1):
            with self.subTest(code=code):
                status, result = self.invoke(self.poll_args(first=False)+extra, real_reader=True)
                self.assertEqual(status, 1)
                self.assertEqual(result["error"], code)
                self.assertEqual(result["health"]["failure_phase"], "setup")
                self.assertEqual(result["health"]["consecutive_failures"], count)
                self.assertEqual(result["health"]["buffered_events"], 1)
                self.assertEqual(result["health"]["checkpoint_utc"], "2026-10-25T01:00:00.000Z")
                status, health = self.invoke(["status", *self.common, "--stale-seconds", "20000"])
                self.assertEqual(status, 2)
                self.assertEqual(health["last_error"], code)
                self.assertIn("collection_failure", health["alerts"])
        status, result = self.invoke(self.poll_args(first=False), reader=reader)
        self.assertEqual(status, 0)
        self.assertEqual(result["health"]["consecutive_failures"], 0)
        self.assertIsNone(result["health"]["failure_phase"])

    def test_setup_failure_on_first_run_creates_no_state_or_directory(self):
        self.path = Path(self.tmp.name)/"not-created"/"events.sqlite"
        self.common = ["--state-file", str(self.path), "--console-id", INSTANCE]
        status, result = self.invoke(self.poll_args(), setup_error=BridgeError("invalid_token"))
        self.assertEqual(status, 1)
        self.assertEqual(result, {"complete": False, "error": "invalid_token", "failure_phase": "setup"})
        self.assertFalse(self.path.parent.exists())

    def test_setup_failure_does_not_register_unknown_scope_or_change_history(self):
        self.invoke(self.poll_args(), reader=History())
        with EventStore(self.path, create=False) as store:
            previous = dict(store.source("unifi_access", INSTANCE))
        args = self.poll_args()
        args[args.index("--console-id")+1] = "unknown-scope"
        status, result = self.invoke(args, setup_error=BridgeError("invalid_token"))
        self.assertEqual(status, 1)
        self.assertNotIn("health", result)
        with EventStore(self.path, create=False) as store:
            self.assertIsNone(store.source("unifi_access", "unknown-scope"))
            self.assertEqual(dict(store.source("unifi_access", INSTANCE)), previous)

    def test_setup_error_survives_failed_diagnostic_write_and_health_read(self):
        self.block_source_updates()
        with patch.object(EventStore, "health", side_effect=sqlite3.DatabaseError("DO_NOT_PRINT")):
            status, result = self.invoke(self.poll_args(first=False), setup_error=BridgeError("invalid_token"))
        self.assertEqual(status, 1)
        self.assertEqual(result["error"], "invalid_token")
        self.assertEqual(result["failure_recording_error"], "state_write_failed")
        self.assertEqual(result["health_error"], "local_state_error")
        self.assertEqual(result["failure_phase"], "setup")

    def test_busy_store_cannot_replace_setup_error(self):
        with EventStore(self.path) as store:
            store.ensure_source("unifi_access", INSTANCE, START)
            status, result = self.invoke(self.poll_args(first=False), setup_error=BridgeError("invalid_token"))
            self.assertEqual(status, 1)
            self.assertEqual(result["error"], "invalid_token")
            self.assertEqual(result["failure_recording_error"], "collector_busy")
            self.assertEqual(store.source("unifi_access", INSTANCE)["consecutive_failures"], 0)

    def test_first_start_is_required_and_invalid_options_do_not_create_state(self):
        status,result = self.invoke(self.poll_args(first=False),reader=History())
        self.assertEqual(status,1)
        self.assertEqual(result["error"],"initial_start_required")
        other = Path(self.tmp.name)/"unused.sqlite"
        args = ["poll","--state-file",str(other),"--console-id",INSTANCE,
                "--base-url","https://console.example","--overlap-seconds","0"]
        status,result = self.invoke(args,reader=History())
        self.assertEqual(status,1)
        self.assertEqual(result["error"],"invalid_poll_options")
        self.assertFalse(other.exists())

    def test_poll_health_thresholds_match_status_options(self):
        status,result = self.invoke(self.poll_args()+["--buffer-limit","1","--stale-seconds","100000"],
                                    reader=History(source_hit("a",15)))
        self.assertEqual(status,0)
        self.assertIn("buffer_threshold",result["health"]["alerts"])
        self.assertNotIn("stale_checkpoint",result["health"]["alerts"])
        reader = History(source_hit("b",75))
        status,result = self.invoke(self.poll_args(first=False)+["--stale-seconds","0"],reader=reader)
        self.assertEqual(status,1)
        self.assertEqual(result["error"],"invalid_health_limits")
        self.assertEqual(reader.calls,[])

    def test_credential_owner_and_environment_whitespace(self):
        token = Path(self.tmp.name)/"token"
        token.write_text("DO_NOT_PRINT_TOKEN\n")
        token.chmod(0o600)
        with patch("attendance_bridge.collector_cli.os.geteuid",return_value=os.geteuid()+1):
            with self.assertRaisesRegex(BridgeError,"^insecure_credential_file$"):
                load_token(token)
        with patch.dict(os.environ,{"UNIFI_ACCESS_TOKEN":"DO_NOT_PRINT_TOKEN\n"}):
            self.assertEqual(load_token(None),"DO_NOT_PRINT_TOKEN")

    def test_credential_file_is_private_regular_and_never_printed(self):
        token = Path(self.tmp.name)/"token"
        token.write_text("DO_NOT_PRINT_TOKEN\n")
        token.chmod(0o600)
        self.assertEqual(load_token(token),"DO_NOT_PRINT_TOKEN")
        status,_ = self.invoke(self.poll_args()+["--token-file",str(token)],reader=History())
        self.assertEqual(status,0)
        token.chmod(0o644)
        with self.assertRaisesRegex(BridgeError,"^insecure_credential_file$"):
            load_token(token)
        link = Path(self.tmp.name)/"linked-token"
        link.symlink_to(token)
        with self.assertRaisesRegex(BridgeError,"^credential_file_error$"):
            load_token(link)
        fifo = Path(self.tmp.name)/"fifo"
        os.mkfifo(fifo,0o600)
        with self.assertRaisesRegex(BridgeError,"^insecure_credential_file$"):
            load_token(fifo)

    def test_explicit_retention_and_source_deletion_commands(self):
        self.invoke(self.poll_args(),reader=History(source_hit("a",15)))
        status,result = self.invoke(["prune","--state-file",str(self.path),"--before",
                                     (NOW+timedelta(hours=1)).isoformat()],now=NOW+timedelta(days=1))
        self.assertEqual(status,0)
        self.assertEqual(result["deleted_events"],1)
        with EventStore(self.path,create=False) as store:
            self.assertIsNotNone(store.source("unifi_access",INSTANCE))
        status,result = self.invoke(["forget-source",*self.common])
        self.assertEqual(status,0)
        status,result = self.invoke(["status",*self.common])
        self.assertEqual(status,1)
        self.assertEqual(result["error"],"source_not_found")

    def test_corrupt_database_error_is_redacted(self):
        self.path.write_text("DO_NOT_PRINT_PAYLOAD")
        self.path.chmod(0o600)
        status,result = self.invoke(["status",*self.common])
        self.assertEqual(status,1)
        self.assertEqual(result["error"],"state_open_failed")

    def test_backup_cli_restores_checkpoint_and_resumes_collection(self):
        reader = History(source_hit("DO_NOT_PRINT_EVENT", 15))
        self.invoke(self.poll_args(), reader=reader)
        snapshot = Path(self.tmp.name)/"DO_NOT_PRINT_BACKUP.sqlite"
        args = ["backup", "--state-file", str(self.path), "--output-file", str(snapshot)]
        status, result = self.invoke(args)
        self.assertEqual(status, 0)
        self.assertEqual(result, {"complete": True})
        with EventStore(snapshot, create=False) as restored:
            self.assertEqual(len(restored.records("unifi_access", INSTANCE)), 1)
        reader.hits.append(source_hit("DO_NOT_PRINT_LATE", 20))
        resumed = self.poll_args(first=False)
        resumed[resumed.index("--state-file")+1] = str(snapshot)
        status, result = self.invoke(resumed, reader=reader)
        self.assertEqual(status, 0)
        self.assertEqual(result["inserted_events"], 1)
        status, result = self.invoke(args)
        self.assertEqual(status, 1)
        self.assertEqual(result["error"], "backup_already_exists")

    def test_backup_missing_state_creates_no_snapshot(self):
        snapshot = Path(self.tmp.name)/"snapshot.sqlite"
        status, result = self.invoke(["backup", "--state-file", str(self.path),
                                      "--output-file", str(snapshot)])
        self.assertEqual(status, 1)
        self.assertEqual(result["error"], "state_not_found")
        self.assertFalse(snapshot.exists())

    def test_maintenance_refuses_to_initialize_empty_state(self):
        self.path.touch(mode=0o600)
        snapshot = Path(self.tmp.name)/"snapshot.sqlite"
        for args in (["status", *self.common],
                     ["backup", "--state-file", str(self.path), "--output-file", str(snapshot)],
                     ["prune", "--state-file", str(self.path), "--before", START.isoformat()],
                     ["forget-source", *self.common]):
            with self.subTest(command=args[0]):
                status, result = self.invoke(args)
                self.assertEqual(status, 1)
                self.assertEqual(result["error"], "unknown_state_schema")
                self.assertEqual(self.path.read_bytes(), b"")
        self.assertFalse(snapshot.exists())
