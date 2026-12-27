"""Exercise the actual dedicated-UID transfer program without sudo or a real account."""
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from buzz_server import account_target, identity, recovery_data
from buzz_server.errors import Error
from buzz_server.storage import Store, atomic, write_json
from test_recovery_data import Account


ATTEMPT = "c7" * 16


class TransferTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.dest = Account(root, "destination")
        self.transfer = self.dest.home / ".buzz-server-adopt/trial"
        self.key, self.public = identity.generate()
        self.prompt = "SYNTHETIC-PRIVATE private Pi prompt"
        self.common = {"owner": "1b" * 32, "relay_url": "wss://relay.example.test",
                       "profile": {"name": "Test", "about": "Synthetic", "avatar": ""},
                       "sender_policy": {"mode": "allowlist", "allowlist": ["a0" * 32]}}
        self.config = {**self.common, "prompt_file": "/review/private",
                       "harness": {"kind": "pi", "command": "/usr/local/bin/pi-acp"}, "provider": {"kind": "pi-managed"}}
        self.plan = {"identity": self.public, "config": self.config, "source_harness": "claude-code",
                     "prompt_sha256": sha256(self.prompt.encode()).hexdigest()}
        self.source = {**self.common, "identity": self.public, "bridge": "buzz-acp", "harness": "claude-code",
                       "version": 1, "owner_auth": None}
        self.file = self.transfer / "source.json"
        self.private = self.transfer / "identity.key"
        write_json(self.file, self.source)
        atomic(self.private, self.key.encode())

    def check(self, operation="preview", **changes):
        return recovery_data.adoption(self.dest, operation, {**self.plan, **changes},
                                      attempt=ATTEMPT, desired="stopped")

    def test_retirement_requires_empty_transfer_and_managed_namespace(self):
        self.refused("vacant")
        self.file.unlink()
        self.refused("vacant")
        self.private.unlink()
        self.assertIsNone(self.check("vacant"))
        atomic(self.dest.data.parent / ".adopt-partial/identity.key", b"SYNTHETIC-PRIVATE")
        self.refused("vacant")
        self.assertEqual((self.dest.data.parent / ".adopt-partial/identity.key").read_bytes(), b"SYNTHETIC-PRIVATE")

    def test_retirement_cannot_follow_links_or_use_arbitrary_target_output(self):
        self.private.unlink()
        self.file.unlink()
        self.transfer.rmdir()
        self.transfer.symlink_to(self.dest.home)
        self.refused("vacant")
        for raw in (b"{}", b'{"vacant": 1}\n', b'{"vacant": true, "extra": "SYNTHETIC-PRIVATE"}\n'):
            with patch.object(self.dest, "target", return_value=raw):
                self.refused("vacant")

    def refused(self, operation="preview", **changes):
        with self.assertRaises(Error) as caught:
            self.check(operation, **changes)
        self.assertEqual(caught.exception.code, "adoption_data")
        self.assertNotIn(self.key, str(caught.exception))
        self.assertNotIn("SYNTHETIC-PRIVATE", str(caught.exception))

    def test_private_import_is_no_replace_and_retry_checks_the_exact_tree(self):
        atomic(self.private, (self.key + "\n").encode())
        before = self.private.stat()
        with patch.object(self.dest, "target", wraps=self.dest.target) as target:
            self.assertEqual(self.check(), "claude-code")
            self.assertFalse((self.dest.home / ".local").exists())
            self.assertEqual(self.check("import"), "claude-code")
            for call in target.call_args_list:
                self.assertNotIn(self.key, call.args[0])
                self.assertNotIn(self.key.encode(), call.kwargs["input"])
                self.assertNotIn(self.prompt.encode(), call.kwargs["input"])
                self.assertNotIn(b"/review/private", call.kwargs["input"])
        key = self.dest.root / "identity.key"
        original = key.stat()
        self.assertFalse(os.path.samestat(original, before))
        self.assertEqual(original.st_mode & 0o777, 0o600)
        self.assertEqual(key.read_bytes(), self.key.encode())
        self.assertEqual(self.private.read_bytes(), (self.key + "\n").encode())
        self.assertEqual([p.name for p in self.dest.root.iterdir()], ["identity.key"])
        self.check("import")
        self.assertTrue(os.path.samestat(original, key.stat()))
        self.refused()
        with self.assertRaises(Error):
            recovery_data.adoption(self.dest, "import", self.plan, attempt="a9" * 16)
        atomic(self.dest.root / "work/note", b"keep me")
        self.refused("import")
        self.assertTrue(os.path.samestat(original, key.stat()))
        self.assertEqual((self.dest.root / "work/note").read_bytes(), b"keep me")

    def signed_grants(self):
        key, owner = identity.generate()
        self.config["owner"] = self.source["owner"] = owner

        def sign(scope="", agent=self.public):
            return ["auth", owner, scope, identity.schnorr_sign(key, identity.owner_digest(agent, scope)).hex()]

        return sign

    def test_preview_rejects_wrong_keys_invalid_signature_scope_and_ambiguous_grants(self):
        sign = self.signed_grants()
        tag = sign()
        other = identity.generate()[1]
        for invalid in (sign("kind=0"), sign("kind=0&created_at<4294967295"), sign("kind=1"),
                        sign(agent=other), ["auth", other, "", tag[3]], [*tag[:3], "00" * 64],
                        [*tag, tag[3]], [tag, tag], json.dumps(tag), False):
            write_json(self.file, {**self.source, "owner_auth": invalid})
            self.refused()
            self.refused("import")
        self.assertFalse((self.dest.home / ".local").exists())

    def test_verified_grant_is_pinned_and_survives_interrupted_apply(self):
        sign = self.signed_grants()
        tag, replacement = sign(), sign()
        raw = json.dumps(tag, separators=(",", ":")).encode()
        digest = sha256(raw).hexdigest()
        self.source["owner_auth"] = tag
        write_json(self.file, self.source)
        with patch.object(self.dest, "target", wraps=self.dest.target) as target:
            self.assertEqual(recovery_data.adoption(self.dest, "preview", self.plan), "claude-code")
            self.assertEqual(self.plan["grant_sha256"], digest)
            self.assertNotIn(tag[3], json.dumps(self.plan))
            self.refused("import", grant_sha256=None)
            for changed in (None, replacement):
                write_json(self.file, {**self.source, "owner_auth": changed})
                self.refused("import")
            write_json(self.file, self.source)
            self.check("import")
            seed = self.dest.root / "owner-auth.json"
            inode = seed.stat()
            self.assertEqual(inode.st_mode & 0o777, 0o600)
            self.assertTrue(seed.read_bytes() == raw)
            self.check("import")
            self.assertTrue(os.path.samestat(inode, seed.stat()))
            for call in target.call_args_list:
                self.assertNotIn(tag[3], call.args[0])
                self.assertNotIn(tag[3].encode(), call.kwargs["input"])

        store = Store(self.dest.data / "state")
        request = {"identity": self.public, "adoption": ATTEMPT, "config": dict(self.config),
                   "revision": 1, "prompt": self.prompt, "grant_sha256": digest}
        definition = self.dest.root / "definition.json"
        with (patch.object(account_target, "BINDING", self.dest.binding.document(), create=True),
              patch.object(account_target, "REQUEST", request, create=True),
              patch.object(account_target, "PAYLOAD", self.dest.data),
              patch.object(account_target, "modules", return_value=store),
              patch("buzz_server.runtime.prepare")):
            seed.chmod(0o400)
            with self.assertRaises(ValueError):
                account_target.apply()
            seed.chmod(0o600)
            atomic(seed, json.dumps(replacement, separators=(",", ":")).encode())
            with self.assertRaises(ValueError):
                account_target.apply()
            self.assertFalse(definition.exists())
            atomic(seed, raw)
            # Lose the acknowledgement after writing the definition.
            account_target.apply()
            self.assertTrue(seed.exists())
        doc = store.load("trial")
        self.assertTrue(doc["owner_auth"] == tag)
        for path in (self.dest.work, self.dest.pi, self.dest.root / "home/.config", self.dest.root / "home/.local/share"):
            path.mkdir(parents=True, exist_ok=True)
        self.assertTrue(recovery_data.inspect(self.dest, "reconcile", ATTEMPT, self.public, config=self.config,
                                              prompt=self.prompt, revision=1, grant_sha256=digest))
        atomic(seed, b"[]")
        self.refused("stage")
        self.assertEqual(seed.read_bytes(), b"[]")
        atomic(seed, raw)
        self.check("stage")
        self.assertFalse(seed.exists())
        self.check("stage")
        self.check("check")
        self.refused("check", grant_sha256=None)
        for changed in (None, replacement):
            write_json(definition, {**doc, "owner_auth": changed})
            self.refused("check")
        del doc["owner_auth"]
        write_json(definition, doc)
        self.refused("check")

    def test_key_source_and_every_access_field_must_match_before_effects(self):
        for fields in ({"identity": "ab" * 32}, {"owner": "55" * 32}, {"relay_url": "wss://other.example.test"},
                       {"profile": {**self.common["profile"], "avatar": "https://example.test/different"}},
                       {"sender_policy": {"mode": "anyone", "allowlist": []}},
                       {"sender_policy": {"mode": "allowlist", "allowlist": ["dd" * 32]}},
                       {"owner_auth": ["auth", "SYNTHETIC-PRIVATE"]}, {"auth_tag": None},
                       {"bridge": "desktop"}, {"harness": "custom"}, {"version": True},
                       {"credentials": "SYNTHETIC-PRIVATE"}, {"agents": [self.source]}):
            with self.subTest(field=next(iter(fields))):
                write_json(self.file, {**self.source, **fields})
                self.refused()
                self.refused("import")
        for field in self.source:
            write_json(self.file, {k: v for k, v in self.source.items() if k != field})
            self.refused()
        atomic(self.file, b'{"owner_auth":null,' + json.dumps(self.source).encode()[1:])
        self.refused()
        write_json(self.file, self.source)
        self.refused("import", source_harness="goose")
        wrong = identity.generate()[0].encode()
        atomic(self.private, wrong)
        self.refused()
        self.refused("import")
        self.assertEqual(self.private.read_bytes(), wrong)
        self.assertFalse((self.dest.home / ".local").exists())

    def test_nsec_is_decoded_only_inside_the_private_account(self):
        # Public synthetic fixture for scalar one, also used by the offline move tests.
        nsec = b"nsec1" + b"q" * 51 + b"smhltgl"
        key = f"{1:064x}"
        public = identity.public(key)
        self.plan["identity"] = public
        write_json(self.file, {**self.source, "identity": public})
        for damaged in (nsec[:-1] + b"a", nsec + b"\n\n", b" " + nsec, b"N" + nsec[1:], nsec.upper()):
            atomic(self.private, damaged)
            self.refused()
        atomic(self.private, nsec + b"\n")
        with patch.object(self.dest, "target", wraps=self.dest.target) as target:
            self.assertEqual(self.check(), "claude-code")
            self.assertEqual(self.check("import"), "claude-code")
            for call in target.call_args_list:
                self.assertNotIn(nsec, call.kwargs["input"])
                self.assertNotIn(key.encode(), call.kwargs["input"])
        self.assertEqual((self.dest.root / "identity.key").read_bytes(), key.encode())
        self.assertEqual(self.private.read_bytes(), nsec + b"\n")

    def test_first_publication_requires_fresh_pi_state_but_later_checks_keep_work(self):
        self.check("import")
        root = self.dest.root
        prompt = root / "user-prompt.txt"
        atomic(prompt, self.prompt.encode())
        write_json(root / "definition.json", {"version": 1, "id": "trial", "revision": 1, "identity": self.public,
                   "desired": "stopped", "config": {**self.config, "prompt_file": str(prompt)}})
        for path in (self.dest.work, self.dest.pi, root / "home/.config", root / "home/.local/share"):
            path.mkdir(parents=True)
        self.check("stage")
        for path in (self.dest.work / "note", self.dest.pi / "auth.json", root / "home/.config/script",
                     self.dest.pi / "settings.json"):
            atomic(path, b"SYNTHETIC-PRIVATE")
            self.refused("stage")
            self.check("check")
            self.assertEqual(path.read_bytes(), b"SYNTHETIC-PRIVATE")
            path.unlink()
        (root.parent / "other").mkdir()
        self.refused("check")
        self.refused("stage")

    def test_publication_race_never_overwrites_a_foreign_definition_or_prompt(self):
        self.check("import")
        root = self.dest.root
        store = Store(self.dest.data / "state")
        request = {"identity": self.public, "adoption": ATTEMPT, "config": dict(self.config),
                   "revision": 1, "prompt": self.prompt}
        definition = root / "definition.json"
        prompt = root / "user-prompt.txt"
        with (patch.object(account_target, "BINDING", self.dest.binding.document(), create=True),
              patch.object(account_target, "REQUEST", request, create=True),
              patch.object(account_target, "PAYLOAD", self.dest.data),
              patch.object(account_target, "modules", return_value=store),
              patch("buzz_server.runtime.prepare", side_effect=lambda *_a, **_k: atomic(definition, b"foreign"))):
            atomic(prompt, b"foreign prompt")
            with self.assertRaises(ValueError):
                account_target.apply()
            self.assertEqual(prompt.read_bytes(), b"foreign prompt")
            self.assertFalse(definition.exists())
            atomic(prompt, self.prompt.encode())
            inode = prompt.stat()
            with self.assertRaises(Error):
                account_target.apply()
            self.assertEqual(definition.read_bytes(), b"foreign")
            self.assertTrue(os.path.samestat(inode, prompt.stat()))
            self.assertEqual((root / "identity.key").read_text(), self.key)

    def test_no_links_insecure_modes_unlisted_files_or_foreign_destination(self):
        self.private.chmod(0o644)
        self.refused()
        self.private.chmod(0o600)
        self.transfer.chmod(0o755)
        self.refused()
        self.transfer.chmod(0o700)
        link = self.dest.home / "other"
        link.hardlink_to(self.private)
        self.refused()
        link.unlink()
        self.private.rename(link)
        self.private.symlink_to(link)
        self.refused()
        self.private.unlink()
        os.mkfifo(self.private)
        self.refused()
        self.private.unlink()
        link.rename(self.private)
        atomic(self.transfer / "auth.json", b"SYNTHETIC-PRIVATE")
        self.refused("import")
        (self.transfer / "auth.json").unlink()
        (self.transfer.parent / "another").mkdir()
        self.refused()
        (self.transfer.parent / "another").rmdir()
        self.dest.data.parent.mkdir(parents=True)
        self.dest.data.symlink_to(self.transfer)
        self.refused("import")
        self.dest.data.unlink()
        self.dest.data.mkdir()
        self.refused("import")
        self.assertEqual(list(self.dest.data.iterdir()), [])
        self.assertEqual(self.private.read_bytes(), self.key.encode())

    def test_verify_does_not_touch_work_or_accept_a_changed_definition(self):
        self.check("import")
        root = self.dest.root
        prompt = root / "user-prompt.txt"
        atomic(prompt, self.prompt.encode())
        atomic(root / "work/note", b"do not replace")
        doc = {"version": 1, "id": "trial", "revision": 1, "identity": self.public,
               "desired": "stopped", "config": {**self.config, "prompt_file": str(prompt)}}
        write_json(root / "definition.json", doc)
        self.check("check")
        for fields in ({"owner_auth": None}, {"desired": "running"}, {"revision": True},
                       {"config": {**doc["config"], "sender_policy": {"mode": "anyone", "allowlist": []}}}):
            write_json(root / "definition.json", {**doc, **fields})
            self.refused("check")
        write_json(root / "definition.json", doc)
        atomic(prompt, b"changed")
        self.refused("check")
        atomic(prompt, self.prompt.encode())
        atomic(root / "identity.key", identity.generate()[0].encode())
        self.refused("check")
        self.assertEqual((root / "work/note").read_bytes(), b"do not replace")

    def test_untrusted_output_cannot_select_a_worker_or_leak_content(self):
        for raw in (b"not json", b"{}" * 1000, b'{"harness":"pi","harness":"pi"}',
                    b'{"grant_sha256": "abc", "harness": "pi"}\n',
                    b'{"grant_sha256": "' + b"1" * 64 + b'", "harness": "custom"}\n',
                    b'{"grant_sha256": "' + b"a" * 128 + b'", "harness": "pi"}\n',
                    json.dumps({"harness": self.key}).encode(), b'{"checked": 1}\n'):
            with patch.object(self.dest, "target", return_value=raw), self.assertRaises(Error) as error:
                self.check()
            self.assertEqual(error.exception.code, "target_report")
            self.assertNotIn(self.key, str(error.exception))
