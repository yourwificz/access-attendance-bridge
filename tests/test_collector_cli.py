"""CLI safety and redaction using synthetic sources and temporary state only."""

from contextlib import redirect_stdout
from datetime import timedelta
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from attendance_bridge.__main__ import main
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

    def invoke(self, args, *, reader=None, now=NOW):
        output = StringIO()
        with (patch("attendance_bridge.collector_cli.now_utc",return_value=now),
              patch("attendance_bridge.collector_cli.AccessLogReader",return_value=reader),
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

    def test_missing_state_status_does_not_create_files(self):
        status,result = self.invoke(["status",*self.common])
        self.assertEqual(status,1)
        self.assertEqual(result["error"],"state_not_found")
        self.assertFalse(self.path.exists())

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
