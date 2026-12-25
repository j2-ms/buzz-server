"""Synthetic account and manager, real target helper, files and loopback endpoint."""
import contextlib
import fcntl
import http.client
from http.server import ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from buzz_server import account_lifecycle, accounts, cli, identity, pi_provider, pi_provider_target as target, terminal
from buzz_server.errors import Error
from buzz_server.storage import Store, atomic, read_json, write_json
from fixture_openai import Model
from test_recovery_data import Account


KEY = "SYNTHETIC-PRIVATE-bearer"
MODEL = "fixture-model"


def dedicated(root):
    account = Account(root, "dedicated")
    account.pi.mkdir(parents=True)
    account.work.mkdir()
    key, public = identity.generate()
    atomic(account.root / "identity.key", key.encode())
    prompt = account.root / "user-prompt.txt"
    atomic(prompt, b"SYNTHETIC-PRIVATE-instructions")
    doc = {"version": 1, "id": "trial", "revision": 1, "desired": "stopped", "identity": public,
           "config": {"owner": "ab" * 32, "profile": {"name": "Fixture", "about": "", "avatar": ""},
                      "relay_url": "wss://relay.example.test", "prompt_file": str(prompt),
                      "provider": {"kind": "pi-managed"}, "harness": {"kind": "pi", "command": "/usr/local/bin/pi-acp"},
                      "sender_policy": {"mode": "allowlist", "allowlist": ["ef" * 32]}}}
    write_json(account.root / "definition.json", doc)
    return account, doc


class Loopback(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="buzz-model-")))
        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Model))
        server.directory = self.root
        atomic(self.root / "provider-token", KEY.encode())
        server.counts = self.counts = {"requests": 0, "unauthorized": 0, "shell_calls": 0}
        self.url = f"http://127.0.0.1:{server.server_port}/v1"
        self.connection = [self.url, MODEL, KEY]
        thread = Thread(target=server.serve_forever, args=(.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 1)
        self.addCleanup(server.shutdown)


class ConnectionTests(Loopback):
    def setUp(self):
        super().setUp()
        self.account, self.doc = dedicated(self.root)
        self.manager = SimpleNamespace(commands=self.account, binding=self.account.binding,
                                       supervisor=Mock(), deployment=Mock())
        self.models = self.account.pi / "models.json"
        self.settings = self.account.pi / "settings.json"

    def request(self, token=None, connection=None):
        return pi_provider.request(self.manager, self.doc, token=token, connection=connection)

    def operator(self):
        self.store = Store(self.root / "operator-dedicated")
        bindings = accounts.Bindings(self.store)
        write_json(bindings.path("trial"), self.account.binding.document())
        self.manifest = {k: v for k, v in self.doc.items() if k != "config"}
        self.manifest.update(phase="ready", harness="pi")
        self.manifest_path = account_lifecycle.manifest_path(bindings, "trial")
        write_json(self.manifest_path, self.manifest)
        self.account.authenticate = Mock()
        self.manager.deployment.record = None
        self.enterContext(patch.object(accounts, "account", return_value=self.account.entry))
        self.enterContext(patch.object(account_lifecycle, "Lifecycle", return_value=self.manager))
        self.enterContext(patch.object(terminal, "interactive", return_value=True))
        self.enterContext(patch("buzz_server.pi.preflight"))

    def test_probe_before_save_retry_and_resume(self):
        state, token = self.request()
        self.assertEqual(state, "empty")
        self.assertEqual(self.counts["requests"], 0)
        self.assertEqual(self.request(token, [self.url, MODEL, "wrong"]), ("access", None))
        self.assertEqual(self.request(token, [self.url, "other-model", KEY]), ("other_model", None))
        self.assertEqual(list(self.account.pi.iterdir()), [])
        result, stamp = self.request(token, self.connection)
        self.assertEqual(result, "answered")
        self.assertRegex(stamp, "^[0-9a-f]{64}$")
        self.assertNotEqual(stamp, token)
        self.assertEqual(read_json(self.models), {"providers": {"buzz-server": {
            "baseUrl": self.url, "api": "openai-completions", "apiKey": KEY, "models": [{"id": MODEL}]}}})
        self.assertEqual(read_json(self.settings), {"defaultProvider": "buzz-server", "defaultModel": MODEL})
        for path in (self.models, self.settings):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(read_json(self.account.root / "definition.json"), self.doc)
        self.assertEqual((self.account.root / "user-prompt.txt").read_bytes(), b"SYNTHETIC-PRIVATE-instructions")
        self.assertEqual(self.request(), ("saved", stamp))
        with patch.object(self.account, "target", wraps=self.account.target) as send:
            self.assertEqual(self.request(stamp), ("answered", stamp))
            self.assertNotIn(KEY, repr(send.call_args))
        self.assertEqual(self.request(stamp, [self.url, MODEL, "bad"]), ("access", None))
        self.assertEqual(self.request(), ("saved", stamp))
        # A new private file must invalidate the saved proof, even if both
        # the previous and current selections would count as 'saved'.
        write_json(self.settings, {**read_json(self.settings), "retry": {"enabled": False}})
        self.assertNotEqual(self.request()[1], stamp)
        with self.assertRaises(Error) as failure:
            self.request(stamp)
        self.assertEqual(failure.exception.code, "provider_changed")
        self.assertEqual(self.counts, {"requests": 5, "unauthorized": 2, "shell_calls": 0})

    def test_interrupted_selection_keeps_the_tested_key_private_and_reusable(self):
        _, token = self.request()
        original = os.open

        def lose_settings(name, *args, **kwargs):
            if str(name).startswith(".connection-") and self.models.exists():
                raise OSError("SYNTHETIC-PRIVATE")
            return original(name, *args, **kwargs)

        with patch.object(os, "open", side_effect=lose_settings), self.assertRaises(Error) as failure:
            self.request(token, self.connection)
        self.assertEqual(failure.exception.code, "provider_state")
        self.assertNotIn("SYNTHETIC-PRIVATE", str(failure.exception))
        self.assertTrue(self.models.is_file())
        self.assertFalse(self.settings.exists())
        state, token = self.request()
        self.assertEqual(state, "unfinished")
        result, stamp = self.request(token)
        self.assertEqual(result, "answered")
        self.assertNotEqual(stamp, token)
        self.assertEqual(self.request(), ("saved", stamp))
        self.assertEqual(self.counts["requests"], 2)

    def test_private_edit_during_publication_is_preserved(self):
        _, token = self.request()
        original = os.open
        other = {"providers": {"custom": target.provider(self.url, MODEL, "another-key")}}

        def concurrent_edit(name, *args, **kwargs):
            if str(name).startswith(".connection-"):
                write_json(self.models, other)
            return original(name, *args, **kwargs)

        with patch.object(os, "open", side_effect=concurrent_edit), self.assertRaises(Error) as failure:
            self.request(token, self.connection)
        self.assertEqual(failure.exception.code, "provider_changed")
        self.assertEqual(read_json(self.models), other)
        self.assertEqual(list(self.account.pi.iterdir()), [self.models])
        self.assertEqual(self.counts["requests"], 1)

    def test_preexisting_simple_custom_endpoint_preserves_unrelated_settings(self):
        write_json(self.models, {"providers": {"fixture": target.provider(self.url, MODEL, "old")}})
        settings = {"defaultProvider": "fixture", "defaultModel": MODEL, "retry": {"enabled": False}}
        write_json(self.settings, settings)
        state, token = self.request()
        self.assertEqual(state, "saved")
        self.assertEqual(self.request(token), ("access", None))
        result, stamp = self.request(token, self.connection)
        self.assertEqual(result, "answered")
        self.assertNotEqual(stamp, token)
        self.assertEqual(self.request(), ("saved", stamp))
        self.assertEqual(read_json(self.models)["providers"]["fixture"]["apiKey"], KEY)
        self.assertEqual(read_json(self.settings), settings)

    def test_retry_different_model_reuses_key_only_for_same_endpoint(self):
        self.operator()
        answers = [self.url, "alias", KEY, "oops", "yes", MODEL, "y"]
        with (patch.object(terminal, "ask", side_effect=answers) as questions,
              contextlib.redirect_stdout(io.StringIO()) as output,
              contextlib.redirect_stderr(io.StringIO())):
            report = pi_provider.connect(self.store, "trial", verbose=True)
        self.assertTrue(report["provider_answered"] and report["configuration_saved"])
        self.assertFalse(report["buzz_response_verified"])
        self.assertEqual(sum(q.kwargs.get("hidden", False) for q in questions.call_args_list), 1)
        self.assertIn("dated model ID", " ".join(output.getvalue().split()))
        self.assertIn("Type y to test", output.getvalue())
        self.assertIn("/chat/completions", output.getvalue())
        self.assertFalse(any(value in output.getvalue() for value in self.connection))
        self.assertEqual(read_json(self.settings)["defaultModel"], MODEL)
        self.assertEqual(self.counts["requests"], 2)
        with patch.object(terminal, "ask", side_effect=["", self.url, MODEL, "new-key"]) as questions:
            self.assertEqual(pi_provider.choices(self.url, key=KEY), [self.url, MODEL, "new-key"])
            self.assertTrue(questions.call_args.kwargs["hidden"])

    def test_competing_or_executable_settings_are_left_alone(self):
        valid = target.provider(*self.connection)
        for path, value in (
            (self.settings, {"defaultProvider": "other"}),
            (self.settings, {"enabledModels": ["*"]}),
            (self.models, {"providers": {"first": valid, "second": valid}}),
            (self.models, {"providers": {"fixture": {**valid, "apiKey": "!command"}}}),
            (self.models, {"providers": {"fixture": {**valid, "apiKey": "$ENV"}}}),
            (self.account.pi / "auth.json", {"fixture": {"type": "api_key", "key": KEY}}),
            (self.account.pi / "extensions/setup.js", {}),
            (self.account.work / ".pi/extensions/setup.js", {}),
            (self.account.work / ".pi/settings.json", {"defaultModel": "other"}),
        ):
            with self.subTest(path=path.name):
                write_json(path, value)
                before = path.read_bytes()
                with self.assertRaises(Error) as failure:
                    self.request()
                self.assertEqual(failure.exception.code, "provider_custom")
                self.assertEqual(path.read_bytes(), before)
                path.unlink()
        self.assertEqual(self.counts["requests"], 0)

    def test_private_file_and_change_guards_before_network(self):
        _, token = self.request()
        for kind in ("symlink", "hardlink", "fifo", "readable", "duplicate", "large", "changed"):
            with self.subTest(kind=kind):
                if kind == "symlink":
                    self.settings.symlink_to(self.root / "provider-token")
                elif kind == "hardlink":
                    self.settings.hardlink_to(self.account.root / "identity.key")
                elif kind == "fifo":
                    os.mkfifo(self.settings)
                elif kind == "duplicate":
                    atomic(self.settings, b'{"x":1,"x":2}')
                elif kind == "large":
                    atomic(self.settings, b" " * 65536 + b"{}")
                else:
                    write_json(self.settings, {})
                    if kind == "readable":
                        self.settings.chmod(0o644)
                with self.assertRaises(Error):
                    self.request(token, self.connection)
                self.settings.unlink()
        for fields in ({"desired": "running"}, {"identity": "ca" * 32}, {"revision": 2},
                       {"hold": "held"}, {"config": {"provider": {"kind": "goose-managed"}}}):
            write_json(self.account.root / "definition.json", {**self.doc, **fields})
            with self.assertRaises(Error):
                self.request(token, self.connection)
        self.assertEqual(self.counts["requests"], 0)
        self.assertFalse(self.models.exists())

    def test_untrusted_target_must_confirm_the_exact_operation(self):
        stamp = b"ab" * 32
        for raw in (b"SYNTHETIC-PRIVATE", b"answered\n", b"empty ab\n", b"success\n", None,
                    b"answered " + stamp.upper() + b"\n", b"answered " + stamp + b"\n\n",
                    b"answered " + stamp, b"answered " + stamp[:-1] + b"\n",
                    b"answered " + stamp + b"f\n", b"answered " + stamp + b"\nSYNTHETIC-PRIVATE"):
            with patch.object(self.account, "target", return_value=raw):
                for token in (None, "ef" * 32):
                    with self.assertRaises(Error) as failure:
                        self.request(token)
                    self.assertEqual(failure.exception.code, "target_report")
                    self.assertNotIn("SYNTHETIC-PRIVATE", str(failure.exception))
        for token, response in ((None, b"answered "), ("ef" * 32, b"saved ")):
            with (patch.object(self.account, "target", return_value=response + stamp + b"\n"),
                  self.assertRaises(Error) as failure):
                self.request(token)
            self.assertEqual(failure.exception.code, "target_report")

    def test_back_and_cancel_preserve_everything(self):
        self.operator()
        answers = [self.url, MODEL, KEY, "back", self.url, MODEL, KEY, ""]
        with (patch.object(terminal, "ask", side_effect=answers) as questions,
              contextlib.redirect_stdout(io.StringIO()) as output,
              self.assertRaises(Error) as failure):
            pi_provider.connect(self.store, "trial")
        self.assertEqual(failure.exception.code, "inference_cancelled")
        self.assertIn("buzz-server inference connect trial", str(failure.exception))
        self.assertEqual(sum(q.kwargs.get("hidden", False) for q in questions.call_args_list), 2)
        self.assertFalse(any(value in output.getvalue() for value in self.connection))
        with (patch.object(terminal, "ask", side_effect=KeyboardInterrupt),
              contextlib.redirect_stdout(io.StringIO()), self.assertRaises(Error) as failure):
            pi_provider.connect(self.store, "trial", expected=(self.account.binding, self.manifest, None))
        self.assertIn("buzz-server setup trial", str(failure.exception))
        self.assertEqual(self.counts["requests"], 0)
        self.assertEqual(list(self.account.pi.iterdir()), [])

    def test_non_pi_and_protected_routes_never_ask_or_probe(self):
        self.operator()
        iron = {"proxy": "http://127.0.0.1:8080", "destination": "api.example.test",
                "ca": "/etc/fixture.crt", "sha256": "ab" * 32}
        with patch.object(terminal, "ask") as ask, patch.object(self.account, "target") as send:
            for fields, code in (({"harness": "goose"}, "pi_required"), ({"iron": iron}, "iron_required"),
                                 ({"iron_pending": iron}, "iron_incomplete"), ({"desired": "running"}, "stop_required"),
                                 ({"hold": "held"}, "agent_held"), ({"owner_change_pending": True}, "enrollment_incomplete"),
                                 ({"sender_policy_pending": True}, "configuration_incomplete")):
                write_json(self.manifest_path, {**self.manifest, **fields})
                with self.subTest(fields=fields), self.assertRaises(Error) as failure:
                    pi_provider.connect(self.store, "trial")
                self.assertEqual(failure.exception.code, code)
            self.account.authenticate.assert_not_called()
            ask.assert_not_called()
            send.assert_not_called()

    def test_prompts_leave_lock_free_and_only_success_marks_admission_ready(self):
        self.operator()
        answers = iter([self.url, MODEL, "wrong", "yes", KEY, "yes"])
        notes = []

        def check_lock(held):
            with (self.store.root / ".lock").open("rb") as lock:
                with self.assertRaises(BlockingIOError) if held else contextlib.nullcontext():
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def ask(*args, **kwargs):
            check_lock(False)
            return next(answers)

        def note(store, doc, phase, *, token=None):
            check_lock(True)
            notes.append((phase, token))

        send = self.account.target

        def target(*args, **kwargs):
            check_lock(True)
            return send(*args, **kwargs)

        self.account.authenticate.side_effect = lambda: check_lock(False)
        with (patch.object(terminal, "ask", side_effect=ask), patch.object(accounts, "note_setup", note),
              patch.object(self.account, "target", target),
              contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err):
            result = pi_provider.connect(self.store, "trial", expected=(self.account.binding, self.manifest, None))
        self.assertTrue(result["provider_answered"])
        state, stamp = self.request()
        self.assertEqual(state, "saved")
        self.assertEqual(notes, [("connect", None), ("connect", None), ("admit", stamp)])
        self.assertFalse(any(value in out.getvalue() + err.getvalue() + repr(result) for value in (*self.connection, stamp)))
        self.assertEqual(self.counts["requests"], 2)
        self.assertEqual(self.account.authenticate.call_count, 3)
        check_lock(False)

    def test_expired_authorization_is_refreshed_after_consent_before_any_model_request(self):
        self.operator()
        self.account.authenticate.side_effect = [None, Error("account_command_failed", "Sudo validation failed.")]
        with (patch.object(terminal, "ask", side_effect=[*self.connection, "yes"]),
              contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()),
              patch.object(self.account, "target", wraps=self.account.target) as send, self.assertRaises(Error) as failure):
            pi_provider.connect(self.store, "trial")
        self.assertEqual(failure.exception.code, "account_command_failed")
        self.assertEqual(send.call_count, 1)
        self.assertNotIn(KEY, repr(send.call_args))
        self.assertEqual(self.counts["requests"], 0)
        self.assertFalse(self.models.exists())

    def test_admission_proof_matches_the_saved_files_and_is_cleared_by_a_failed_retest(self):
        self.operator()
        with (patch.object(terminal, "ask", side_effect=[*self.connection, "yes", "yes", ""]),
              contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO())):
            pi_provider.connect(self.store, "trial")
            receipt = accounts.setup_record(self.store, "trial")
            self.assertEqual(receipt["phase"], "admit")
            self.assertEqual(self.request(), ("saved", receipt["stamp"]))
            self.assertFalse(any(value in repr(receipt) for value in self.connection))
            atomic(self.root / "provider-token", b"rotated")
            with self.assertRaises(Error) as failure:
                pi_provider.connect(self.store, "trial")
        self.assertEqual(failure.exception.code, "inference_cancelled")
        cleared = accounts.setup_record(self.store, "trial")
        self.assertEqual((cleared["phase"], cleared["tested"]), ("connect", 0))
        self.assertNotIn("stamp", cleared)
        self.assertEqual(self.request(), ("saved", receipt["stamp"]))
        self.assertEqual(self.counts["requests"], 2)

    def test_setup_snapshot_and_consent_are_bound_to_unchanged_agent(self):
        self.operator()
        with self.assertRaises(Error) as failure:
            pi_provider.connect(self.store, "trial", expected=(self.account.binding, self.manifest, {"old": True}))
        self.assertEqual(failure.exception.code, "provider_changed")
        self.account.authenticate.assert_not_called()

        def change_before_approval(*args, **kwargs):
            if "[y/N/back]" in args[0]:
                write_json(self.manifest_path, {**self.manifest, "revision": 2})
            return next(answers)

        answers = iter([self.url, MODEL, KEY, "yes"])
        with (patch.object(terminal, "ask", side_effect=change_before_approval),
              contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()),
              patch.object(self.account, "target", wraps=self.account.target) as send, self.assertRaises(Error) as failure):
            pi_provider.connect(self.store, "trial")
        self.assertEqual(failure.exception.code, "provider_changed")
        self.assertEqual(send.call_count, 1)
        self.assertNotIn(KEY, repr(send.call_args))
        self.assertEqual(self.counts["requests"], 0)
        self.assertFalse(self.models.exists())


class ProtocolTests(unittest.TestCase):
    def response(self, body, headers=None):
        """Use the real HTTP parser without a live provider or network."""
        if headers is None:
            headers = f"Content-Length: {len(body)}"
        packet = f"HTTP/1.1 200 OK\r\n{headers}\r\n\r\n".encode() + body
        socket = SimpleNamespace(makefile=lambda *args: io.BytesIO(packet))
        response = self.enterContext(http.client.HTTPResponse(socket))
        response.begin()
        return response

    def test_base_address_and_literal_tokens(self):
        self.assertEqual(target.base_url("https://api.example.test:443/api/v1/chat/completions/"),
                         "https://api.example.test:443/api/v1")
        self.assertEqual(target.base_url("http://[::1]:8877/v1"), "http://[::1]:8877/v1")
        for address in ("http://example.test", "http://localhost", "http://127.1/v1", "https://0x7f000001",
                        "https://host:0", "https://host:70000", "https://key@host", "https://host?q",
                        "https://host#f", "https://host%2f", "https://host/../api", "https://host//api",
                        "https://host/path\n", "https://host\\escape", "https://[::1]host", "https:///"):
            self.assertIsNone(target.base_url(address), address)
        for token in ("", "!command", "$HOME", "a$b", "token\n", "nsec1example", "Bearer value", "x" * 2049):
            self.assertFalse(target.valid_key(token))
        self.assertTrue(target.valid_model("org/custom-model:latest"))
        self.assertFalse(target.valid_model("invalid model"))

    def test_ipv6_always_uses_an_explicit_port_for_the_http_client(self):
        answer = target.encode({"model": MODEL, "choices": [{"message": {"role": "assistant", "content": "OK"}}]})
        for kind, url, port in (("HTTPConnection", "http://[::1]/v1", 80),
                                ("HTTPSConnection", "https://[::1]/v1", 443),
                                ("HTTPConnection", "http://[::1]:8877/v1", 8877)):
            with self.subTest(url=url), patch.object(http.client, kind) as constructor:
                constructor.return_value.getresponse.return_value = self.response(answer)
                self.assertEqual(target.probe(url, MODEL, KEY), "answered")
                constructor.assert_called_once_with("::1", port, timeout=12)

    def test_complete_unambiguous_http_framing_is_required_even_for_valid_json(self):
        body = target.encode({"model": MODEL, "choices": [{"message": {"role": "assistant", "content": "OK"}}]})
        chunk = f"{len(body):x}\r\n".encode() + body + b"\r\n"
        chunked = "Transfer-Encoding: chunked"
        length = f"Content-Length: {len(body)}"
        self.assertEqual(target.answer(self.response(body), MODEL), "answered")
        self.assertEqual(target.answer(self.response(chunk + b"0\r\n\r\n", chunked), MODEL), "answered")
        for headers, raw in (("Connection: close", body),
                             (f"Content-Length: {len(body) + 1}", body),
                             (f"Content-Length: +{len(body)}", body),
                             (f"{length}\r\n{length}", body),
                             (f"{length}\r\nContent-Range: bytes 0-20/*", body),
                             (f"{length}\r\nmalformed", body),
                             (f"{length}\r\n{chunked}", chunk + b"0\r\n\r\n"),
                             (f"{chunked}\r\n{chunked}", chunk + b"0\r\n\r\n"),
                             ("Transfer-Encoding: gzip, chunked", chunk + b"0\r\n\r\n"),
                             (chunked, chunk),
                             (chunked, b"10001\r\n" + body.ljust(65537) + b"\r\n0\r\n\r\n")):
            with self.subTest(headers=headers):
                self.assertEqual(target.answer(self.response(raw, headers), MODEL), "invalid")

    def test_untrusted_model_output_and_error_classification(self):
        response = self.response(b'{"model":"alias-2026-11-05","choices":[{"message":{"role":"assistant","content":"OK"}}]}')
        self.assertEqual(target.answer(response, "alias"), "other_model")
        message = {"role": "assistant", "content": "OK"}
        for changes in ({"role": "user"}, {"content": ""}, {"tool_calls": [1]}, {"function_call": {"name": "x"}},
                        {"refusal": "SYNTHETIC-PRIVATE"}):
            raw = target.encode({"model": MODEL, "choices": [{"message": {**message, **changes}}]})
            self.assertEqual(target.answer(self.response(raw), MODEL), "invalid")
        for raw in (b"{}", b"[]" + b" " * 65536, b'{"error":"SYNTHETIC-PRIVATE"}',
                    target.encode({"model": MODEL, "choices": [{"message": message, "finish_reason": "length"}]}),
                    b'{"model":"fixture-model","choices":[{"message":{"role":"assistant","content":"x","content":"y"}}]}'):
            self.assertEqual(target.answer(self.response(raw), MODEL), "invalid")
        response = Mock()
        for status, reason in ((302, "redirect"), (401, "access"), (403, "access"),
                               (404, "model"), (429, "limit"), (500, "unavailable")):
            response.status = status
            self.assertEqual(target.answer(response, MODEL), reason)
        response.read.assert_not_called()

    def test_json_and_redirection_return_before_state_or_sudo(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())) / "absent"
        for structured in (True, False):
            args = ["--json"] if structured else []
            with (contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err,
                  patch.object(sys, "stdin", io.StringIO()), patch("buzz_server.account_commands.run") as run,
                  patch.object(cli, "Store") as store, patch.object(terminal, "ask") as ask):
                self.assertEqual(cli.main([*args, "--state-dir", str(base), "inference", "connect", "trial"]), 1)
            self.assertEqual(out.getvalue(), "")
            self.assertFalse(base.exists())
            store.assert_not_called()
            ask.assert_not_called()
            run.assert_not_called()
            if structured:
                data = json.loads(err.getvalue())
                self.assertEqual((data["schema_version"], data["operation"], data["ok"], data["error"]["code"]),
                                 (1, "inference", False, "interactive_required"))
                self.assertIn("buzz-server inference connect trial", data["error"]["message"])
                self.assertIn("without --json", data["error"]["message"])
            else:
                self.assertIn("terminal", err.getvalue().lower())
