"""Restart an existing identity once. No real accounts, credentials or services."""
import contextlib
import io
import time
import unittest
from unittest.mock import patch

from buzz_server import cli, first_reply
from buzz_server.account_commands import Commands
from buzz_server.account_lifecycle import Lifecycle, manifest_path
from buzz_server.errors import Error
from buzz_server.storage import read_json, write_json
import test_account_cli
import test_cli


class RestartTests(unittest.TestCase):
    def dedicated(self, *, pi=False):
        host = test_account_cli.DedicatedCliTests()
        self.addCleanup(host.doCleanups)
        host.setUp()
        settings = read_json(host.config)
        if pi:
            settings.update(harness={"kind": "pi", "command": "/usr/local/bin/pi-acp"},
                            provider={"kind": "pi-managed"})
            self.enterContext(patch("buzz_server.runtime.check_system_tool"))
            self.enterContext(patch("buzz_server.runtime.node_version", return_value=(24, 24, 0)))
        settings.update(sender_policy={"mode": "allowlist", "allowlist": ["ab" * 32]},
                        session_policy="thread", memory_enabled=False)
        write_json(host.config, settings)
        host.create()
        host.model.effects.clear()
        host.requests.clear()
        return host

    def test_help_explains_interruption_and_boot_before_the_decision(self):
        self.assertIn("buzz-server restart scout", cli.parser().format_help())
        for command in ("stop", "restart"):
            text = io.StringIO()
            with self.assertRaises(SystemExit), contextlib.redirect_stdout(text):
                cli.parser().parse_args([command, "--help"])
            help_text = " ".join(text.getvalue().split())
            self.assertIn("after reboot", help_text)
            self.assertIn("interrupt a reply", help_text)
            self.assertIn("buzz-server " + command + " scout", help_text)
            if command == "restart":
                self.assertIn("no start is requested", help_text)
                self.assertIn("stopped agent will start", help_text)

    def test_stopped_goose_and_running_goose_use_one_verified_cycle(self):
        host = self.dedicated()
        before = host.call("status", "assistant")
        host.config.unlink()
        host.prompt.unlink()
        for started in (False, True):
            self.assertIs(host.model.active, started)
            host.model.effects.clear()
            host.requests.clear()
            with patch.object(Commands, "authenticate") as auth:
                after = host.call("restart", "assistant")
            auth.assert_called_once()
            self.assertEqual(host.model.effects, ["disable", "stop", "enable", "start"])
            self.assertEqual(host.requests, [("desired", {"identity": before["identity"], "desired": state})
                                             for state in ("stopped", "running")])
            self.assertTrue(host.model.active and host.model.enabled and after["runtime_started"])
            self.assertFalse(after["buzz_response_verified"])
            for field in ("identity", "revision", "configuration", "service_account", "deployment"):
                self.assertEqual(before[field], after[field])
        self.assertEqual(host.call("restart", "assistant", structured=False).strip(),
                         "assistant restarted. Automatic starts are on.")
        verbose = host.call("restart", "assistant", "--verbose", structured=False)
        self.assertIn(before["identity"], verbose)
        self.assertIn("Local runtime process observed.", verbose)

    def test_pi_keeps_approved_copy_and_worker_but_an_old_reply_is_historical(self):
        host = self.dedicated(pi=True)
        for fixture in host.upgrade_fixture():
            self.enterContext(fixture)
        host.call("worker", "upgrade", "assistant")
        host.call("prompt", "activate", "assistant", "--file", str(host.prompt))
        host.model.overrides["InvocationID"] = "12" * 16
        before = host.call("start", "assistant")
        evidence = first_reply._path(host.store, "assistant")
        write_json(evidence, {"signed": {"observed_at": int(time.time()), "invocation": "12" * 16,
                                         "revision": before["revision"], "identity": before["identity"]}})
        self.assertTrue(host.call("status", "assistant")["buzz_response_verified"])
        saved = (host.deployment_files.copy(), host.private_state, host.model.loaded_definition)
        host.model.effects.clear()
        control = host.model.control

        def new_invocation(operation):
            control(operation)
            if operation == "start":
                host.model.overrides["InvocationID"] = "34" * 16

        with patch.object(host.model, "control", side_effect=new_invocation):
            after = host.call("restart", "assistant")
        self.assertEqual(host.model.effects, ["disable", "stop", "enable", "start"])
        self.assertEqual(saved, (host.deployment_files, host.private_state, host.model.loaded_definition))
        self.assertEqual(after["deployment"], before["deployment"])
        self.assertEqual(after["identity"], before["identity"])
        self.assertEqual(after["configuration"], before["configuration"])
        self.assertFalse(after["buzz_response_verified"])
        self.assertTrue(after["diagnostics"]["reply"]["stale"])

    def test_denied_sudo_changed_unit_or_incomplete_edit_cannot_stop_the_worker(self):
        host = self.dedicated()
        host.call("start", "assistant")
        host.model.effects.clear()
        with patch.object(Commands, "authenticate", side_effect=Error("account_command_failed", "Denied.")):
            self.assertEqual(host.call("restart", "assistant", success=False)["code"], "account_command_failed")
        host.model.overrides["DropInPaths"] = "/unmanaged"
        self.assertEqual(host.call("restart", "assistant", success=False)["code"], "unit_conflict")
        host.model.overrides.clear()
        manifest = manifest_path(host.bindings, "assistant")
        write_json(manifest, {**read_json(manifest), "sender_policy_pending": True})
        self.assertEqual(host.call("restart", "assistant", success=False)["code"], "configuration_incomplete")
        self.assertEqual(host.model.effects, [])
        self.assertTrue(host.model.active and host.model.enabled)

    def test_failed_or_unconfirmed_stop_cannot_reenable_or_request_a_start(self):
        host = self.dedicated()
        for failure in ("disable", "stop", "remaining", "target", "changed"):
            with self.subTest(failure=failure), contextlib.ExitStack() as stack:
                host.model.enabled = host.model.active = True
                host.model.overrides.clear()
                host.model.effects.clear()
                host.model.fail = failure
                if failure == "remaining":
                    stack.enter_context(patch("buzz_server.account_supervisor.cgroup_empty", return_value=False))
                if failure == "target":
                    stack.enter_context(patch.object(Lifecycle, "target", side_effect=Error("target_report", "Denied.")))
                if failure == "changed":
                    def race(*args, **kw):
                        host.model.active = True
                    stack.enter_context(patch.object(Lifecycle, "target", side_effect=race))
                error = host.call("restart", "assistant", success=False)
                self.assertIn("No start was requested", error["message"])
                if failure == "target":
                    self.assertEqual(error["code"], "target_report")
                    self.assertIn("Systemd confirmed the stop", error["message"])
                    self.assertIn("dedicated account didn't confirm the stopped state", error["message"])
                    self.assertIn("inactive. Automatic starts are off", error["message"])
                    self.assertEqual(host.model.effects, ["disable", "stop"])
                elif failure == "changed":
                    self.assertIn("couldn't verify it again", error["message"])
                    self.assertIn("Systemd reports active", error["message"])
                else:
                    self.assertNotIn("Systemd confirmed the stop", error["message"])
                self.assertNotIn("enable", host.model.effects)
                self.assertNotIn("start", host.model.effects)

    def test_failed_start_and_lost_acknowledgement_report_observed_service_and_boot(self):
        host = self.dedicated(pi=True)
        host.model.fail = "start"
        error = host.call("restart", "assistant", success=False)
        self.assertIn("inactive. Automatic starts are on", error["message"])
        self.assertIn("\n  buzz-server status assistant", error["message"])
        self.assertIn("\n  buzz-server stop assistant", error["message"])
        host.model.fail = None
        host.model.effects.clear()
        control = host.model.control

        def lose_reply(action):
            control(action)
            if action == "start":
                raise KeyboardInterrupt

        with patch.object(host.model, "control", side_effect=lose_reply):
            error = host.call("restart", "assistant", success=False)
        self.assertEqual(error["code"], "interrupted")
        self.assertIn("active. Automatic starts are on", error["message"])
        self.assertEqual(host.model.effects, ["disable", "stop", "enable", "start"])
        self.assertTrue(host.call("status", "assistant")["runtime_started"])

    def test_operator_login_still_stops_before_start_and_preserves_identity(self):
        host = test_cli.CliTests()
        self.addCleanup(host.doCleanups)
        host.setUp()
        before = host.create()
        for _ in range(2):
            response = host.call("restart", "agent")
            self.assertTrue(response["runtime_started"] and test_cli.FakeSystemd.enabled)
            self.assertEqual(response["identity"], before["identity"])
        test_cli.FakeSystemd.fail_stop = True
        with patch.object(test_cli.FakeSystemd, "start") as start:
            self.assertEqual(host.call("restart", "agent", success=False)["code"], "stop_unverified")
        start.assert_not_called()
