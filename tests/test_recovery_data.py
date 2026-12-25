"""Two disposable private account homes. Only NSS and the sudo transport are simulated."""
import contextlib
import io
import json
import os
from pathlib import Path
import pwd
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from buzz_server import identity, recovery_data, recovery_target
from buzz_server.accounts import binding_for
from buzz_server.errors import Error
from buzz_server.storage import atomic, write_json


ATTEMPT = "a0" * 16
PROMPT = "SYNTHETIC-PRIVATE\nTwo lines."
STAMP = "2026-11-03T14:00:00.000Z"
SESSION = "019ab824-1234-7000-a123-123456789012"
NAME = "2026-11-03T14-00-00-000Z_" + SESSION + ".jsonl"
MESSAGE = b'{"type":"message","id":"12345678","parentId":null,"message":{"content":"SYNTHETIC-PRIVATE"}}\n'


class Account:
    def __init__(self, root, name, *, resume=False):
        self.home = root / name
        self.home.mkdir(mode=0o700, exist_ok=resume)
        self.entry = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid(), pw_name=name, pw_dir=str(self.home))
        self.binding = binding_for(root / ("operator-" + name), "trial", self.entry)
        self.data = Path(self.binding.data)
        self.root = self.data / "state/agents/trial"
        self.work = self.root / "work"
        self.pi = self.root / "home/.pi/agent"
        self.sessions = self.pi / "sessions" / ("--" + str(self.work)[1:].replace("/", "-") + "--")
        self.backup = self.home / ".buzz-server-recovery" / ATTEMPT

    def target(self, program, *, input):
        # Exercise the exact standalone program sent to python -I -c.
        out = io.StringIO()
        if "SYNTHETIC-PRIVATE" in program or str(self.home) in program:
            raise AssertionError("private recovery input in command")
        with (patch.object(pwd, "getpwnam", return_value=self.entry),
              patch.object(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(input))),
              contextlib.redirect_stdout(out)):
            exec(program, {"__name__": "__main__"})
        if "SYNTHETIC-PRIVATE" in out.getvalue() or str(self.home) in out.getvalue():
            raise AssertionError("private recovery input in output")
        return out.getvalue().encode()


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.source = Account(Path(temp), "source")
        self.dest = Account(Path(temp), "destination")
        self.key, self.identity = identity.generate()
        self.source.work.mkdir(parents=True)
        atomic(self.source.root / "identity.key", self.key.encode())
        self.config = {"owner": "cd" * 32, "profile": {"name": "SYNTHETIC-PRIVATE", "about": "", "avatar": ""},
                       "relay_url": "wss://relay.example.test", "prompt_file": "/operator/SYNTHETIC-PRIVATE",
                       "provider": {"kind": "pi-managed"}, "harness": {"kind": "pi", "command": "/usr/local/bin/pi-acp"}}
        self.definition(self.source)

    def definition(self, account, **changes):
        path = account.root / "user-prompt.txt"
        atomic(path, PROMPT.encode())
        write_json(account.root / "definition.json",
                   {"id": "trial", "version": 1, "revision": 1, "desired": "stopped", "identity": self.identity,
                    "config": {**self.config, "prompt_file": str(path)}, **changes})

    def session(self, **changes):
        path = self.source.sessions / NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        header = {"type": "session", "version": 3, "timestamp": STAMP, "id": SESSION,
                  "cwd": str(self.source.work), **changes}
        atomic(path, json.dumps(header).encode() + b"\n" + MESSAGE)
        return path

    def inspect(self, account, operation, **kw):
        settings = {"config": self.config, "revision": 1, "prompt": PROMPT,
                    "identity": self.identity, "attempt": ATTEMPT}
        return recovery_data.inspect(account, operation, **{**settings, **kw})

    def transfer(self):
        report = self.inspect(self.source, "backup")
        shutil.copytree(self.source.backup, self.dest.backup)
        return report

    def test_reconcile_requires_exact_stopped_configuration_or_no_definition(self):
        self.assertTrue(self.inspect(self.source, "reconcile"))
        with self.assertRaises(Error):
            self.inspect(self.source, "reconcile", prompt="changed")
        self.definition(self.source, desired="running")
        with self.assertRaises(Error):
            self.inspect(self.source, "reconcile")
        (self.source.root / "definition.json").unlink()
        self.assertFalse(self.inspect(self.source, "reconcile"))

    def test_preview_transfer_rehearse_restore_and_recheck_after_login(self):
        source, dest = self.source, self.dest
        self.session()
        atomic(source.work / "AGENTS.md", b"workspace memory")
        atomic(source.work / "notes/run", b"synthetic")
        (source.work / "notes/run").chmod(0o700)
        (source.work / "empty").mkdir()
        for path in ("auth.json", "settings.json", "models.json", "pi-acp/session-map.json"):
            atomic(source.pi / path, b"SYNTHETIC-PRIVATE")
        for path in (".env", "auth.json", "notes/.git/config", ".pi/settings.json"):
            atomic(source.work / path, b"SYNTHETIC-PRIVATE")
        self.definition(source, desired="running")
        preview = self.inspect(source, "preview")
        self.assertEqual((preview["files"], preview["sessions"]), (4, 1))
        self.assertFalse(source.backup.parent.exists())
        with self.assertRaises(Error):
            self.inspect(source, "backup")
        self.assertFalse(source.backup.parent.exists())
        self.definition(source)
        report = self.transfer()
        self.assertEqual(report, preview)
        self.assertEqual(self.inspect(source, "backup"), report)
        self.assertEqual(set(p.name for p in source.backup.iterdir()), {"work", "identity.key", "manifest.json", "sessions"})
        self.assertEqual(set(p.name for p in (source.backup / "work").iterdir()), {"AGENTS.md", "notes", "empty"})
        self.assertEqual(set(p.name for p in (source.backup / "work/notes").iterdir()), {"run"})
        for file in source.backup.rglob("*"):
            self.assertIn(file.stat().st_mode & 0o777, (0o600, 0o700))
        digest = report["digest"]
        self.assertEqual(self.inspect(dest, "rehearse", expected=digest), report)
        self.assertFalse((dest.home / ".local").exists())
        self.assertEqual(self.inspect(dest, "restore", expected=digest), report)
        self.assertEqual(self.inspect(dest, "restore", expected=digest), report)
        self.assertFalse((dest.root / "definition.json").exists())
        self.assertEqual((dest.root / "identity.key").read_bytes(), self.key.encode())
        self.assertEqual((dest.work / "AGENTS.md").read_bytes(), b"workspace memory")
        self.assertEqual((dest.work / "notes/run").stat().st_mode & 0o777, 0o700)
        self.assertTrue((dest.work / "empty").is_dir())
        self.assertEqual([p.name for p in dest.pi.iterdir()], ["sessions"])
        header, body = (dest.sessions / NAME).read_bytes().split(b"\n", 1)
        self.assertEqual(json.loads(header)["cwd"], str(dest.work))
        self.assertEqual(body, MESSAGE)
        self.definition(dest)
        self.assertEqual(self.inspect(dest, "verify", expected=digest), report)
        atomic(dest.pi / "auth.json", b"SYNTHETIC-PRIVATE")
        atomic(dest.work / "extra", b"new activity")
        with self.assertRaises(Error):
            self.inspect(dest, "verify", expected=digest)
        self.assertEqual(self.inspect(dest, "configuration")["files"], 1)
        with self.assertRaises(Error):
            self.inspect(dest, "restore", expected=digest)
        self.assertTrue((dest.work / "extra").is_file())

    def test_empty_workspace_still_carries_identity(self):
        report = self.transfer()
        self.assertEqual((report["files"], report["bytes"], report["sessions"]), (1, 64, 0))
        self.assertEqual(self.inspect(self.dest, "restore", expected=report["digest"]), report)
        self.assertEqual(list(self.dest.work.iterdir()), [])

    def test_wrong_approval_or_identity_and_unsupported_owner_fail_before_writing(self):
        for fields in ({"identity": "cc" * 32}, {"revision": 2}, {"prompt": PROMPT + " "},
                       {"config": {**self.config, "owner": "ef" * 32}}, {"attempt": "../elsewhere"}):
            with self.assertRaises(Error):
                self.inspect(self.source, "backup", **fields)
        self.assertEqual(self.inspect(self.source, "preview", approved=True, prompt="approved")["files"], 1)
        self.definition(self.source, owner_auth=["unsupported"])
        with self.assertRaises(Error):
            self.inspect(self.source, "backup")
        self.definition(self.source)
        atomic(self.source.root / "identity.key", identity.generate()[0].encode())
        with self.assertRaises(Error):
            self.inspect(self.source, "backup")
        self.assertFalse(self.source.backup.parent.exists())

    def test_corruption_unknown_entries_and_wrong_expectation_refuse_before_staging(self):
        note = self.source.work / "note"
        atomic(note, b"before")
        digest = self.transfer()["digest"]
        atomic(note, b"changed")
        with self.assertRaises(Error):
            self.inspect(self.source, "backup")
        self.assertEqual((self.source.backup / "work/note").read_bytes(), b"before")
        with self.assertRaises(Error):
            self.inspect(self.dest, "restore")
        with self.assertRaises(Error):
            self.inspect(self.dest, "restore", expected="00" * 32)
        extra = self.dest.backup / "work/.pi/settings.json"
        atomic(extra, b"SYNTHETIC-PRIVATE")
        with self.assertRaises(Error):
            self.inspect(self.dest, "rehearse", expected=digest)
        extra.unlink()
        extra.parent.rmdir()
        path = self.dest.backup / "work/note"
        atomic(path, b"tampered")
        with self.assertRaises(Error):
            self.inspect(self.dest, "restore", expected=digest)
        path.unlink()
        with self.assertRaises(Error):
            self.inspect(self.dest, "rehearse", expected=digest)
        self.assertFalse((self.dest.home / ".local").exists())

    def test_never_adopt_an_occupied_or_linked_destination(self):
        digest = self.transfer()["digest"]
        self.dest.data.mkdir(parents=True)
        for op in ("rehearse", "restore"):
            with self.assertRaises(Error):
                self.inspect(self.dest, op, expected=digest)
        self.assertFalse(list(self.dest.data.iterdir()))
        self.dest.data.rmdir()
        self.dest.data.symlink_to(self.source.data)
        with self.assertRaises(Error):
            self.inspect(self.dest, "restore", expected=digest)
        self.assertTrue(self.dest.data.is_symlink())

    def test_private_modes_links_special_files_and_size(self):
        for kind in ("symlink", "hardlink", "fifo", "oversize", "readable"):
            path = self.source.work / "note"
            if kind == "symlink":
                path.symlink_to(self.source.home)
            elif kind == "hardlink":
                path.hardlink_to(self.source.root / "user-prompt.txt")
            elif kind == "fifo":
                os.mkfifo(path)
            elif kind == "oversize":
                with path.open("wb") as stream:
                    stream.truncate(recovery_target.MAX_FILE + 1)
            else:
                atomic(path, b"private")
                path.chmod(0o644)
            with self.subTest(kind=kind), self.assertRaises(Error):
                self.inspect(self.source, "preview")
            path.unlink()
        self.source.work.chmod(0o755)
        with self.assertRaises(Error):
            self.inspect(self.source, "preview")

    def test_session_validation_before_backup(self):
        for changes in ({"type": "message"}, {"version": 2}, {"parentSession": "/elsewhere"}, {"cwd": "/elsewhere"}):
            self.session(**changes)
            with self.assertRaises(Error):
                self.inspect(self.source, "backup")
        path = self.session()
        with path.open("ab") as stream:
            stream.write(b'{"type":"message"')
        with self.assertRaises(Error):
            self.inspect(self.source, "backup")
        self.assertFalse(self.source.backup.parent.exists())

    def test_untrusted_response_is_bounded_and_sanitized(self):
        report = self.inspect(self.source, "preview")
        for value in (b"SYNTHETIC-PRIVATE", b"x" * 513, json.dumps({**report, "files": True}).encode(),
                      json.dumps({**report, "secret": "SYNTHETIC-PRIVATE"}).encode(),
                      json.dumps({**report, "sessions": 1}).encode()):
            with patch.object(self.source, "target", return_value=value), self.assertRaises(Error) as failure:
                self.inspect(self.source, "preview")
            self.assertEqual(failure.exception.code, "target_report")
            self.assertNotIn("SYNTHETIC-PRIVATE", str(failure.exception))
