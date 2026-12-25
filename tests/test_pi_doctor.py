"""Installed host checks use synthetic NSS, sudo and systemd. No accounts or credentials."""
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_account_cli
from buzz_server import cli, pi_tools
from buzz_server.errors import Error


CHECK = ("doctor", "--account", "fixture", "--harness", "pi")
ACCESS = (*CHECK, "--check-access")
PATHS = ("/usr/bin/node", "/usr/local/bin/pi", "/usr/local/bin/pi-acp")


def prepared():
    return {"ready": True, "found": {"node": "22.19.0", "pi": "1.10.0", "pi_acp": "0.0.36"},
            "missing": [], "blocked": [], "available": [],
            "checks": {name: {"path": path, "status": "ready"}
                       for name, path in zip(("node", "pi", "pi_acp"), PATHS)}}


class PiDoctorTests(unittest.TestCase):
    def setUp(self):
        self.host = host = test_account_cli.DedicatedCliTests()
        host.setUp()
        self.addCleanup(host.doCleanups)
        self.call = host.call
        self.tools = self.enterContext(patch.object(pi_tools, "inspect", return_value=prepared()))
        self.install = self.enterContext(patch.object(pi_tools, "install", side_effect=AssertionError("read only")))
        self.enterContext(patch("buzz_server.account_process.run", return_value=SimpleNamespace(
            returncode=0, stdout=b"systemd")))
        self.sudo = host.run
        self.sudo.side_effect = None
        self.sudo.return_value = SimpleNamespace(returncode=0, stdout=b"111\n")

    def test_access_is_opt_in_fixed_and_needs_no_agent(self):
        # Bypass the harness's pre-existing empty state, as on a fresh host.
        self.host.store.root = self.host.store.root.parent / "fresh"
        for options in [(), ("--account", "fixture"), ("--harness", "pi")]:
            error = self.call("doctor", *options, "--check-access", success=False)
            self.assertEqual(error["code"], "usage")
        self.assertFalse(self.call(*CHECK)["pi"]["account_access_checked"])
        self.sudo.assert_not_called()
        with patch("buzz_server.dependencies.interactive", return_value=True):
            data = self.call(*ACCESS)
        self.assertTrue(data["pi"]["account_access_checked"])
        for field in ("credentials_checked", "runtime_started", "buzz_response_verified"):
            self.assertFalse(data[field])
        self.assertFalse(data["pi"]["provider_checked"])
        self.assertFalse(self.host.store.root.exists())
        self.sudo.assert_called_once()
        args, kwargs = self.sudo.call_args
        uid, gid = str(self.host.entry.pw_uid), str(self.host.entry.pw_gid)
        self.assertEqual(args[0], ["/usr/bin/sudo", "--non-interactive", "--user=#" + uid, "--group=#" + gid,
                                   "--", "/usr/bin/env", "-i", "PATH=/usr/bin:/bin", "LANG=C.UTF-8",
                                   "/usr/bin/python3", "-IBS", "-c", pi_tools.ACCESS_PROBE, uid, gid, *PATHS])
        self.assertEqual(kwargs, {"cwd": "/", "env": {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                                  "umask": 0o077, "stdin": subprocess.DEVNULL})
        self.install.assert_not_called()

    def test_interactive_check_explains_scope_and_verifies_each_account_without_installing(self):
        with patch("buzz_server.dependencies.interactive", return_value=True):
            plain = self.call(*ACCESS, "--verbose", structured=False)
        self.assertIn("fixture has permission", plain)
        self.assertIn("live tools", plain)
        self.assertIn("provider access", plain)
        self.assertIn("relay access", plain)
        for path in PATHS:
            self.assertIn(path, plain)
        self.assertEqual(self.sudo.call_args_list[0].args[0], ["/usr/bin/sudo", "--validate"])
        self.assertEqual(self.sudo.call_count, 2)
        # Another approved login uses the same host tools, with its own UID.
        other = SimpleNamespace(**{**vars(self.host.entry), "pw_name": "other",
                                   "pw_uid": self.host.entry.pw_uid + 1})
        self.host.entry = self.host.lookup.return_value = self.host.reverse.return_value = other
        data = self.call("doctor", "--account", "other", "--harness", "pi", "--check-access")
        self.assertTrue(data["pi"]["account_access_checked"])
        self.assertIn("--user=#" + str(other.pw_uid), self.sudo.call_args.args[0])
        self.install.assert_not_called()

    def test_missing_tools_get_an_exact_retry_before_any_sudo(self):
        self.tools.return_value = {**prepared(), "ready": False, "found": {"node": "22.19.0"},
                                   "missing": ["Pi 1.10.0", "pi-acp 0.0.36"]}
        for args in (CHECK, ACCESS):
            message = self.call(*args, success=False)["message"]
            for phrase in ("Node.js 22.19.0", "Pi 1.10.0", "pi-acp 0.0.36", "whole host",
                           "buzz-server prepare"):
                self.assertIn(phrase, message)
            self.assertTrue(message.endswith("buzz-server " + " ".join(args)))
        self.sudo.assert_not_called()

    def test_conflicts_give_the_administrator_one_recheck_without_an_install_offer(self):
        self.tools.return_value = {**prepared(), "ready": False, "found": {"node": "22.19.0"},
                                   "missing": ["Pi 1.10.0"], "blocked": ["Incompatible Pi installation."]}
        message = self.call(*ACCESS, success=False)["message"]
        self.assertIn("administrator", message)
        self.assertNotIn("buzz-server prepare", message)
        self.assertTrue(message.endswith("buzz-server " + " ".join(ACCESS)))
        self.sudo.assert_not_called()

    def test_denied_permissions_name_only_failed_launchers_and_never_suggest_a_reinstall(self):
        self.sudo.return_value = SimpleNamespace(returncode=0, stdout=b"101\n")
        error = self.call(*ACCESS, success=False)
        self.assertEqual(error["code"], "prerequisite_missing")
        self.assertIn("fixture cannot use /usr/local/bin/pi.", error["message"])
        self.assertNotIn("buzz-server prepare", error["message"])
        self.assertIn("--check-access", error["message"])

    def test_untrusted_output_or_sudo_failure_cannot_establish_permissions(self):
        for code, text in ((0, b"111\nSYNTHETIC-PRIVATE\n"), (0, b""), (1, b"111\n")):
            self.sudo.return_value = SimpleNamespace(returncode=code, stdout=text)
            error = self.call(*ACCESS, success=False)
            self.assertEqual(error["code"], "account_command_failed")
            self.assertIn("sudo", error["message"])
            self.assertIn("--check-access", error["message"])
        self.sudo.side_effect = subprocess.TimeoutExpired("SYNTHETIC-PRIVATE", 30)
        self.assertEqual(self.call(*ACCESS, success=False)["code"], "account_command_failed")

    def test_system_manager_timeout_stays_in_the_error_envelope_and_prevents_sudo(self):
        for failure in (OSError("SYNTHETIC-PRIVATE"), subprocess.TimeoutExpired("SYNTHETIC-PRIVATE", 30)):
            with patch("buzz_server.account_process.run", side_effect=failure):
                self.assertEqual(self.call(*ACCESS, success=False)["code"], "supervisor_unavailable")
        self.sudo.assert_not_called()

    def test_abbreviating_a_flag_cannot_request_sudo(self):
        with self.assertRaises(Error) as caught:
            cli.parser().parse_args([*CHECK, "--ch"])
        self.assertEqual(caught.exception.code, "usage")
        self.sudo.assert_not_called()

    def test_account_or_tool_changes_during_authorization_invalidate_the_result(self):
        self.tools.side_effect = [prepared(), {**prepared(), "ready": False}]
        self.assertEqual(self.call(*ACCESS, success=False)["code"], "pi_tools_changed")
        self.tools.side_effect = None
        self.sudo.reset_mock()

        def changed(*args, **kwargs):
            self.host.lookup.side_effect = KeyError()
            return SimpleNamespace(returncode=0)

        self.sudo.side_effect = changed
        with patch("buzz_server.dependencies.interactive", return_value=True):
            plain = self.call(*ACCESS, structured=False, success=False)
        self.assertEqual(plain, "")
        self.sudo.assert_called_once()
        self.assertEqual(self.sudo.call_args.args[0], ["/usr/bin/sudo", "--validate"])


class ProbeTests(unittest.TestCase):
    def test_permissions_as_a_real_unprivileged_login_without_running_any_launcher(self):
        with tempfile.TemporaryDirectory() as folder:
            paths = [Path(folder) / name for name in ("node", "pi", "pi-acp")]
            for path in paths:
                path.write_text("#!/bin/sh\ntouch executed\n")
                path.chmod(0o700)

            def check(uid):
                return subprocess.run(["/usr/bin/python3", "-IBS", "-c", pi_tools.ACCESS_PROBE,
                                       str(uid), str(os.getgid()), *paths], cwd=folder, env={},
                                      capture_output=True, timeout=5)

            self.assertEqual(check(os.getuid()).stdout, b"111\n")
            paths[0].chmod(0o600)
            paths[2].chmod(0o100)
            self.assertEqual(check(os.getuid()).stdout, b"010\n")
            self.assertNotEqual(check(0).returncode, 0)
            self.assertFalse((Path(folder) / "executed").exists())
