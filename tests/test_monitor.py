"""The monitor command through the public, redacted CLI contract."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import sys
import unittest
from unittest.mock import patch

import test_fleet
from buzz_server import cli, monitor, monitor_config, monitor_timer, monitor_transport
from buzz_server.storage import atomic


class MonitorTests(unittest.TestCase):
    local = test_fleet.FleetTests.local

    def setUp(self):
        test_fleet.FleetTests.setUp(self)
        self.local("private")
        self.file = self.store.root / "monitor.json"
        self.host = self.enterContext(patch.object(monitor_config, "machine", return_value="SYNTHETIC_host"))
        self.kuma, self.hook = self.store.root / "kuma", self.store.root / "hook"
        atomic(self.kuma, b"https://SYNTHETIC.test/api/push/SECRET?msg=OK&ping=&status=up\n")
        atomic(self.hook, b"https://SYNTHETIC.test/post?key=SECRET")
        self.setup = ("setup", "--host", "east", "--agent", "private=bee", "--kuma-file", str(self.kuma),
                      "--webhook-file", str(self.hook))
        self.deliver = self.enterContext(patch.object(monitor_transport, "deliver", return_value=True))

    def call(self, *args, error=None, structured=True):
        out, err = io.StringIO(), io.StringIO()
        argv = ["--state-dir", str(self.store.root), "--unit-dir", str(self.units), "monitor", *args]
        if structured:
            argv.insert(0, "--json")
        with (redirect_stdout(out), redirect_stderr(err),
              patch.object(cli.release, "before_command", side_effect=AssertionError("must stay offline"))):
            code = cli.main(argv)
        for secret in ("SYNTHETIC", "SECRET", "relay.example.test", "ab" * 32):
            self.assertNotIn(secret, out.getvalue() + err.getvalue())
        if error:
            self.assertEqual((code, out.getvalue()), (1, ""))
            self.assertEqual(json.loads(err.getvalue())["error"]["code"], error)
            return
        self.assertEqual((code, err.getvalue()), (0, ""))
        if not structured:
            return out.getvalue()
        value = json.loads(out.getvalue())
        self.assertEqual((value["schema_version"], value["operation"], value["ok"]), (1, "monitor", True))
        return value["data"]

    def test_preview_is_read_only_and_matches_next_send(self):
        self.call(error="monitor_missing")
        self.states["private"] = test_fleet.STOPPED
        self.call(*self.setup)
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        saved = self.file.read_bytes()
        preview = self.call("preview")
        self.assertNotIn("private", json.dumps(preview))
        self.assertEqual(preview["kuma"], {"status": "down", "msg": "unexpected_stop"})
        self.assertEqual(self.call()["collector"], "never")
        text = self.call("preview", structured=False)
        self.assertIn("nothing sent", text)
        self.assertIn("Expected to run", text)
        self.assertNotIn("\x1b", text)
        self.assertEqual(self.file.read_bytes(), saved)
        self.deliver.assert_not_called()
        result = self.call("send")
        self.assertEqual(self.deliver.call_count, 2)
        self.assertEqual(self.deliver.call_args.args[2], preview["webhook"][0])
        self.assertEqual(result["incidents"]["pending"], 0)
        self.assertEqual(self.call("status")["collector"], "recent")
        with patch("time.time", return_value=test_fleet.NOW + 151):
            self.assertEqual(self.call()["collector"], "stale")

    def test_alias_and_destination_consent(self):
        for args in (("--agent", "private=x"), ("--agent", "other=bee"), ("--agent", "other=not public")):
            self.call(*self.setup, *args, error="usage")
        for value in (b"http://SYNTHETIC.test/a", b"https://SECRET@example.org/a",
                      b"https://example.org/a#SECRET", b"https://example.org/a\nSECRET"):
            atomic(self.hook, value)
            self.call(*self.setup, error="monitor_endpoint")
        self.assertFalse(self.file.exists())
        atomic(self.hook, b"https://SYNTHETIC.test/SECRET")
        self.call(*self.setup)
        self.call(*self.setup[:-2], error="monitor_configured")
        atomic(self.units / monitor_timer.TIMER, b"unrelated")
        self.call(*self.setup[:-2], "--replace", error="monitor_configured")
        self.assertTrue(self.call()["webhook"])
        self.host.return_value = "different"
        self.call("send", error="monitor_host")
        self.deliver.assert_not_called()

    def test_refuse_unsafe_state_and_overlapping_sends(self):
        self.call(*self.setup)
        with monitor_config.lock(self.store.root):
            self.call("send", error="monitor_busy")
            self.call("preview")
        doc = json.loads(self.file.read_bytes())
        doc["settings"]["agents"]["rogue"] = "BAD\nSYNTHETIC"
        atomic(self.file, json.dumps(doc).encode())
        self.call("send", error="usage")
        self.file.chmod(0o644)
        self.call("send", error="monitor_state")
        self.deliver.assert_not_called()

    def test_incident_replay_after_interruption_and_failed_attempt(self):
        self.call(*self.setup)
        self.call("login", "private", "expired")
        self.deliver.side_effect = [True, KeyboardInterrupt()]
        self.call("send", error="interrupted")
        self.assertEqual(self.call()["collector"], "incomplete")
        initial = self.deliver.call_args.args[2]
        self.assertEqual(initial["reason"], "login_expired")
        self.deliver.side_effect = [True, False]
        self.call("send", error="monitor_delivery")
        self.assertEqual(initial, self.deliver.call_args.args[2])
        self.assertEqual(self.call()["collector"], "delivery_failed")
        self.call("login", "private", "inconclusive")
        self.assertEqual(self.call("preview")["webhook"], [])
        self.deliver.side_effect = None
        with patch("time.time", return_value=test_fleet.NOW + 60):
            retried = self.call("send")
            self.assertEqual(retried["kuma"]["status"], "down")
            self.assertEqual(retried["webhook"], [initial])
            self.call("login", "private", "verified")
            self.assertEqual(self.call("send")["webhook"][0]["event"], "recovered")
            self.call("login", "private", "clear")
            self.assertEqual(self.call("preview")["webhook"], [])

    def test_deadline_does_not_publish_healthy_coverage(self):
        self.call(*self.setup[:-2])
        with patch.object(monitor.signals, "scan", side_effect=monitor_transport.Deadline):
            result = self.call("send")
        self.assertEqual(result["kuma"], {"status": "down", "msg": "coverage_stale"})
        self.assertEqual(self.deliver.call_count, 1)
        self.assertEqual(self.call()["collector"], "coverage_stale")
        self.assertEqual(self.call("send")["kuma"]["status"], "up")

    def test_backward_step_keeps_kuma_running_and_holds_recovery(self):
        self.call(*self.setup[:-2])
        self.states["private"] = test_fleet.STOPPED
        self.call("send")
        self.states["private"] = test_fleet.ACTIVE
        with patch("time.time", return_value=test_fleet.NOW - 3600):
            self.assertEqual(self.call("preview")["signals"][0]["reason"], "coverage_stale")
            report = self.call("send")
            self.assertEqual(report["kuma"], {"status": "down", "msg": "coverage_stale"})
            self.assertEqual(report["incidents"]["open"], 2)
            self.assertEqual(self.call()["collector"], "coverage_stale")
        self.assertEqual(self.call("send")["kuma"]["status"], "up")
        self.assertEqual(self.deliver.call_count, 3)

    def test_backward_step_during_delivery_settles_a_newly_due_retry(self):
        self.call(*self.setup)
        self.states["private"] = test_fleet.STOPPED
        self.deliver.side_effect = [True, False]
        self.call("send", error="monitor_delivery")
        original = self.deliver.call_args.args[2]
        with patch("time.time", return_value=test_fleet.NOW + 55):
            samples = self.call("preview")["signals"]

        def acknowledge(*args):
            clock.return_value = test_fleet.NOW + 58
            return True

        self.deliver.side_effect = acknowledge
        with (patch("time.time", return_value=test_fleet.NOW + 62) as clock,
              patch.object(monitor.signals, "scan", return_value=samples)):
            result = self.call("send")
        self.assertEqual(result["webhook"], [original])
        self.assertEqual(result["incidents"]["pending"], 0)

    def test_guided_setup_and_hidden_input(self):
        argv = ["--unit-dir", str(self.units), "--state-dir", str(self.store.root), "monitor", "setup"]
        out, err = io.StringIO(), io.StringIO()
        with (redirect_stdout(out), redirect_stderr(err), patch.object(err, "isatty", return_value=True),
              patch.object(sys, "stdin", io.StringIO("east\nbee\ny\nn\n")),
              patch.object(sys.stdin, "isatty", return_value=True),
              patch("getpass.getpass", return_value=self.kuma.read_text().strip())):
            self.assertEqual(cli.main(argv), 0)
        self.assertIn("Public alias for private", err.getvalue())
        self.assertIn("bee", out.getvalue())
        self.assertNotIn("SECRET", err.getvalue() + out.getvalue())
        self.deliver.assert_not_called()

    def test_linger_and_unit_safety(self):
        self.call(*self.setup)
        with patch.object(monitor_timer, "linger", return_value=False):
            self.call("enable", error="monitor_linger")
        self.assertFalse(self.units.exists())
        names = (monitor_timer.SERVICE, monitor_timer.TIMER)
        running, enabled = set(), set()
        flags = {"DropInPaths": "", "ControlGroup": "", "NeedDaemonReload": "no", "MainPID": "0"}

        def manager(command, *args, **kwargs):
            if command == "daemon-reload":
                return ""
            name = args[0] if command == "show" else args[-1]
            self.assertIn(name, names)
            path = self.units / name
            if command == "show":
                props = {**flags, "LoadState": "loaded" if path.exists() else "not-found", "Id": name,
                         "ActiveState": "active" if name in running else "inactive",
                         "FragmentPath": str(path) if path.exists() else "",
                         "UnitFileState": "enabled" if name in enabled else "disabled"}
                return "\n".join(f"{k}={v}" for k, v in props.items())
            self.assertIn(command, {"enable", "start", "disable", "stop"})
            {"enable": enabled.add, "disable": enabled.discard, "start": running.add, "stop": running.discard}[command](name)
            return ""

        with (patch.object(monitor_timer.Systemd, "call", side_effect=manager),
              patch.object(monitor_timer, "linger", return_value=False)):
            self.assertEqual(self.call("enable", "--session")["timer"], "session")
            self.assertEqual(self.call()["timer"], "session")
            for name in names:
                self.assertNotIn("SECRET", (self.units / name).read_text())
            flags["DropInPaths"] = "/untrusted"
            self.call("disable", error="unit_conflict")
            self.assertTrue(enabled and running)
            flags["DropInPaths"] = ""
            self.call("disable")
            self.assertFalse(enabled or running or monitor_timer.installed(self.units))
            self.assertTrue(self.file.is_file())
            running.add(monitor_timer.SERVICE)
            self.call("enable", "--session", error="unit_conflict")
            self.assertFalse(monitor_timer.installed(self.units))
            running.clear()
            atomic(self.units / monitor_timer.TIMER, b"foreign")
            self.call("enable", "--session", error="unit_conflict")
            self.assertFalse((self.units / monitor_timer.SERVICE).exists())
