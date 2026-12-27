"""A different agent ID cannot claim an adoption's account or public identity."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from buzz_server import __version__, adoption, dependencies, move, recovery, recovery_record
from buzz_server.storage import write_json
import test_adoption


class ReservationTests(unittest.TestCase):
    def setUp(self):
        self.flow = test_adoption.AdoptionTests()
        self.addCleanup(self.flow.doCleanups)
        self.flow.setUp()
        self.host = self.flow.host
        self.other = SimpleNamespace(pw_name="other", pw_uid=self.host.entry.pw_uid + 1,
                                     pw_gid=self.host.entry.pw_gid + 1, pw_dir="/home/other")

    def reserve_only(self, entry):
        options = ("--account", entry.pw_name, *self.flow.options[2:])
        with (patch.object(adoption, "account", return_value=entry), patch.object(move, "account", return_value=entry),
              patch.object(adoption, "reserve", side_effect=KeyboardInterrupt)):
            code = self.flow.call("preview", *options)["approval"]
            self.flow.call("stage", *options, "--approve", code, success=False)
        self.assertEqual(self.flow.call("status")["step"], "reserving")
        self.assertFalse(self.host.bindings.path(self.flow.name).exists())

    def refused_create(self, entry, *options):
        with patch("buzz_server.accounts.account", return_value=entry):
            result = self.host.call("create", "neighbor", "--account", entry.pw_name,
                                    "--config", str(self.host.config), *options, success=False)
        self.assertEqual(result["code"], "adoption_active")
        self.assertFalse(self.host.bindings.path("neighbor").exists())

    def test_reserving_already_excludes_a_sibling_create_recovery_or_adoption(self):
        self.reserve_only(self.host.entry)
        self.refused_create(self.host.entry)
        self.refused_create(self.other, "--expect-identity", self.flow.key)
        for attr in ("pw_uid", "pw_dir"):
            collision = SimpleNamespace(**{**vars(self.other), attr: getattr(self.host.entry, attr)})
            self.refused_create(collision)
        self.flow.private.reset_mock()
        for command in (("recover", "check", "neighbor", "--account", "fixture"),
                        ("adopt", "preview", "neighbor", *self.flow.options)):
            self.assertEqual(self.host.call(*command, success=False)["code"], "adoption_active")
        self.flow.private.assert_not_called()
        self.assertFalse(self.host.bindings.path("neighbor").exists())
        self.assertEqual(self.flow.call("resume")["step"], "staged")

    def test_missing_receipt_does_not_release_the_manifest_reservation(self):
        self.flow.trial()
        before = self.host.model.effects.copy()
        self.refused_create(self.host.entry)
        self.flow.receipt.unlink()
        self.refused_create(self.host.entry)
        self.refused_create(self.other, "--expect-identity", self.flow.key)
        self.assertEqual(self.host.model.effects, before)

    def test_missing_receipt_after_abandonment_never_releases_an_imported_key(self):
        with patch.object(adoption, "stage", side_effect=KeyboardInterrupt):
            self.flow.call("stage", *self.flow.options, "--approve", self.flow.preview(), success=False)
        self.flow.call("abandon")
        self.flow.receipt.unlink()
        self.refused_create(self.host.entry)
        self.refused_create(self.other, "--expect-identity", self.flow.key)
        self.host.call("start", self.flow.name, success=False)
        self.assertFalse(self.host.model.effects)

    def test_recovery_with_the_same_key_checks_before_a_new_receipt_and_on_retry(self):
        self.reserve_only(self.host.entry)
        backup = {"version": 1, "cli": __version__, "id": "neighbor", "source": "11" * 32,
                  "identity": self.flow.key, "revision": 1, "iron_required": False, "attempt": "34" * 16,
                  "config": {**self.flow.config, "prompt_file": "/user-prompt.txt"}, "prompt": "", "snapshot": None,
                  "data": {"files": 1, "bytes": 64, "sessions": 0, "digest": "12" * 32}}
        path = self.host.store.root.parent / "backup.json"
        write_json(path, backup)
        approval = recovery_record.code([self.flow.destination.return_value, backup])[:24]
        options = ("--account", self.other.pw_name, "--backup", str(path))
        with patch.object(recovery, "account", return_value=self.other):
            for action, flag, value in (("rehearse", "--check", recovery_record.code(backup)[:24]),
                                        ("restore", "--approve", approval)):
                result = self.host.call("recover", action, "neighbor", *options, flag, value, success=False)
                self.assertEqual(result["code"], "adoption_active")
                self.assertFalse(recovery_record.current_path(self.host.store, "neighbor").exists())
            # A restore that had already recorded intent must check again on resume.
            binding = self.host.bindings.expected("neighbor", self.other)
            recovery_record.Receipt.new(self.host.store, binding, backup, source=False)
            result = self.host.call("recover", "resume", "neighbor", success=False)
            self.assertEqual(result["code"], "adoption_active")
            self.assertFalse(self.host.bindings.path("neighbor").exists())

    def test_unrelated_account_and_key_can_still_create(self):
        self.reserve_only(self.other)
        before = self.flow.receipt.read_bytes()
        self.host.initial_identity = "e1" * 32
        with (patch.object(dependencies, "PACKAGES", self.host.packages),
              patch("buzz_server.cli.check_harness"), patch("buzz_server.account_lifecycle.check_harness")):
            result = self.host.call("create", "neighbor", "--account", "fixture", "--config", str(self.host.config))
        self.assertEqual(result["identity"], self.host.initial_identity)
        self.assertEqual(result["desired"], "stopped")
        self.assertEqual(self.flow.receipt.read_bytes(), before)
