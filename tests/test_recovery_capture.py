"""Private review exports with a disposable account and a simulated sudo boundary."""
import base64
import contextlib
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import pwd
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from buzz_server import config, recovery_capture
from buzz_server.errors import Error
from buzz_server.storage import atomic, write_json
from test_recovery_data import Account


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = Account(self.temp, "source")
        self.output = self.temp / "review"
        self.source.root.mkdir(parents=True)
        self.prompt = self.source.root / "user-prompt.txt"
        self.path = self.source.root / "definition.json"
        self.policy = {"mode": "allowlist", "allowlist": ["23" * 32]}
        self.doc = {"id": "trial", "phase": "ready", "harness": "pi", "desired": "running",
                    "revision": 7, "identity": "ab" * 32, "sender_policy": self.policy}
        self.candidate = {"owner": "12" * 32, "sender_policy": self.policy,
                          "profile": {"name": "SYNTHETIC-PRIVATE", "about": "hello\nworld", "avatar": ""},
                          "relay_url": "wss://relay.example.test", "prompt_file": str(self.prompt),
                          "provider": {"kind": "pi-managed"}, "harness": {"kind": "pi", "command": "/usr/local/bin/pi-acp"}}
        self.definition = {"id": "trial", "version": 1, "desired": "running", "identity": self.doc["identity"],
                           "revision": 7, "config": self.candidate}
        write_json(self.path, self.definition)
        atomic(self.prompt, b"SYNTHETIC-PRIVATE\n")
        self.pages = []
        self.lifecycle = SimpleNamespace(commands=SimpleNamespace(binding=self.source.binding, target=self.target))

    def target(self, program, *, input):
        out = io.StringIO()
        self.assertNotIn(str(self.source.home), program)
        self.assertNotIn("SYNTHETIC-PRIVATE", program)
        self.assertNotIn(b"SYNTHETIC-PRIVATE", input)
        with (patch.object(pwd, "getpwnam", return_value=self.source.entry),
              patch.object(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(input))),
              contextlib.redirect_stdout(out)):
            exec(program, {"__name__": "__main__"})
        page = out.getvalue().encode()
        self.assertLessEqual(len(page), 65536)
        self.pages.append(page)
        return page

    def capture(self, destination=None):
        return recovery_capture.capture(self.lifecycle, self.doc, destination or self.output)

    def test_exact_private_review_projection_and_large_multibyte_prompt(self):
        prompt = ("🔎" * 16383 + "abc\n").encode()
        atomic(self.prompt, prompt)
        atomic(self.source.root / "identity.key", b"PRIVATE-KEY")
        atomic(self.source.pi / "auth.json", b"PRIVATE-AUTH")
        self.assertIsNone(self.capture())
        self.assertEqual(len(self.pages), 3)
        self.assertEqual(sorted(p.name for p in self.output.iterdir()), ["config.json", "prompt.txt"])
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o700)
        for file in self.output.iterdir():
            self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
            self.assertEqual(file.stat().st_nlink, 1)
        self.assertEqual((self.output / "prompt.txt").read_bytes(), prompt)
        self.assertEqual(config.load(self.output / "config.json"),
                         {**self.candidate, "prompt_file": str(self.output / "prompt.txt")})
        self.assertEqual(json.loads(self.path.read_bytes()), self.definition)
        with self.assertRaises(Error):
            self.capture()
        self.assertEqual(len(self.pages), 3)

    def test_unexpected_data_and_invalid_definition_are_never_exported(self):
        for change in ({"revision": 8}, {"identity": "99" * 32}, {"owner_auth": {"tag": "private"}},
                       {"config": {**self.candidate, "token": "private"}},
                       {"config": {**self.candidate, "relay_url": "wss://name:key@example.test"}},
                       {"config": {**self.candidate, "prompt_file": str(self.source.root / "identity.key")}}):
            write_json(self.path, {**self.definition, **change})
            with self.subTest(fields=list(change)), self.assertRaises(Error) as err:
                self.capture()
            self.assertNotIn("SYNTHETIC-PRIVATE", str(err.exception))
            self.assertEqual(self.pages[-1], b"unavailable\n")
            self.assertFalse(self.output.exists())

    def test_capture_requires_matching_session_and_memory_settings(self):
        for change in ({"session_policy": "thread"}, {"memory_enabled": False}):
            with self.subTest(change=change), patch.dict(self.doc, change), self.assertRaises(Error):
                self.capture()
            self.assertFalse(self.output.exists())
        self.candidate.update(session_policy="thread", memory_enabled=False)
        write_json(self.path, self.definition)
        self.doc.update(session_policy="thread", memory_enabled=False)
        self.capture()
        exported = config.load(self.output / "config.json")
        self.assertEqual(exported["session_policy"], "thread")
        self.assertIs(exported["memory_enabled"], False)

    def test_wrong_policy_or_malformed_prompt_prevents_publication(self):
        with patch.dict(self.doc, sender_policy={"mode": "anyone", "allowlist": []}), self.assertRaises(Error):
            self.capture()
        for invalid in (b"x" * 65537, b"\x00", b"\xff"):
            atomic(self.prompt, invalid)
            with self.assertRaises(Error):
                self.capture()
        self.assertFalse(self.output.exists())

    def test_selected_senders_bind_owner_during_capture(self):
        self.policy["mode"] = "selected"
        write_json(self.path, self.definition)
        self.doc["selected_owner"] = "de" * 32
        with self.assertRaises(Error):
            self.capture()
        self.assertFalse(self.output.exists())
        self.doc["selected_owner"] = self.candidate["owner"]
        self.capture()
        self.assertEqual(config.load(self.output / "config.json")["sender_policy"], self.policy)

    def test_refuses_linked_or_nonprivate_files_and_linked_ancestor(self):
        alias = self.source.home / "alias"
        os.link(self.prompt, alias)
        with self.assertRaises(Error):
            self.capture()
        self.prompt.unlink()
        self.prompt.symlink_to(alias)
        with self.assertRaises(Error):
            self.capture()
        self.prompt.unlink()
        alias.rename(self.prompt)
        self.path.chmod(0o644)
        with self.assertRaises(Error):
            self.capture()
        self.path.chmod(0o600)
        real = self.source.home / "renamed"
        self.source.data.rename(real)
        self.source.data.symlink_to(real)
        with self.assertRaises(Error):
            self.capture()
        self.assertFalse(self.output.exists())

    def test_refuses_unsafe_or_occupied_output_before_reading(self):
        folder = self.temp / "occupied"
        folder.mkdir()
        os.link(self.prompt, folder / "prompt.txt")
        link = self.temp / "link"
        link.symlink_to(folder)
        unsafe = self.temp / "writable"
        unsafe.mkdir()
        unsafe.chmod(0o777)
        for output in (folder, link, link / "child", folder / ".." / "new", unsafe / "new"):
            with self.assertRaises(Error):
                self.capture(output)
        self.assertFalse(self.pages)
        self.assertFalse((folder / "child").exists())
        self.assertEqual(self.prompt.read_bytes(), b"SYNTHETIC-PRIVATE\n")

    def test_concurrent_change_and_hostile_target_response(self):
        def change_after_page(program, *, input):
            page = self.target(program, input=input)
            atomic(self.prompt, b"short")
            return page

        atomic(self.prompt, b"x" * 65536)
        self.lifecycle.commands.target = change_after_page
        with self.assertRaises(Error):
            self.capture()
        self.assertEqual(len(self.pages), 2)
        forged = {**self.candidate, "prompt_file": "/user-prompt.txt", "secret": "SYNTHETIC-PRIVATE"}
        data = json.dumps(forged).encode() + b"\nx"
        for raw in (b"x" * 65537, b"", b"!!", base64.b64encode(sha256(data).digest() + data)):
            self.lifecycle.commands.target = lambda *args, **kw: raw
            with self.assertRaises(Error) as err:
                self.capture()
            self.assertNotIn("SYNTHETIC-PRIVATE", str(err.exception))
        self.assertFalse(self.output.exists())
