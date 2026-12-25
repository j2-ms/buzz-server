"""Attended checks against a synthetic manager. No agent or relay is contacted."""
import contextlib
import fcntl
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

import test_accounts
from test_account_cli import OPERATOR_NPUB
from buzz_server import account_lifecycle, accounts, cli, first_reply, terminal
from buzz_server.account_commands import Commands
from buzz_server.account_supervisor import AccountSystemd
from buzz_server.errors import Error
from buzz_server.storage import atomic, read_json, write_json


class ReplyTest(unittest.TestCase):
    def setUp(self):
        test_accounts.AccountTests.setUp(self)
        self.binding = self.bindings.reserve("luna", "fixture")
        self.now = int(time.time())
        self.enterContext(patch("time.time", return_value=self.now))
        self.owner = "cd" * 32
        self.doc = {"version": 1, "id": "luna", "phase": "ready", "harness": "pi", "identity": "ab" * 32,
                    "revision": 7, "desired": "running"}
        self.manifest = account_lifecycle.manifest_path(self.bindings, "luna")
        write_json(self.manifest, self.doc)
        self.path = first_reply._path(self.store, "luna")
        self.state = {"ActiveState": "active", "SubState": "running", "MainPID": "42", "Type": "notify",
                      "UnitFileState": "enabled", "InvocationID": "a1" * 16}
        self.enterContext(patch.object(AccountSystemd, "inspect", return_value=self.state))
        self.status = self.enterContext(patch.object(Commands, "startup_status", return_value=b""))
        self.authenticate = self.enterContext(patch.object(Commands, "authenticate"))
        self.key_input = self.enterContext(patch.object(terminal, "_private_line", return_value=self.owner))
        self.verify = self.enterContext(patch.object(first_reply, "verify", return_value=("signed_reply", self.now)))
        self.run.side_effect = AssertionError("No real system commands or service effects")

    @contextlib.contextmanager
    def tty(self, *answers):
        tty = io.StringIO("".join(f"{answer}\n" for answer in answers))
        self.out, self.err = io.StringIO(), io.StringIO()
        tty.isatty = self.out.isatty = self.err.isatty = lambda: True
        with (patch.object(sys, "stdin", tty), contextlib.redirect_stdout(self.out),
              contextlib.redirect_stderr(self.err)):
            yield

    def guide(self, *answers, **kwargs):
        with self.tty(*answers):
            return first_reply.guide(self.store, "luna", **kwargs)

    def view(self):
        return account_lifecycle.Lifecycle(self.store, self.binding).view(read_json(self.manifest))

    def test_pausing_and_disconnect_keep_the_same_code_and_do_not_probe(self):
        with self.assertRaises(KeyboardInterrupt):
            self.guide(owner=self.owner, name="Luna", verbose=True)
        self.assertIn('"Luna"', self.out.getvalue())
        self.assertIn("15 minutes", self.out.getvalue())
        saved = read_json(self.path)["pending"]
        self.assertEqual(saved["owner"], self.owner)
        self.assertIn(saved["code"], self.out.getvalue())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.path.parent.stat().st_mode & 0o777, 0o700)
        result = self.guide("")
        self.assertEqual(read_json(self.path)["pending"], saved)
        self.assertIn("already sent", self.out.getvalue())
        self.assertNotIn("Channel members", self.out.getvalue())
        self.assertIn("Type ?", self.out.getvalue())
        self.guide("?", "")
        self.assertIn("Channel members", self.out.getvalue())
        self.assertIn(first_reply.request(saved["code"]), self.out.getvalue())
        self.assertEqual(read_json(self.path)["pending"], saved)
        self.assertNotIn("15 minutes", self.out.getvalue())
        self.assertIn("buzz-server check luna", first_reply.render(result))
        self.assertFalse(result["buzz_response_verified"])
        self.authenticate.assert_not_called()
        self.verify.assert_not_called()
        self.assertEqual(read_json(self.manifest), self.doc)

    def test_home_hint_only_for_an_active_unexpired_check_without_any_writes(self):
        self.assertFalse(first_reply.pending(self.store, "luna"))
        self.guide("later")
        with (patch.object(Path, "mkdir", side_effect=AssertionError("inspection created a directory")),
              patch.object(type(self.store), "lock", side_effect=AssertionError("unexpected mutation lock"))):
            self.assertTrue(first_reply.pending(self.store, "luna"))
            with patch.dict(self.state, InvocationID="12" * 16):
                self.assertFalse(first_reply.pending(self.store, "luna"))
            with patch("time.time", return_value=self.now + first_reply.WINDOW):
                self.assertFalse(first_reply.pending(self.store, "luna"))
        self.authenticate.assert_not_called()
        self.guide("c")
        self.assertFalse(first_reply.pending(self.store, "luna"))

    def test_only_the_same_setup_approval_provides_the_name_owner_and_relay(self):
        # Completed receipts from before worker pinning still carry these
        # public details. They can never be used to finish creation.
        note = {"version": 1, "binding": self.binding.document(), "attempt": "ef" * 16,
                "name": "Moonbeam", "phase": "done", "identity": self.doc["identity"], "revision": 7,
                "owner": self.owner, "relay": "wss://relay.example.test/private", "tested": 0}
        path = accounts.setup_path(self.store, "luna")
        write_json(path, note)
        self.guide("later")
        record = read_json(self.path)["pending"]
        self.assertIn("Moonbeam", self.out.getvalue())
        self.assertEqual(record["owner"], self.owner)
        self.assertEqual(record["relay_sha256"], sha256(note["relay"].encode()).hexdigest())
        self.assertNotIn(note["relay"], self.out.getvalue() + self.path.read_text())
        with self.assertRaises(Error):
            self.guide("check", owner="aa" * 32)
        for change in ({"revision": 6}, {"identity": "00" * 32},
                       {"binding": {**note["binding"], "account": "another"}}):
            write_json(path, {**note, **change})
            self.guide("later")
            self.assertNotIn("Moonbeam", self.out.getvalue())
            self.assertIsNone(read_json(self.path)["pending"]["owner"])
            self.assertIsNone(read_json(self.path)["pending"]["relay_sha256"])
        atomic(path, b"PRIVATE")
        self.assertFalse(first_reply.pending(self.store, "luna"))
        self.assertFalse(self.view()["buzz_response_verified"])
        self.authenticate.assert_not_called()

    def test_operator_key_is_bound_before_sudo_and_resumed_only_for_this_code(self):
        write_json(self.manifest, {**self.doc, "identity": "ef" * 32})
        write_json(accounts.setup_path(self.store, "luna"), {
            "version": 1, "binding": self.binding.document(), "identity": "ef" * 32,
            "phase": "done", "tested": 0, "revision": 7})
        self.guide("later")
        original = read_json(self.path)["pending"]
        self.assertIsNone(original["owner"])
        self.key_input.assert_not_called()
        self.key_input.side_effect = ["nsec1PRIVATE", OPERATOR_NPUB]
        self.authenticate.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.guide("c")
        self.verify.assert_not_called()
        self.assertEqual(read_json(self.path)["pending"], {**original, "owner": "ab" * 32})
        for private in ("PRIVATE", OPERATOR_NPUB):
            self.assertNotIn(private, self.out.getvalue() + self.err.getvalue() + self.path.read_text())
        self.authenticate.side_effect = None
        self.assertTrue(self.guide("c")["buzz_response_verified"])
        self.assertEqual(self.verify.call_args.args[1]["owner"], "ab" * 32)
        self.assertEqual(self.key_input.call_count, 2)
        self.guide("later")
        self.assertIsNone(read_json(self.path)["pending"]["owner"])

    def test_an_enrolled_owner_is_already_pinned(self):
        write_json(self.manifest, {**self.doc, "enrolled_owner": self.owner})
        self.assertTrue(self.guide("c")["buzz_response_verified"])
        self.key_input.assert_not_called()
        self.assertEqual(self.verify.call_args.args[1]["owner"], self.owner)

    def test_operator_can_skip_a_key_or_confirm_manually_if_input_cannot_be_hidden(self):
        self.key_input.side_effect = [self.doc["identity"], "", Error("private_input", "PRIVATE")]
        result = self.guide("c", "c", "c", "s", "yes")
        self.assertEqual(self.key_input.call_count, 3)
        self.assertNotIn("PRIVATE", self.out.getvalue() + self.err.getvalue())
        self.assertEqual(result["outcome"], "operator_confirmed")
        self.assertFalse(self.view()["buzz_response_verified"])
        self.authenticate.assert_not_called()
        self.verify.assert_not_called()

    def test_owner_input_cannot_overwrite_a_concurrent_check(self):
        def replace_check(*_):
            first_reply._prepare(self.store, "luna", "de" * 32, fresh=True)
            return self.owner

        self.key_input.side_effect = replace_check
        with self.assertRaises(Error) as failed:
            self.guide("c")
        self.assertEqual(failed.exception.code, "reply_changed")
        self.assertEqual(read_json(self.path)["pending"]["owner"], "de" * 32)
        self.authenticate.assert_not_called()
        self.verify.assert_not_called()

    def test_narrow_terminal_manual_readback_and_decline(self):
        with patch.dict(os.environ, COLUMNS="40"):
            result = self.guide("s", "n", "l", name="\x1b[31mPRIVATE\n")
            self.assertIn(self.doc["identity"], self.out.getvalue())
            self.assertNotIn("PRIVATE", self.out.getvalue())
            self.assertEqual(result["outcome"], "later")
            self.assertEqual(self.view()["diagnostics"]["reply"]["outcome"], "unknown")
            result = self.guide("s", "yes")
        self.authenticate.assert_not_called()
        self.verify.assert_not_called()
        self.assertFalse(result["buzz_response_verified"])
        self.assertIn("Signatures unchecked", first_reply.render(result))
        view = self.view()
        self.assertEqual(view["diagnostics"]["reply"]["outcome"], "operator_confirmed")
        self.assertFalse(view["buzz_response_verified"])
        self.assertNotIn("pending", read_json(self.path))

    def test_signed_result_is_current_only_for_same_active_instance_revision_and_time(self):
        result = self.guide("c", owner=self.owner)
        self.assertTrue(result["buzz_response_verified"])
        self.assertIn("luna answered!", first_reply.render(result))
        self.authenticate.assert_called_once()
        self.assertEqual(self.verify.call_args.args[1]["owner"], self.owner)
        self.assertNotIn("honey-", self.path.read_text())
        self.assertNotIn(self.owner, self.path.read_text())
        self.assertEqual(read_json(self.manifest), self.doc)
        self.assertTrue(self.view()["buzz_response_verified"])
        self.assertEqual(self.view()["diagnostics"]["reply"], {
            "outcome": "signed_reply", "observed_at": self.now, "stale": False})
        for state in ({"InvocationID": "de" * 16}, {"ActiveState": "activating"}, {"MainPID": "0"}):
            with patch.dict(self.state, state):
                self.assertTrue(self.view()["diagnostics"]["reply"]["stale"])
                self.assertFalse(self.view()["buzz_response_verified"])
        with patch("time.time", return_value=self.now + 901):
            self.assertFalse(self.view()["buzz_response_verified"])
        with patch("time.time", return_value=self.now - 5):
            self.assertEqual(self.view()["diagnostics"]["reply"]["outcome"], "unknown")
        for fields in ({"revision": 8}, {"desired": "stopped"}, {"identity": "ff" * 32}):
            write_json(self.manifest, {**self.doc, **fields})
            self.assertFalse(self.view()["buzz_response_verified"])

    def test_inspection_is_read_only_and_bad_evidence_never_blocks_local_status(self):
        self.assertEqual(self.view()["diagnostics"]["reply"]["outcome"], "unknown")
        self.assertFalse(self.path.parent.exists())
        for raw in (b"PRIVATE", b"[" * 2000 + b"]" * 2000, b'{"signed":{},"signed":{}}'):
            atomic(self.path, raw)
            self.assertFalse(self.view()["buzz_response_verified"])
        self.path.unlink()
        self.path.symlink_to(self.manifest)
        self.assertFalse(self.view()["buzz_response_verified"])
        with self.assertRaises(Error):
            self.guide("c")
        self.assertEqual(read_json(self.manifest), self.doc)
        self.assertTrue(self.path.is_symlink())
        self.authenticate.assert_not_called()

    def test_worker_change_while_away_or_during_query_cannot_certify_a_different_worker(self):
        def replace_worker(*_, **__):
            self.state["InvocationID"] = "12" * 16
            return "signed_reply", self.now

        self.verify.side_effect = replace_worker
        with self.assertRaises(Error) as failed:
            self.guide("check")
        self.assertEqual(failed.exception.code, "reply_changed")
        self.assertFalse(self.view()["buzz_response_verified"])
        before = read_json(self.path)["pending"]["code"]
        self.guide("l")
        self.assertNotEqual(read_json(self.path)["pending"]["code"], before)
        original = read_json(self.path)
        with patch("time.time", return_value=self.now + 900):
            self.guide("later")
        self.assertNotEqual(original["pending"]["code"], read_json(self.path)["pending"]["code"])
        self.assertIn("old code expired", self.out.getvalue())

    def test_expiry_while_in_buzz_does_not_prompt_for_sudo(self):
        def late_return(*_):
            with patch("time.time", return_value=self.now + 900):
                first_reply._prepare(self.store, "luna", self.owner)
            return "check"

        with patch.object(terminal, "ask", side_effect=late_return), self.assertRaises(Error) as failed:
            self.guide(owner=self.owner)
        self.assertEqual(failed.exception.code, "reply_changed")
        self.authenticate.assert_not_called()
        self.verify.assert_not_called()

    def test_denied_sudo_offers_readback_in_buzz_without_service_or_network_changes(self):
        self.authenticate.side_effect = Error("account_command_failed", "PRIVATE")
        result = self.guide("c", "s", "yes")
        self.assertEqual(result["outcome"], "operator_confirmed")
        self.assertFalse(self.view()["buzz_response_verified"])
        self.assertIn("No sudo authorization", self.out.getvalue())
        self.assertNotIn("PRIVATE", self.out.getvalue())
        self.verify.assert_not_called()

    def test_no_state_lock_while_waiting_for_buzz_or_input(self):
        def free_lock():
            with (self.store.root / ".lock").open("rb") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def respond(*_, **options):
            free_lock()
            return self.owner if options.get("hidden") else "check"

        def slow_query(*_, **__):
            free_lock()
            return "signed_reply", self.now

        self.authenticate.side_effect = free_lock
        self.verify.side_effect = slow_query
        with patch.object(terminal, "ask", side_effect=respond):
            self.assertTrue(self.guide()["buzz_response_verified"])

    def test_running_but_silent_recovers_without_sending_again(self):
        self.verify.side_effect = [("no_mention", None), ("no_reply", None), ("signed_reply", self.now)]
        result = self.guide("c", "c", "c")
        self.assertTrue(result["buzz_response_verified"])
        self.assertEqual(len({call.args[1]["code"] for call in self.verify.call_args_list}), 1)
        messages = " ".join(self.out.getvalue().split())
        self.assertIn("channel members", messages)
        self.assertIn("without resending", messages)
        self.assertEqual(read_json(self.manifest), self.doc)

    def test_current_failures_have_specific_guidance_and_stale_hints_are_ignored(self):
        self.verify.return_value = "no_reply", None
        for signal, expected in ((f"-|authorization_failed:{self.now}", "buzz-server inference connect luna"),
                                 (f"-|authorization_failed:{self.now - 1}", "without resending"),
                                 (f"disconnected:{self.now}|-", "relay problem"),
                                 (f"-|failed:{self.now}", "buzz-server status luna")):
            with self.subTest(signal=signal):
                self.status.return_value = ("buzz-server:observations-v1|-|" + signal).encode()
                self.guide("c", "l")
                self.assertIn(expected, " ".join(self.out.getvalue().split()))
        self.assertIn("Iron proxy", first_reply._advice(self.manager_auth_error(), {**self.doc, "iron": {}},
                                                       self.now, "no_reply"))
        self.assertIn("sending account", first_reply._advice(self.manager_auth_error(), self.doc, self.now, "no_mention"))
        self.verify.return_value = "unavailable", None
        self.status.return_value = f"buzz-server:observations-v1|-|disconnected:{self.now}|-".encode()
        self.guide("c", "")
        self.assertIn("relay problem", self.out.getvalue())
        self.assertIn("Enter for later", self.out.getvalue())

    def manager_auth_error(self):
        self.status.return_value = f"buzz-server:observations-v1|-|-|authorization_failed:{self.now}".encode()
        return account_lifecycle.Lifecycle(self.store, self.binding)

    def test_new_code_discards_an_ambiguous_thread_and_private_response_text(self):
        self.verify.side_effect = [("ambiguous", None), ("different_reply", None), ("unavailable", None)]
        self.guide("check", "new", "check", "check", "s", "y")
        first, second, third = (call.args[1]["code"] for call in self.verify.call_args_list)
        self.assertNotEqual(first, second)
        self.assertEqual(second, third)
        self.assertIn("duplicates", self.out.getvalue())
        self.assertIn("error notice", self.out.getvalue())
        self.assertEqual(self.view()["diagnostics"]["reply"]["outcome"], "operator_confirmed")

    def test_do_not_start_or_test_stopped_held_pending_or_ambiguous_services(self):
        for fields in ({"desired": "stopped"}, {"desired": "stopped", "hold": "held"},
                       {"sender_policy_pending": True}, {"phase": "deleting"}):
            write_json(self.manifest, {**self.doc, **fields})
            with self.assertRaises(Error):
                self.guide("c")
        write_json(self.manifest, self.doc)
        for state in ({"InvocationID": ""}, {"ActiveState": "failed"}, {"MainPID": "0"}):
            with patch.dict(self.state, state), self.assertRaises(Error):
                self.guide("c")
        self.authenticate.assert_not_called()
        self.verify.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_json_and_pipe_do_not_prompt_or_write_and_have_one_error(self):
        for structured in (True, False):
            argv = ["--state-dir", str(self.store.root), "check", "luna"]
            if structured:
                argv.insert(0, "--json")
            out, err = io.StringIO(), io.StringIO()
            with (contextlib.redirect_stdout(out), contextlib.redirect_stderr(err),
                  patch.object(terminal, "ask", side_effect=AssertionError("no prompt"))):
                self.assertEqual(cli.main(argv), 1)
            self.assertEqual(out.getvalue(), "")
            if structured:
                response = json.loads(err.getvalue())
                self.assertEqual((response["operation"], response["schema_version"], response["ok"]),
                                 ("check", 1, False))
                self.assertEqual(response["error"]["code"], "interactive_required")
        self.assertFalse(self.path.parent.exists())
        self.verify.assert_not_called()

    def test_command_resumes_after_eof_and_reports_signed_evidence_to_automation(self):
        args = ["--state-dir", str(self.store.root)]
        with self.tty():
            self.assertEqual(cli.main([*args, "check", "luna", "--verbose"]), 1)
        self.assertIn("buzz-server check luna", self.err.getvalue())
        code = read_json(self.path)["pending"]["code"]
        self.assertIn(code, self.out.getvalue())
        self.assertIn("UTC", self.out.getvalue())
        self.authenticate.assert_not_called()
        with self.tty("c"):
            self.assertEqual(cli.main([*args, "check", "luna"]), 0)
        self.assertIn(code, self.out.getvalue())
        self.assertIn("luna answered!", self.out.getvalue())
        with self.tty():
            self.assertEqual(cli.main(["--json", *args, "status", "luna"]), 0)
        data = json.loads(self.out.getvalue())["data"]
        self.assertEqual(data["diagnostics"]["reply"]["outcome"], "signed_reply")
        self.assertTrue(data["buzz_response_verified"])
        self.assertNotIn(code, self.out.getvalue())
        self.assertEqual(self.err.getvalue(), "")
        self.authenticate.assert_called_once()
