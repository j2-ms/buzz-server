"""Only synthetic identities, ordinary temporary files and fake managers. No sudo or service actions."""
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from buzz_server import account_lifecycle, adoption_record, identity, move, purge, purge_checks, purge_target, recovery_record
from buzz_server.accounts import Bindings
from buzz_server.errors import Error
from buzz_server.storage import Store, atomic, private_dir, read_json, write_json
import test_account_cli
import test_cli
import test_recovery


def missing(service):
    return {"Id": service, "LoadState": "not-found", "ActiveState": "inactive", "SubState": "dead",
            "MainPID": "0", "ControlGroup": "", "FragmentPath": "", "DropInPaths": "",
            "UnitFileState": "", "Job": ""}


def write(root, relative, value=b"SYNTHETIC-SECRET-DO-NOT-RETURN"):
    path = root / relative
    directory = root
    for name in Path(relative).parent.parts:
        directory = private_dir(directory / name)
    atomic(path, value)
    return path


@contextmanager
def renumbered_device():
    """Model a remount with stable inodes and change times, without mounting anything."""
    def renumber(operation):
        def inspect(*args, **kwargs):
            info = operation(*args, **kwargs)
            fields = {name: getattr(info, name) for name in dir(info) if name.startswith("st_")}
            fields["st_dev"] += 1
            return SimpleNamespace(**fields)
        return inspect

    with patch.object(os, "stat", renumber(os.stat)), patch.object(os, "fstat", renumber(os.fstat)):
        yield


class Removal:
    def preview(self, *flags, success=True):
        return self.host.call("purge", "preview", self.ident, *flags, success=success)

    def remove(self, plan, *flags, success=True):
        return self.host.call("purge", "remove", self.ident, "--confirm-key", plan["identity"],
                              "--review", plan["review"], *flags, success=success)

    def interrupt_after_key(self, plan, *flags):
        original = os.unlink

        def interrupt(name, **kwargs):
            if name == "user-prompt.txt" and "dir_fd" in kwargs:
                raise KeyboardInterrupt
            return original(name, **kwargs)

        with patch.object(os, "unlink", side_effect=interrupt):
            failure = self.remove(plan, *flags, success=False)
        self.assertEqual(failure["code"], "purge_incomplete")
        self.assertFalse(self.key.exists())
        self.assertTrue(self.prompt.exists() and self.work.exists())
        return failure

    def synthetic_files(self):
        self.prompt = write(self.agent, "user-prompt.txt")
        self.snapshot = write(self.agent, "prompt.txt")
        self.work = write(self.agent, "work/private/SYNTHETIC-PRIVATE-task.txt")
        self.login = write(self.agent, "home/.config/goose/secrets.yaml")
        self.hidden = write(self.agent, "work/.env")
        self.note = write(self.agent, "work/recovery-note.txt")
        self.backup = write(self.agent, "work/backup-2026/original.txt")
        self.session = write(self.agent, "home/.local/share/goose/sessions/sessions.db")
        self.sidecar = write(self.agent, "home/.local/share/goose/sessions/sessions.db-wal")
        self.tools = write(self.agent.parents[1], "tools/bin/shared")


class SameAccountRemoval(Removal, unittest.TestCase):
    def setUp(self):
        self.host = test_cli.CliTests()
        self.addCleanup(self.host.doCleanups)
        self.host.setUp()
        self.ident = "agent"
        self.original = self.host.create()
        self.store = Store(self.host.root, create=False)
        self.agent = self.store.directory(self.ident)
        self.record = self.store.root / "purges" / "agent.json"
        self.key = self.agent / "identity.key"
        self.state = missing("buzz-server-agent.service")
        self.manager = self.enterContext(patch.object(purge_checks, "user_state", return_value=self.state))
        self.enterContext(patch.object(purge_checks, "machine", return_value="12" * 16))

    def retire(self):
        result = self.host.call("delete", self.ident)
        self.assertTrue(result["data_retained"] and self.key.exists())
        self.assertFalse((self.agent / "definition.json").exists())
        self.assertFalse(self.record.exists())

    def test_preview_and_explicit_local_removal_leave_same_named_replacement_working(self):
        replacement = self.host.call("create", "replacement", "--config", str(self.host.config_path))
        same_name = self.store.load("replacement")["config"]["profile"]["name"]
        self.assertEqual(self.store.load(self.ident)["config"]["profile"]["name"], same_name)
        self.assertNotEqual(replacement["identity"], self.original["identity"])
        self.synthetic_files()
        original = self.key.read_text()
        self.retire()
        plan = self.preview()
        self.assertEqual(plan["identity"], identity.public(original))
        self.assertEqual(plan["scope"], "user")
        self.assertEqual(plan["selected"]["key"], 1)
        self.assertEqual(plan["selected"]["prompts"], 2)
        self.assertNotIn("work", plan["selected"])
        self.assertTrue(plan["host"] and plan["account"])
        text = self.host.human("purge", "preview", self.ident)
        self.assertIn(plan["next"], text)
        self.assertIn("Left alone if present", text)
        self.assertIn("Separately saved ownership proofs", text)
        self.assertIn(plan["identity"], text)
        self.assertNotIn(original, text + json.dumps(plan))
        self.assertFalse(self.record.exists())
        self.assertTrue(self.key.exists())
        self.assertEqual(self.remove({**plan, "identity": replacement["identity"]}, success=False)["code"], "purge_refused")
        self.assertTrue(self.key.exists())
        self.assertFalse(self.record.exists())
        result = self.remove(plan)
        self.assertEqual(result["step"], "complete")
        self.assertEqual(result["verified_absent"], plan["selected"])
        self.assertFalse(self.key.exists() or self.prompt.exists() or self.snapshot.exists())
        for kept in (self.work, self.hidden, self.note, self.session, self.login, self.tools, self.host.prompt):
            self.assertTrue(kept.exists())
        self.assertEqual(self.record.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(original, self.record.read_text())
        self.assertNotIn("SYNTHETIC", self.record.read_text())
        self.assertFalse(self.remove(plan)["changed"])
        self.assertEqual(self.preview()["step"], "complete")
        self.assertEqual(self.host.call("start", "replacement")["identity"], replacement["identity"])
        self.assertEqual(identity.public((self.store.directory("replacement") / "identity.key").read_text()),
                         replacement["identity"])

    def test_removal_preview_keeps_host_key_and_confirmation_intact(self):
        self.retire()
        host = "scout-operations.community-agents.region.example.test"
        with patch.object(os, "uname", return_value=SimpleNamespace(nodename=host)):
            plan = self.preview()
            self.assertEqual(plan["host"], host)
            for width in (44, 80):
                with (self.subTest(width=width), patch.dict(os.environ, TERM="dumb", COLUMNS=str(width)),
                      patch.object(purge.terminal, "interactive", return_value=True)):
                    lines = self.host.human("purge", "preview", self.ident).splitlines()
                    self.assertEqual(lines[lines.index("Host") + 1], host)
                    self.assertIn(plan["identity"], lines)
                    self.assertIn("  " + plan["next"], lines)
        self.assertTrue(self.key.exists())
        self.assertFalse(self.record.exists())

    def test_confirmation_and_retry_keep_the_custom_launcher_and_quoted_paths(self):
        self.retire()
        self.host.units = self.host.base / "other's $unit directory"
        prefix = self.host.base / "an install 'with spaces'"
        expected = [str(prefix / "bin/buzz-server"), "--state-dir", str(self.host.root),
                    "--unit-dir", str(self.host.units), "purge"]
        # Check the installed prefix while keeping the synthetic installation
        # lock and manifest out of this CLI fixture.
        with patch.object(purge.release, "location", side_effect=[None, prefix]):
            plan = self.preview("--include-sessions")
        self.assertEqual(shlex.split(plan["next"]), [*expected, "remove", self.ident, "--confirm-key",
                                                       plan["identity"], "--review", plan["review"], "--include-sessions"])
        with patch.object(purge.release, "location", side_effect=[None, prefix]):
            error = self.remove({**plan, "review": "b" * 24}, "--include-sessions", success=False)
        self.assertEqual(shlex.split(error["message"].splitlines()[-1]), [*expected, "preview", self.ident])
        self.assertTrue(self.key.exists())

    def test_unprintable_path_never_injects_text_into_the_confirmation(self):
        self.retire()
        self.host.units = self.host.base / "hidden\nunexpected"
        plan = self.preview()
        self.assertNotIn("unexpected", plan["next"])
        self.assertIn("[same launcher and directory options]", plan["next"])
        self.assertEqual(len(plan["next"].splitlines()), 1)

    def test_unretired_or_running_service_and_malformed_confirmation_never_authorize(self):
        self.host.call("start", self.ident)
        self.assertEqual(self.preview(success=False)["code"], "purge_refused")
        self.assertFalse(self.record.exists())
        self.assertTrue(self.key.exists())
        for key in (self.ident, "A name", "0" * 63, "A" * 64, "SYNTHETIC-SECRET-DO-NOT-RETURN"):
            self.assertEqual(self.remove({"identity": key, "review": "a" * 24}, success=False)["code"], "usage")
        self.manager.assert_not_called()

    def test_manager_evidence_and_stale_review_are_rechecked_after_delete(self):
        self.retire()
        plan = self.preview()
        for change in ({"LoadState": "loaded"}, {"ActiveState": "active"}, {"MainPID": "21"},
                       {"Job": "start"}, {"UnitFileState": "enabled"}, {"ControlGroup": "/still-here"},
                       {"DropInPaths": "/other.conf"}, {"FragmentPath": "/other"}, {"Id": "replacement.service"}):
            self.manager.return_value = {**self.state, **change}
            self.assertEqual(self.remove(plan, success=False)["code"], "purge_refused")
        for field in ("Job", "UnitFileState", "ControlGroup"):
            self.manager.return_value = {k: v for k, v in self.state.items() if k != field}
            self.assertEqual(self.remove(plan, success=False)["code"], "purge_refused")
        self.manager.return_value = self.state
        with patch.object(purge_checks, "machine", return_value="34" * 16):
            self.assertEqual(self.remove(plan, success=False)["code"], "purge_refused")
        write(self.agent, "prompt.txt")
        self.assertEqual(self.remove(plan, success=False)["code"], "purge_refused")
        self.assertTrue(self.key.exists())
        self.assertFalse(self.record.exists())
        with self.store.lock():
            self.assertEqual(self.remove(plan, success=False)["code"], "state_busy")

    def test_files_are_private_single_linked_and_the_whole_selection_must_be_safe(self):
        self.synthetic_files()
        self.retire()
        external = self.host.prompt
        extra = self.agent / "work" / "linked"
        extra.symlink_to(external)
        self.preview("--include-work", success=False)
        extra.unlink()
        extra.hardlink_to(external)
        self.preview("--include-work", success=False)
        extra.unlink()
        extra.hardlink_to(self.key)
        self.preview(success=False)
        extra.unlink()
        self.prompt.chmod(0o644)
        self.preview(success=False)
        self.prompt.chmod(0o600)
        self.assertTrue(self.key.exists() and external.exists())
        self.assertFalse(self.record.exists())
        self.key.unlink()
        self.key.symlink_to(external)
        self.preview(success=False)
        self.assertTrue(external.exists())

    def test_partial_removal_has_a_stable_retry_and_preserves_unselected_files(self):
        self.synthetic_files()
        self.retire()
        flags = ("--include-work", "--include-sessions")
        plan = self.preview(*flags)
        self.assertNotIn("SYNTHETIC", json.dumps(plan))
        self.assertEqual(plan["selected"]["work"], 1)
        self.assertEqual(plan["selected"]["sessions"], 2)
        self.assertEqual(self.remove(plan, success=False)["code"], "purge_refused")
        failure = self.interrupt_after_key(plan, *flags)
        self.assertIn("purge preview agent", failure["message"])
        self.assertEqual(shlex.split(failure["message"].splitlines()[-1]), ["buzz-server",
                         "--state-dir", str(self.host.root), "--unit-dir", str(self.host.units),
                         "purge", "preview", self.ident])
        retry = self.preview()
        self.assertEqual(retry["step"], "incomplete")
        self.assertEqual(retry["verified_absent"]["key"], 1)
        self.assertEqual(retry["next"], plan["next"])
        self.assertEqual(self.remove(retry, *flags)["step"], "complete")
        self.assertFalse(self.work.exists() or self.session.exists() or self.sidecar.exists())
        self.assertTrue(self.hidden.exists() and self.note.exists() and self.backup.exists())
        self.assertTrue(self.login.exists() and self.tools.exists())
        self.assertFalse(self.remove(plan, *flags)["changed"])

    def test_interrupted_removal_survives_hostname_and_device_changes_with_fresh_review(self):
        self.synthetic_files()
        self.retire()
        flags = ("--include-work", "--include-sessions")
        plan = self.preview(*flags)
        self.interrupt_after_key(plan, *flags)
        pending = read_json(self.record)
        self.assertNotIn("mount", pending["original"])
        self.assertNotIn("12" * 16, json.dumps([pending, plan]))
        with patch.object(os, "uname", return_value=SimpleNamespace(nodename="renamed.example.test")):
            renamed = self.preview()
            self.assertEqual(renamed["host"], "renamed.example.test")
            self.assertNotEqual(renamed["review"], plan["review"])
            self.assertIn("purge preview", self.remove(plan, *flags, success=False)["message"])
            with renumbered_device():
                self.assertIn("purge preview", self.remove(renamed, *flags, success=False)["message"])
                retry = self.preview()
                self.assertEqual(retry["step"], "incomplete")
                self.assertEqual(retry["verified_absent"]["key"], 1)
                self.assertEqual(retry["selected"], plan["selected"])
                self.assertEqual(read_json(self.record), pending)
                self.assertEqual(self.remove(retry, *flags)["verified_absent"], plan["selected"])
        self.assertEqual(self.preview()["step"], "complete")
        self.assertEqual(read_json(self.record), {**pending, "phase": "complete"})
        self.assertTrue(self.hidden.exists() and self.login.exists())

    def test_resume_requires_the_same_machine_and_supported_private_evidence(self):
        self.synthetic_files()
        self.retire()
        plan = self.preview()
        self.interrupt_after_key(plan)
        pending = read_json(self.record)
        for options in ({"return_value": "34" * 16}, {"side_effect": FileNotFoundError}):
            with patch.object(purge_checks, "machine", **options):
                self.assertEqual(self.preview(success=False)["code"], "purge_refused")
                self.assertEqual(self.remove(plan, success=False)["code"], "purge_refused")
        self.assertEqual(read_json(self.record), pending)
        old = {**pending, "version": 1}
        write_json(self.record, old)
        self.assertIn("record version", self.preview(success=False)["message"])
        self.assertEqual(self.remove(plan, success=False)["code"], "purge_refused")
        self.assertEqual(read_json(self.record), old)
        self.assertTrue(self.prompt.exists())

    def test_new_boot_requires_fresh_consent_even_if_all_paths_and_device_numbers_match(self):
        self.synthetic_files()
        self.retire()
        plan = self.preview()
        self.interrupt_after_key(plan)
        original = self.record.read_bytes()
        boot = "7630d360-33e2-46ed-a02b-ff711c3db925"
        with patch.object(purge_checks, "boot_id", return_value=boot):
            self.assertEqual(self.remove(plan, success=False)["code"], "purge_refused")
            self.assertTrue(self.prompt.exists())
            fresh = self.preview()
            self.assertNotEqual(fresh["review"], plan["review"])
            self.assertNotIn(boot, json.dumps(fresh))
            self.assertEqual(self.record.read_bytes(), original)
            self.assertEqual(self.remove(fresh)["step"], "complete")
            self.assertNotIn(boot.encode(), self.record.read_bytes())

    def test_remount_does_not_authorize_replaced_files_or_a_nested_bind_mount(self):
        self.synthetic_files()
        self.retire()
        plan = self.preview()
        self.interrupt_after_key(plan)
        selected = self.prompt.stat().st_ino
        mount = purge_target.mount

        def crossing(fd):
            device, number = mount(fd)
            return device, number + "0" if os.fstat(fd).st_ino == selected else number

        with renumbered_device():
            with patch.object(purge_target, "mount", crossing):
                self.assertEqual(self.preview(success=False)["code"], "purge_refused")
            retry = self.preview()
            atomic(self.prompt, self.prompt.read_bytes())
            self.assertEqual(self.preview(success=False)["code"], "purge_refused")
            self.assertEqual(self.remove(retry, success=False)["code"], "purge_refused")
        self.assertTrue(self.prompt.exists() and self.snapshot.exists())

    def test_lost_ack_never_reuses_a_retired_id_or_removes_reintroduced_data(self):
        self.retire()
        plan = self.preview()
        original = purge.save

        def lose_ack(authority, record, *, new):
            if not new:
                raise OSError()
            return original(authority, record, new=new)

        with patch.object(purge, "save", side_effect=lose_ack):
            self.assertEqual(self.remove(plan, success=False)["code"], "purge_incomplete")
        self.assertEqual(self.remove(plan)["step"], "complete")
        key, _ = identity.generate()
        atomic(self.key, key.encode())
        self.remove(plan, success=False)
        self.assertEqual(self.key.read_text(), key)
        self.agent.rename(self.host.base / "retained")
        self.assertEqual(self.host.call("create", self.ident, "--config", str(self.host.config_path),
                                        success=False)["code"], "already_exists")

    def test_competing_service_scope_or_identity_blocks_removal(self):
        self.retire()
        binding = self.store.root / "accounts" / "agent.json"
        write_json(binding, {})
        self.preview(success=False)
        binding.unlink()
        self.host.call("create", "replacement", "--config", str(self.host.config_path))
        peer = self.store.load("replacement")
        peer["identity"] = self.original["identity"]
        self.store.save(peer)
        self.preview(success=False)
        self.assertTrue(self.key.exists())

    def test_peer_using_retired_instructions_or_executable_blocks_only_overlapping_selections(self):
        self.synthetic_files()
        self.retire()
        original = self.preview()
        alias = self.host.base / "SYNTHETIC-PRIVATE-alias"
        alias.symlink_to(self.agent, target_is_directory=True)
        self.host.write_config({**self.host.c, "prompt_file": str(alias / self.prompt.name)})
        replacement = self.host.call("create", "replacement", "--config", str(self.host.config_path))
        self.assertNotEqual(replacement["identity"], self.original["identity"])
        for failure in (self.preview(success=False), self.remove(original, success=False)):
            self.assertEqual(failure["code"], "purge_refused")
            self.assertIn("replacement", failure["message"])
            self.assertNotIn("SYNTHETIC", failure["message"])
        self.assertFalse(self.record.exists())
        self.assertTrue(self.key.exists() and self.prompt.exists())

        self.work.chmod(0o700)
        self.host.write_config({**self.host.c, "harness": {"kind": "goose", "command": str(self.work)}})
        self.host.call("configure", "replacement", "--config", str(self.host.config_path))
        self.assertEqual(self.preview("--include-work", success=False)["code"], "purge_refused")
        self.assertEqual(self.remove(self.preview())["step"], "complete")
        self.assertTrue(self.work.exists())

    def test_peer_move_claim_before_manifest_blocks_only_the_same_key_until_release(self):
        self.retire()
        plan = self.preview()
        unrelated = {"id": "other", "identity": "cd" * 32, "destination": "aa" * 32}
        move.note_transfer(self.store, unrelated, purge_target.encode(unrelated), released=False)
        self.assertEqual(self.preview()["review"], plan["review"])
        claim = {"id": "moving", "identity": plan["identity"], "destination": "bb" * 32}
        raw = purge_target.encode(claim)
        move.note_transfer(self.store, claim, raw, released=False)
        for failure in (self.preview(success=False), self.remove(plan, success=False)):
            self.assertEqual(failure["code"], "purge_refused")
            self.assertIn("transfer", failure["message"])
        self.assertTrue(self.key.exists())
        self.assertFalse(self.record.exists())
        move.note_transfer(self.store, claim, raw, released=True)
        self.assertEqual(self.remove(plan)["step"], "complete")
        self.assertFalse(read_json(self.store.root / "moves/other.json")["released"])
        self.assertTrue(read_json(self.store.root / "moves/moving.json")["released"])

    def test_peer_recovery_before_manifest_blocks_matching_key_even_after_lost_pointer(self):
        self.retire()
        plan = self.preview()

        def reserve(ident, key):
            config = {**self.host.c, "prompt_file": "/user-prompt.txt", "provider": {"kind": "pi-managed"},
                      "harness": {"kind": "pi", "command": "/usr/local/bin/pi-acp"}}
            backup = {"version": 1, "cli": "0.1.0", "id": ident, "source": "12" * 32, "identity": key,
                      "revision": 1, "iron_required": False, "attempt": "34" * 16, "config": config,
                      "prompt": self.host.prompt.read_text(), "snapshot": None,
                      "data": {"files": 1, "bytes": 64, "sessions": 0, "digest": "56" * 32}}
            binding = SimpleNamespace(id=ident, account="fixture-" + ident)
            with patch.object(move, "destination_id", return_value="78" * 32):
                return recovery_record.Receipt.new(self.store, binding, backup, source=False)

        other = reserve("other", "ab" * 32)
        self.assertEqual(self.preview()["review"], plan["review"])
        receipt = reserve("restoring", plan["identity"])
        self.assertEqual(self.preview(success=False)["code"], "purge_refused")
        receipt.current.unlink()
        self.assertEqual(self.remove(plan, success=False)["code"], "purge_refused")
        self.assertTrue(self.key.exists() and other.current.exists())
        self.assertTrue((receipt.folder / "receipt.json").exists())
        self.assertFalse(self.record.exists())

    def test_legacy_credentials_and_pending_adoption_inputs_are_protected_without_reading_them(self):
        self.synthetic_files()
        self.retire()
        self.host.call("create", "replacement", "--config", str(self.host.config_path))
        peer = self.store.load("replacement")
        legacy = {**peer["config"], "provider": {"kind": "openai", "model": "fixture", "env_file": str(self.work)}}
        self.store.save({**peer, "config": legacy})
        self.assertIn("replacement", self.preview("--include-work", success=False)["message"])
        self.store.save(peer)
        config = {**self.host.c, "prompt_file": str(self.work), "provider": {"kind": "pi-managed"},
                  "harness": {"kind": "pi", "command": "/usr/local/bin/pi-acp"},
                  "sender_policy": {"mode": "owner-only", "allowlist": []}}
        adoption_record.Receipt.new(self.store, {
            "id": "adopting", "host": "11" * 32, "account": "fixture", "uid": 1501, "home": "/home/fixture",
            "identity": "cd" * 32, "config": config, "prompt_sha256": "12" * 32, "source_harness": "goose",
            "channel": "c9e8c578-d9bc-40bd-8c60-773e86e9a180"})
        self.assertIn("adopting", self.preview("--include-work", success=False)["message"])
        self.assertTrue(self.work.exists() and self.key.exists())
        self.assertFalse(self.record.exists())

    def test_reference_added_after_journaling_blocks_the_first_unlink(self):
        self.synthetic_files()
        self.retire()
        self.host.call("create", "replacement", "--config", str(self.host.config_path))
        plan = self.preview("--include-work")
        peer = self.store.load("replacement")
        original = purge.save

        def change(authority, record, *, new):
            original(authority, record, new=new)
            self.store.save({**peer, "config": {**peer["config"], "prompt_file": str(self.work)}})

        with patch.object(purge, "save", side_effect=change):
            self.assertEqual(self.remove(plan, "--include-work", success=False)["code"], "purge_incomplete")
        self.assertTrue(self.key.exists() and self.work.exists())
        self.assertIn("replacement", self.preview(success=False)["message"])
        self.store.save(peer)
        self.assertEqual(self.remove(plan, "--include-work")["step"], "complete")

    def test_replacing_a_parent_after_preflight_cannot_redirect_an_unlink(self):
        self.retire()
        parked = self.host.base / "parked"
        state = os.open(self.store.root, purge_target.FOLDER)
        self.addCleanup(os.close, state)
        with purge_target.locked(state, exclusive=True):
            sample = purge_target.operate(state, self.store.root, self.ident, False, False, check=lambda: None)

            def redirect():
                self.agent.rename(parked)
                self.agent.symlink_to(parked)

            with self.assertRaises(purge_target.Refused):
                purge_target.operate(state, self.store.root, self.ident, False, False, check=redirect, expected=sample)
        self.assertTrue((parked / "identity.key").exists())

    def test_optional_work_cannot_exceed_the_bounded_walk(self):
        self.synthetic_files()
        self.retire()
        with patch.object(purge_target, "MAX_ENTRIES", 3):
            self.preview("--include-work", success=False)
        self.assertTrue(self.key.exists())
        self.assertFalse(self.record.exists())


class DedicatedRemoval(Removal, unittest.TestCase):
    def setUp(self):
        self.host = test_account_cli.DedicatedCliTests()
        self.addCleanup(self.host.doCleanups)
        self.host.setUp()
        self.ident = "assistant"
        key, self.public = identity.generate()
        self.host.initial_identity = self.public
        self.host.create()
        attempt, = [req["creation_id"] for op, req in self.host.requests if op == "apply"]
        marker = hashlib.sha256((attempt + ":" + self.public).encode("ascii")).digest()
        self.assertTrue(self.host.call("delete", self.ident)["data_retained"])
        self.store = self.host.store
        self.binding = self.host.bindings.load(self.ident)
        self.state = missing(self.binding.service)
        self.calls = []
        # Exercise the operator's exact helper source as our real non-root UID
        # in a private fixture home, never the fake account's absolute path.
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="buzz-purge-")))
        suffix = Path(self.binding.data).relative_to(self.binding.home)
        self.data = self.home
        for name in suffix.parts:
            self.data = private_dir(self.data / name)
        self.target = Store(self.data / "state")
        with self.target.lock():
            self.agent = private_dir(self.target.directory(self.ident))
            self.key = write(self.agent, "identity.key", key.encode())
            self.witness = write(self.agent, ".creation", marker)
            self.synthetic_files()
        self.host.run.side_effect = self.system
        self.enterContext(patch.object(purge_checks, "machine", return_value="12" * 16))

    def system(self, argv, **kwargs):
        if argv[:3] == ["/usr/bin/systemctl", "--system", "show"]:
            self.assertEqual(argv[3], self.binding.service)
            raw = "".join(k + "=" + v + "\n" for k, v in self.state.items()).encode()
            return SimpleNamespace(returncode=0, stdout=raw)
        self.assertEqual(argv[:5], ["/usr/bin/sudo", "--non-interactive", f"--user=#{self.binding.uid}",
                                    f"--group=#{self.binding.gid}", "--"])
        self.assertEqual(argv[-4:-1], ["/usr/bin/python3", "-I", "-c"])
        self.assertEqual(argv[-1], purge.target_source())
        self.assertNotIn("worker.pyz", argv[-1])
        binding, request = json.loads(kwargs["input"])
        self.assertEqual(binding, self.binding.document())
        self.calls.append(request["operation"])
        binding.update(home=str(self.home), data=str(self.data), uid=os.getuid(), gid=os.getgid())
        entry = SimpleNamespace(pw_name=binding["account"], pw_uid=os.getuid(), pw_gid=os.getgid(), pw_dir=str(self.home))
        source = io.BytesIO(purge_target.encode([binding, request]))
        output = io.BytesIO()
        with (patch("pwd.getpwnam", return_value=entry),
              patch("sys.stdin", SimpleNamespace(buffer=source)), patch("sys.stdout", SimpleNamespace(buffer=output))):
            exec(argv[-1], {})
        return SimpleNamespace(returncode=0, stdout=output.getvalue())

    def test_dedicated_only_uses_bound_uid_and_verifies_again_after_removal(self):
        archive = write(self.home, ".buzz-server-recovery/fixture/identity.key", self.key.read_bytes())
        plan = self.preview()
        self.assertEqual(plan["account"], self.binding.account)
        self.assertEqual(plan["identity"], self.public)
        self.assertEqual(plan["scope"], "system")
        self.assertEqual(self.calls, ["inspect"])
        self.remove({**plan, "identity": "a" * 64}, success=False)
        self.assertEqual(self.calls, ["inspect"])
        self.assertEqual(self.remove(plan)["verified_absent"]["key"], 1)
        self.assertEqual(self.calls, ["inspect", "inspect", "remove", "inspect"])
        self.assertFalse(self.key.exists() or self.prompt.exists() or self.snapshot.exists())
        self.assertTrue(self.login.exists() and self.work.exists() and archive.exists())
        self.assertEqual(identity.public(archive.read_text()), self.public)
        self.assertEqual(self.host.bindings.load(self.ident), self.binding)
        self.assertEqual(self.remove(plan)["step"], "complete")
        self.assertEqual(self.calls.count("remove"), 1)

    def test_untrusted_target_key_or_running_manager_cannot_authorize(self):
        self.state.update(ActiveState="active", MainPID="23")
        self.preview(success=False)
        self.assertFalse(self.calls)
        self.state = missing(self.binding.service)
        self.state["Job"] = "start"
        self.preview(success=False)
        self.assertFalse(self.calls)
        self.state["Job"] = ""
        key, _ = identity.generate()
        atomic(self.key, key.encode())
        self.preview(success=False)
        self.assertEqual(self.calls, ["inspect"])
        self.assertEqual(self.key.read_text(), key)

    def test_unfinished_move_adoption_or_recovery_prevent_purge(self):
        for relative in ("adoption/assistant.json", "recovery/assistant/current.json"):
            item = write(self.store.root, relative, b"{}")
            self.preview(success=False)
            item.unlink()
            item.parent.rmdir()
        note = {"version": 1, "id": self.ident, "identity": self.public, "ticket": "12" * 32,
                "host": move.destination_id(self.binding), "released": False}
        path = self.store.root / "moves/assistant.json"
        write_json(path, note)
        self.preview(success=False)
        self.assertFalse(self.calls)
        write_json(path, {**note, "released": True})
        self.preview(success=False)  # A move conflicts with a verified local create.
        self.assertTrue(self.key.exists())

    def forget_creation(self):
        path = account_lifecycle.manifest_path(self.host.bindings, self.ident)
        doc = read_json(path)
        self.assertEqual(doc.pop("goose_creation"), hashlib.sha256(self.witness.read_bytes()).hexdigest())
        write_json(path, doc)

    def test_legacy_dedicated_key_cannot_use_unverifiable_or_stray_marker(self):
        self.forget_creation()
        self.assertIn("Older local keys", self.preview(success=False)["message"])
        atomic(self.witness, b"x" * 32)
        self.preview(success=False)
        self.assertTrue(self.key.exists())
        self.assertNotIn("remove", self.calls)

    def test_legacy_goose_move_requires_release_even_when_its_work_note_is_gone(self):
        self.forget_creation()
        self.witness.unlink()
        self.note.unlink()
        self.assertIn("move release", self.preview(success=False)["message"])
        self.assertTrue(self.key.exists())
        self.assertNotIn("remove", self.calls)
        ticket = {"id": self.ident, "identity": self.public, "destination": move.destination_id(self.binding)}
        raw = purge_target.encode(ticket)
        move.note_transfer(self.store, ticket, raw, released=False)
        self.preview(success=False)
        move.note_transfer(self.store, ticket, raw, released=True)
        self.assertEqual(self.remove(self.preview())["step"], "complete")
        self.assertTrue(read_json(self.store.root / "moves/assistant.json")["released"])

    def test_fresh_goose_witness_is_private_and_bound_to_the_review(self):
        plan = self.preview()  # Ordinary work can include a recovery note.
        original = self.witness.read_bytes()
        atomic(self.witness, b"short")
        self.preview(success=False)
        atomic(self.witness, b"y" * 32)
        self.preview(success=False)  # A fresh preview cannot legitimize unrelated marker bytes.
        self.assertEqual(self.remove(plan, success=False)["code"], "purge_refused")
        atomic(self.witness, original)
        self.assertEqual(self.remove(plan, success=False)["code"], "purge_refused")
        self.assertTrue(self.key.exists())
        self.assertNotIn("remove", self.calls)
        self.assertEqual(self.remove(self.preview())["step"], "complete")
        self.assertTrue(self.witness.exists() and self.note.exists())

    def test_no_journal_or_adoption_marker_with_missing_receipt_fails_closed(self):
        marker = write(self.data, ".adoption.json", purge_target.encode({"version": 1, "attempt": "01" * 16}) + b"\n")
        self.preview(success=False)
        marker.unlink()
        (Bindings(self.store).root / "assistant.unit-operation.json").unlink()
        self.preview(success=False)
        self.assertTrue(self.key.exists())
        self.assertNotIn("remove", self.calls)

    def test_identity_claims_and_deleted_state_are_rechecked_after_journaling(self):
        plan = self.preview()
        original = purge.save

        def racing_change(authority, record, *, new):
            original(authority, record, new=new)
            self.state["Job"] = "10"

        with patch.object(purge, "save", side_effect=racing_change):
            self.assertEqual(self.remove(plan, success=False)["code"], "purge_incomplete")
        self.assertNotIn("remove", self.calls)
        self.assertTrue(self.key.exists())
        self.state["Job"] = ""
        self.assertEqual(self.preview()["step"], "incomplete")
        self.assertEqual(self.remove(plan)["verified_absent"]["key"], 1)

    def test_only_the_selected_pi_sessions_are_removed(self):
        bucket = "--" + str(self.agent / "work").lstrip("/").replace("/", "-") + "--"
        selected = write(self.agent, f"home/.pi/agent/sessions/{bucket}/a-1.jsonl")
        login = write(self.agent, "home/.pi/agent/auth.json")
        other = write(self.agent, "home/.pi/agent/sessions/other/sibling.jsonl")
        plan = self.preview("--include-sessions")
        self.assertEqual(plan["selected"]["sessions"], 3)
        self.assertEqual(self.remove(plan, "--include-sessions")["step"], "complete")
        self.assertFalse(selected.exists() or self.session.exists() or self.sidecar.exists())
        self.assertTrue(login.exists() and other.exists() and self.work.exists())

    def test_only_recognized_local_transcripts_leave_archives_other_projects_and_login_intact(self):
        project = re.sub("[^a-zA-Z0-9]", "-", str(self.agent / "work"))
        session = "ea51b83f-acb8-4567-bdb0-684ab36be26f"
        native = f"home/.claude/projects/{project}/{session}"
        rollout = f"rollout-2026-11-01T14-11-07-{session}.jsonl"
        claude = write(self.agent, native + ".jsonl")
        codex = write(self.agent, "home/.codex/sessions/2026/11/01/" + rollout)
        kept = [write(self.agent, path) for path in (
            native + ".orphaned-42-a.jsonl", "home/.claude/.credentials.json",
            f"home/.claude/projects/other/{session}.jsonl", "home/.codex/auth.json",
            "home/.codex/archived_sessions/" + rollout, "home/.codex/history.jsonl")]
        plan = self.preview("--include-sessions")
        self.assertEqual(plan["selected"]["sessions"], 4)
        self.assertEqual(self.remove(plan, "--include-sessions")["step"], "complete")
        self.assertFalse(claude.exists() or codex.exists())
        self.assertTrue(all(path.exists() for path in kept))

    def test_helper_rejects_an_unexpected_response_and_lost_ack_can_be_reconciled(self):
        plan = self.preview()

        def lost_response(argv, **kwargs):
            result = self.system(argv, **kwargs)
            if result.stdout == b'{"removed":true}':
                result.stdout = b'{"removed":true,"secret":"SYNTHETIC-PRIVATE"}'
            return result

        self.host.run.side_effect = lost_response
        self.assertEqual(self.remove(plan, success=False)["code"], "purge_incomplete")
        self.assertFalse(self.key.exists())
        self.assertEqual(self.preview()["step"], "incomplete")
        self.assertEqual(self.remove(plan)["step"], "complete")
        self.assertEqual(self.calls.count("remove"), 1)

    def test_dedicated_remount_after_interruption_rechecks_the_original_creation_witness(self):
        plan = self.preview("--include-work")
        self.interrupt_after_key(plan, "--include-work")

        def remounted(argv, **kwargs):
            if argv[0] == "/usr/bin/sudo":
                with renumbered_device():
                    return self.system(argv, **kwargs)
            return self.system(argv, **kwargs)

        self.host.run.side_effect = remounted
        self.assertIn("purge preview", self.remove(plan, "--include-work", success=False)["message"])
        retry = self.preview()
        self.assertEqual(retry["step"], "incomplete")
        self.assertEqual(retry["verified_absent"]["key"], 1)
        self.assertEqual(self.remove(retry, "--include-work")["step"], "complete")
        self.assertFalse(self.prompt.exists() or self.work.exists())
        self.assertTrue(self.witness.exists() and self.session.exists())
        atomic(self.witness, self.witness.read_bytes())
        self.assertEqual(self.preview(success=False)["code"], "purge_refused")

    def test_dedicated_target_cannot_change_device_between_inspection_and_unlink(self):
        plan = self.preview()

        def change_during_removal(argv, **kwargs):
            if argv[0] == "/usr/bin/sudo" and json.loads(kwargs["input"])[1]["operation"] == "remove":
                with renumbered_device():
                    return self.system(argv, **kwargs)
            return self.system(argv, **kwargs)

        self.host.run.side_effect = change_during_removal
        self.assertEqual(self.remove(plan, success=False)["code"], "purge_incomplete")
        self.assertTrue(self.key.exists() and self.prompt.exists())
        self.host.run.side_effect = self.system
        self.assertEqual(self.remove(self.preview())["step"], "complete")


class TransferredIdentity(unittest.TestCase):
    def test_two_host_recovery_requires_matching_final_local_evidence(self):
        flow = test_recovery.RecoveryFlowTests()
        self.addCleanup(flow.doCleanups)
        flow.setUp()
        flow.restored()

        def receipts():
            bindings = flow.host.bindings
            doc = account_lifecycle.load(bindings, flow.name)
            return purge_checks.transfers(flow.host.store, bindings, bindings.load(flow.name), doc)

        with self.assertRaises(Error):
            receipts()
        flow.signed(flow.begin())
        proof = flow.finish()["proof"]
        attempt = read_json(proof)["attempt"]
        marker = {"version": 1, "attempt": attempt, **flow.data}
        self.assertEqual(receipts(), (None, {attempt: purge_target.fingerprint(marker)}, False))
        flow.switch()
        with self.assertRaises(Error):
            receipts()
        flow.call("retire", "--proof", proof, "--confirm-complete")
        flow.cmd("delete", flow.name)
        self.assertEqual(receipts(), (None, {}, False))
        accepted = recovery_record.Receipt.load(flow.host.store, flow.name).folder / "accepted.json"
        write_json(accepted, {**read_json(accepted), "attempt": "a" * 32})
        with self.assertRaises(Error):
            receipts()
