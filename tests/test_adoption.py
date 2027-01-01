"""Destination CLI and interlocks using synthetic NSS, worker, relay and system manager."""
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from buzz_server import account_lifecycle, accounts, adoption_record, adoption_reply, recovery_data
from buzz_server import release
from buzz_server.account_supervisor import AccountSystemd
from buzz_server.errors import Error
from buzz_server.storage import atomic, read_json, write_json
import test_account_cli


CHANNEL = "c9e8c578-d9bc-40bd-8c60-773e86e9a180"
START = ("--source-excluded", "--access-ready")


class AdoptionTests(unittest.TestCase):
    def setUp(self):
        self.host = host = test_account_cli.DedicatedCliTests()
        self.addCleanup(host.doCleanups)
        host.setUp()
        for stage in host.upgrade_fixture():
            self.enterContext(stage)
        self.preflight = self.enterContext(patch("buzz_server.pi.preflight"))
        self.destination = self.enterContext(patch("buzz_server.move.destination_id", return_value="8f" * 32))
        self.private = self.enterContext(patch.object(recovery_data, "adoption", return_value="claude-code"))
        self.profile = self.enterContext(patch.object(adoption_reply, "check_profile"))
        self.verify = self.enterContext(patch.object(adoption_reply, "verify", return_value="4b" * 32))
        self.name, self.key = "assistant", "cd" * 32
        self.invoke = "af" * 16
        self.config = {**read_json(host.config), "harness": {"kind": "pi", "command": "/usr/local/bin/pi-acp"},
                       "provider": {"kind": "pi-managed"},
                       "sender_policy": {"mode": "allowlist", "allowlist": ["de" * 32]}}
        write_json(host.config, self.config)
        self.options = ("--account", "fixture", "--config", str(host.config), "--expect-identity", self.key,
                        "--channel", CHANNEL)
        self.receipt = adoption_record.path(host.store, self.name)
        self.manifest = account_lifecycle.manifest_path(host.bindings, self.name)

    def call(self, action, *args, **kwargs):
        return self.host.call("adopt", action, self.name, *args, **kwargs)

    def preview(self):
        return self.call("preview", *self.options)["approval"]

    def stage(self):
        result = self.call("stage", *self.options, "--approve", self.preview())
        self.assertEqual(result["step"], "staged")
        self.assertFalse(self.host.model.active or self.host.model.enabled)
        self.host.model.overrides["InvocationID"] = self.invoke
        return result

    def trial(self):
        self.stage()
        return self.call("start", *START)

    def test_preview_and_stage_pin_bridge_options(self):
        preview = self.call("preview", *self.options)
        self.assertEqual(preview["session_policy"], "channel")
        self.assertIs(preview["memory_enabled"], True)
        write_json(self.host.config, {**self.config, "session_policy": "thread", "memory_enabled": False})
        updated = self.call("preview", *self.options)
        self.assertNotEqual(preview["approval"], updated["approval"])
        self.assertEqual(updated["session_policy"], "thread")
        self.assertIs(updated["memory_enabled"], False)
        text = self.call("preview", *self.options, structured=False)
        self.assertIn("sessions by thread", text)
        self.assertIn("core memory injection off", text)
        self.stage()
        doc = read_json(self.manifest)
        self.assertEqual(doc["session_policy"], "thread")
        self.assertIs(doc["memory_enabled"], False)

    def test_preview_and_receipt_keep_identifiers_on_their_own_lines(self):
        with patch("sys.stdin.isatty", return_value=False):
            self.assertIn("Channel: " + CHANNEL, self.call("preview", *self.options, structured=False).splitlines())
        for width in (32, 44, 80):
            with (self.subTest(width=width), patch.dict(os.environ, COLUMNS=str(width)),
                  patch("sys.stdin.isatty", return_value=True)):
                lines = self.call("preview", *self.options, structured=False).splitlines()
                self.assertIn(CHANNEL, lines)
                self.assertIn(self.key, lines)
        staged = self.stage()
        with patch("sys.stdin.isatty", return_value=False):
            self.assertIn("Attempt: " + staged["attempt"], self.call("status", structured=False).splitlines())
        for width in (32, 44, 80):
            with (self.subTest(width=width), patch.dict(os.environ, COLUMNS=str(width)),
                  patch("sys.stdin.isatty", return_value=True)):
                lines = self.call("status", structured=False).splitlines()
                self.assertIn(staged["attempt"], lines)
                self.assertIn(staged["destination"][:16], lines)

    def test_offline_preview_and_status_explain_scope_and_next_actions(self):
        with patch.object(release, "before_command") as offers:
            preview = self.call("preview", *self.options)
            self.assertTrue(preview["vacant"])
            self.assertFalse(preview["reserved"])
            self.assertIn("sender_policy", preview["carries"])
            self.assertIn("provider_credentials", preview["stays"])
            self.assertIn("fresh_pi_access", preview["required"])
            self.assertEqual(preview["owner"], self.config["owner"])
            self.assertNotIn(self.config["relay_url"], str(preview))
            self.assertIn(preview["approval"], preview["next"])
            help_text = self.call("preview", *self.options, structured=False)
            for text in ("Claude Code", "allowlist", "same-owner", "shell commands", "adopt stage", self.key):
                self.assertIn(text, help_text)
            self.assertFalse(self.receipt.exists() or self.host.bindings.path(self.name).exists())
            self.assertIsNone(self.host.model)
            self.profile.assert_not_called()
            self.verify.assert_not_called()
            self.assertEqual(self.call("status", success=False)["code"], "adoption_missing")
            offers.assert_not_called()
        result = self.stage()
        self.assertEqual(result, self.call("status"))
        self.assertEqual(Path(result["receipt"]), self.receipt)
        self.assertEqual(self.receipt.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(self.host.prompt.read_text(), self.receipt.read_text())
        self.assertTrue(self.host.call("status", self.name)["adoption_active"])
        for command in ("status", "fleet"):
            self.assertIn("adopt status assistant", self.host.call(command, self.name, structured=False))
        self.assertEqual(self.host.call("fleet", "--attention")["agents"][0]["reasons"], ["adoption"])

    def test_setup_approved_after_preview_keeps_its_unbound_reservation(self):
        approval = self.preview()
        binding = self.host.bindings.expected(self.name, self.host.entry)
        saved = accounts.approve_setup(self.host.bindings, binding, "Scout", "ab" * 32,
                                       "wss://relay.example.test", "SYNTHETIC-PRIVATE")
        self.private.reset_mock()
        error = self.call("stage", *self.options, "--approve", approval, success=False)
        self.assertEqual(error["code"], "account_incomplete")
        self.private.assert_not_called()
        self.assertFalse(self.receipt.exists() or self.host.bindings.path(self.name).exists())
        self.assertEqual(accounts.setup_record(self.host.store, self.name), saved)

    def test_full_grant_requires_specific_trust_and_survives_interrupted_apply(self):
        fingerprint = "2c" * 32
        approval = self.preview()
        self.call("stage", *self.options, "--approve", approval, "--trust-full-grant", success=False)

        def transfer(_commands, operation, plan, **kwargs):
            if operation == "preview":
                plan["grant_sha256"] = fingerprint
            else:
                self.assertEqual(plan["grant_sha256"], fingerprint)
            return "claude-code"

        self.private.side_effect = transfer
        preview = self.call("preview", *self.options)
        self.assertNotEqual(preview["approval"], approval)
        self.assertEqual(preview["owner_grant"]["scope"], "full")
        self.assertIn("--trust-full-grant", preview["next"])
        self.assertIn("does not revoke", self.call("preview", *self.options, structured=False))
        self.assertNotIn(fingerprint, str(preview))
        stage = ("stage", *self.options, "--approve", preview["approval"])
        self.call(*stage, success=False)
        fingerprint = "ba" * 32
        self.call(*stage, "--trust-full-grant", success=False)
        self.assertFalse(self.receipt.exists() or self.manifest.exists() or self.host.bindings.path(self.name).exists())
        fingerprint = "2c" * 32
        with patch.object(account_lifecycle.Lifecycle, "apply", side_effect=KeyboardInterrupt):
            self.call(*stage, "--trust-full-grant", success=False)
        self.assertEqual(self.call("status")["step"], "installing")
        with patch.object(recovery_data, "inspect", return_value=False) as reconcile:
            self.assertEqual(self.call("resume")["step"], "staged")
        self.assertEqual(reconcile.call_args.kwargs["grant_sha256"], fingerprint)
        self.assertEqual(self.host.requests[-1][1]["grant_sha256"], fingerprint)
        self.assertFalse(self.host.model.active or self.host.model.enabled)
        self.assertEqual(self.host.call("status", self.name)["configuration"]["owner_grant"], preview["owner_grant"])
        self.host.model.overrides["InvocationID"] = self.invoke
        self.call("start", *START)
        self.assertEqual(self.profile.call_args.kwargs["grant_sha256"], fingerprint)
        self.verify.side_effect = Error("adoption_reply", "Missing attestation.")
        self.call("finish", success=False)
        self.assertFalse(self.host.model.enabled)
        self.assertEqual(self.verify.call_args.kwargs["grant_sha256"], fingerprint)
        self.assertIn("does not revoke", self.call("exclude")["warning"])
        self.call("rollback", "--destination-excluded")
        self.call("verify-return", success=False)
        self.assertEqual(self.call("status")["step"], "returning")
        self.verify.side_effect = None
        self.assertEqual(self.call("verify-return")["step"], "returned")
        self.assertEqual(self.verify.call_args.kwargs["grant_sha256"], fingerprint)

    def test_stage_rejects_stale_or_ambiguous_inputs_before_reservation(self):
        approval = self.preview()
        for patching in (patch.object(self.destination, "return_value", "38" * 32),
                         patch.object(self.private, "return_value", "codex")):
            with patching:
                self.call("stage", *self.options, "--approve", approval, success=False)
        self.call("stage", *self.options[:-1], "bd9d4e10-27d9-4642-9a8a-aef2f28c0925", "--approve", approval, success=False)
        atomic(self.host.prompt, b"changed")
        self.call("stage", *self.options, "--approve", approval, success=False)
        for changes in ({"sender_policy": {"mode": "anyone", "allowlist": []}},
                        {"sender_policy": {"mode": "selected", "allowlist": []}},
                        {"owner": self.key}, {"relay_url": "ws://example.test"},
                        {"provider": {"kind": "claude-code-managed"}}, {"owner_auth": None}):
            write_json(self.host.config, {**self.config, **changes})
            self.call("stage", *self.options, "--approve", approval, success=False)
        write_json(self.host.config, {k: v for k, v in self.config.items() if k != "sender_policy"})
        self.call("preview", *self.options, success=False)
        write_json(self.host.config, self.config)
        atomic(self.host.config, b'{"owner":"SYNTHETIC-PRIVATE",' + self.host.config.read_bytes()[1:])
        self.call("preview", *self.options, success=False)
        self.assertFalse(self.receipt.exists() or self.host.bindings.path(self.name).exists())
        self.assertIsNone(self.host.model)

    def test_reject_shared_identity_and_account_without_contacting_peer(self):
        self.host.store.save({"id": "neighbor", "identity": self.key, "revision": 1,
                              "version": 1, "desired": "stopped", "config": self.config})
        self.call("preview", *self.options, success=False)
        self.host.bindings.reserve("other", "fixture")
        self.call("preview", *self.options, success=False)
        self.assertIsNone(self.host.model)
        self.assertFalse(self.host.bindings.path(self.name).exists())
        self.private.assert_not_called()

    def test_stale_autostart_link_blocks_preview_and_stage(self):
        from buzz_server import move
        absent = move.absent
        approval = self.preview()
        self.private.reset_mock()
        for directory in ("multi-user.target.wants", "multi-user.target.requires"):
            def missing(path):
                return path.parent.name != directory and absent(path)

            with patch.object(move, "absent", side_effect=missing):
                self.call("preview", *self.options, success=False)
                self.call("stage", *self.options, "--approve", approval, success=False)
        self.private.assert_not_called()
        self.assertFalse(self.receipt.exists() or self.host.bindings.path(self.name).exists())

    def test_sign_in_only_while_stopped_and_owner_can_copy_the_exact_request(self):
        self.stage()
        self.assertIn("autostart disabled", self.host.call("status", self.name, structured=False))
        refusal = self.host.call("inference", "configure", self.name, success=False)
        self.assertEqual(refusal["code"], "interactive_required")
        with patch("sys.stdin.isatty", return_value=True):
            setup = self.host.call("inference", "configure", self.name, structured=False)
            self.assertIn("adopt status assistant", setup)
            self.assertFalse(self.host.model.enabled or self.host.model.active)
            trial = self.call("start", *START)
            self.host.call("inference", "configure", self.name, structured=False, success=False)
        self.assertEqual([op for op, _ in self.host.requests].count("inference"), 1)
        self.assertEqual(trial["owner_command"], f"buzz messages send --channel {CHANNEL} --mention {self.key} "
                         f"--content '{adoption_reply.mention(trial['challenge'])}'")
        historical = self.call("status", structured=False)
        self.assertNotIn(trial["owner_command"], historical)
        self.assertIn("adopt resume assistant", historical)
        self.assertIn(trial["owner_command"], self.call("resume", structured=False))
        self.assertNotIn(self.config["relay_url"], trial["next"])
        self.assertIn("autostart disabled", self.host.call("stop", self.name, structured=False))
        self.assertNotIn(trial["challenge"], self.call("status", structured=False))
        self.assertIn("Stop requested", self.call("status", structured=False))
        self.assertEqual(self.call("resume"), self.call("status"))
        self.assertEqual(self.host.model.effects.count("start"), 1)

    def test_stage_and_trial_block_every_ordinary_start_path(self):
        self.stage()
        request, = self.host.requests
        self.assertEqual(request[1]["identity"], self.key)
        self.assertEqual(request[1]["config"]["sender_policy"], self.config["sender_policy"])
        self.assertNotIn("creation_id", request[1])
        self.assertEqual(read_json(self.manifest)["adoption_pending"], request[1]["adoption"])
        before = self.host.model.effects.copy()
        for command in (("start", self.name), ("restart", self.name), ("hold", self.name), ("release", self.name),
                        ("delete", self.name), ("configure", self.name, "--config", str(self.host.config)),
                        ("create", self.name, *self.options[:-2]), ("worker", "upgrade", self.name),
                        ("prompt", "clear", self.name), ("owner", "clear", self.name)):
            with self.subTest(command=command[0]):
                self.assertEqual(self.host.call(*command, success=False)["code"], "adoption_active")
        self.host.call("recover", "preview", self.name, "--config", str(self.host.config), success=False)
        self.call("start", "--source-excluded", success=False)
        self.call("start", "--access-ready", success=False)
        self.assertEqual(self.host.model.effects, before)
        self.profile.assert_not_called()
        self.profile.side_effect = Error("adoption_profile", "The signed profile does not match.")
        self.call("start", *START, success=False)
        self.assertEqual(self.host.model.effects, before)
        self.receipt.unlink()
        self.assertEqual(self.host.call("start", self.name, success=False)["code"], "adoption_active")
        self.assertEqual(self.host.model.effects, before)

    def test_lost_reservation_ack_can_only_resume_the_same_attempt(self):
        create = self.host.bindings.__class__.reserve

        def interrupted(bindings, *args, **kwargs):
            create(bindings, *args, **kwargs)
            raise KeyboardInterrupt

        with patch.object(self.host.bindings.__class__, "reserve", interrupted):
            self.call("stage", *self.options, "--approve", self.preview(), success=False)
        self.assertFalse(self.manifest.exists())
        status = self.call("status")
        self.assertEqual(status["step"], "reserving")
        self.assertIn("stay reserved", status["next"])
        self.assertIn("adopt resume assistant", status["next"])
        self.assertIn("adopt status assistant", self.host.call("status", self.name, success=False)["message"])
        self.host.call("create", self.name, *self.options[:-2], success=False)
        self.call("preview", *self.options, success=False)
        self.destination.return_value = "55" * 32
        self.call("resume", success=False)
        self.assertFalse(self.manifest.exists())
        self.destination.return_value = "8f" * 32
        self.assertEqual(self.call("resume")["step"], "staged")
        self.assertEqual(self.host.model.effects.count("publish"), 1)

    def test_lost_publication_ack_never_replays_private_configuration(self):
        original = AccountSystemd.install

        def interrupt(supervisor):
            self.host.model.fail = "reload"
            original(supervisor)

        with patch.object(AccountSystemd, "install", interrupt):
            self.call("stage", *self.options, "--approve", self.preview(), success=False)
        self.assertEqual(self.call("status")["step"], "installing")
        self.assertIn("adopt status assistant", self.host.call("status", self.name, success=False)["message"])
        self.assertIn("adopt status assistant", self.host.call("list", success=False)["message"])
        self.assertEqual([r[0] for r in self.host.requests], ["apply"])
        self.host.model.fail = None
        self.assertEqual(self.call("resume")["step"], "staged")
        self.assertEqual([r[0] for r in self.host.requests], ["apply"])
        self.assertEqual(self.host.model.effects.count("publish"), 1)
        self.assertFalse(self.host.model.active or self.host.model.enabled)

    def test_interrupted_install_rechecks_private_state_before_publishing(self):
        with patch.object(AccountSystemd, "install", side_effect=KeyboardInterrupt):
            self.call("stage", *self.options, "--approve", self.preview(), success=False)
        self.assertEqual(self.call("status")["step"], "installing")
        self.assertIn("adopt abandon assistant", self.call("status", structured=False))
        self.call("exclude", success=False)
        self.assertEqual(self.host.call("delete", self.name, success=False)["code"], "adoption_active")
        self.assertEqual([request[0] for request in self.host.requests], ["apply"])
        self.private.side_effect = Error("adoption_data", "Unexpected credentials or changed identity.")
        self.call("resume", success=False)
        self.assertEqual(self.private.call_args.args[1], "stage")
        self.assertNotIn("publish", self.host.model.effects)
        self.assertEqual(read_json(self.manifest)["phase"], "creating")
        self.private.side_effect = None
        self.assertEqual(self.call("resume")["step"], "staged")
        self.assertEqual([request[0] for request in self.host.requests], ["apply"])
        self.assertEqual(self.host.model.effects.count("publish"), 1)

    def test_changed_target_after_publication_can_still_be_excluded(self):
        def changed(_commands, operation, *_args, **_kwargs):
            if operation == "stage" and "publish" in self.host.model.effects:
                raise Error("adoption_data", "Target changed.")
            return "claude-code"

        self.private.side_effect = changed
        self.call("stage", *self.options, "--approve", self.preview(), success=False)
        self.assertEqual(self.call("status")["step"], "installing")
        self.assertEqual(self.host.call("status", self.name)["phase"], "ready")
        refusal = self.call("abandon", success=False)
        self.assertEqual(refusal["code"], "adoption_ready")
        self.assertIn("adopt exclude assistant", refusal["message"])
        self.host.call("start", self.name, success=False)
        self.assertEqual(self.call("exclude")["step"], "excluded")
        self.assertFalse(self.host.model.loaded or self.host.model.enabled or self.host.model.active)

    def test_abandon_before_reservation_needs_checked_retirement_to_release(self):
        with patch("buzz_server.adoption.reserve", side_effect=KeyboardInterrupt):
            self.call("stage", *self.options, "--approve", self.preview(), success=False)
        first = self.call("status")
        self.assertEqual(first["step"], "reserving")
        self.assertFalse(self.host.bindings.path(self.name).exists())
        self.private.side_effect = Error("adoption_data", "A transfer remains.")
        self.call("abandon", "--transfer-retired", success=False)
        self.assertEqual(self.call("status"), first)
        self.private.side_effect = None
        released = self.call("abandon", "--transfer-retired", "--attempt", first["attempt"])
        self.assertFalse(released["reserved"])
        self.assertEqual(self.private.call_args.args[1], "vacant")
        self.assertEqual(self.call("abandon"), released)
        self.assertEqual(self.call("resume"), released)
        self.assertEqual(self.host.model.effects, [])
        another = self.stage()
        self.assertNotEqual(another["attempt"], first["attempt"])
        self.assertEqual(read_json(self.receipt.parent / "history" / (first["attempt"] + ".json"))["step"], "abandoned")

    def test_abandon_releases_only_pristine_attempt_after_lost_binding_ack(self):
        reserve = self.host.bindings.__class__.reserve

        def interrupted(bindings, *args, **kwargs):
            reserve(bindings, *args, **kwargs)
            raise KeyboardInterrupt

        with patch.object(self.host.bindings.__class__, "reserve", interrupted):
            self.call("stage", *self.options, "--approve", self.preview(), success=False)
        self.assertTrue(self.host.bindings.path(self.name).exists())
        self.assertFalse(self.manifest.exists())
        with patch("buzz_server.move.sync", side_effect=KeyboardInterrupt):
            self.call("abandon", "--transfer-retired", success=False)
        self.assertEqual(self.call("status")["step"], "abandoning")
        self.assertFalse(self.host.bindings.path(self.name).exists())
        self.host.call("create", "other", "--account", "fixture", "--config", str(self.host.config), success=False)
        self.assertFalse(self.call("resume")["reserved"])
        self.assertFalse(self.host.bindings.path(self.name).exists())
        self.assertTrue(self.preview())

    def test_abandon_interrupted_import_without_transfer_or_prompt_keeps_every_claim(self):
        def interrupt(_commands, operation, *_args, **_kwargs):
            if operation == "import":
                raise KeyboardInterrupt
            return "claude-code"

        self.private.side_effect = interrupt
        self.call("stage", *self.options, "--approve", self.preview(), success=False)
        expected = self.call("status")
        self.assertEqual(expected["step"], "importing")
        self.host.prompt.unlink()
        self.private.reset_mock()
        self.private.side_effect = AssertionError("No target work is needed to retain the reservation")
        self.call("abandon", "--transfer-retired", success=False)
        self.call("abandon", "--attempt", "ab" * 16, success=False)
        self.destination.return_value = "ac" * 32
        self.call("abandon", success=False)
        self.destination.return_value = expected["destination"]
        self.assertEqual(self.call("status"), expected)
        result = self.call("abandon", "--attempt", expected["attempt"])
        self.assertEqual(result["step"], "abandoned")
        self.assertTrue(result["reserved"] and result["managed_restart_blocked"] and result["data_retained"])
        self.assertFalse(result["original_started"] or result["transfer_removed"])
        self.assertIn("stay reserved", self.call("status", structured=False))
        self.assertEqual(self.call("abandon"), result)
        self.assertEqual(self.call("resume"), result)
        self.call("start", *START, success=False)
        for command in ("start", "restart", "release", "delete"):
            self.host.call(command, self.name, success=False)
        self.assertEqual(self.host.call("list")["agents"], [])
        self.assertEqual(self.host.call("fleet", "--attention")["agents"], [])
        self.assertEqual(self.host.call("create", "other", "--account", "fixture", "--config", str(self.host.config),
                                       success=False)["code"], "adoption_active")
        self.assertEqual(read_json(self.manifest)["identity"], self.key)
        self.assertFalse(self.host.requests or self.host.model.effects)
        self.private.assert_not_called()

    def interrupted_publication(self, failure):
        install = AccountSystemd.install

        def interrupt(unit):
            self.host.model.fail = failure
            install(unit)
            raise KeyboardInterrupt

        with patch.object(AccountSystemd, "install", interrupt):
            self.call("stage", *self.options, "--approve", self.preview(), success=False)
        status = self.call("status")
        self.assertEqual(status["step"], "installing")
        for hint in ("--json status assistant", "adoption_active", "data.phase ready",
                     "adopt abandon assistant --attempt " + status["attempt"], "adopt exclude assistant"):
            self.assertIn(hint, status["next"])
        self.assertEqual(self.host.call("status", self.name, success=False)["code"], "adoption_active")
        self.assertEqual(read_json(self.manifest)["phase"], "creating")
        self.host.prompt.unlink()
        self.host.config.unlink()
        self.private.side_effect = AssertionError("Do not reconstruct the transfer")
        self.host.model.fail = None
        self.host.model.effects.clear()
        self.host.requests.clear()
        return self.host.model

    def test_abandon_missing_prompt_before_publication_never_creates_a_service(self):
        with patch.object(AccountSystemd, "install", side_effect=KeyboardInterrupt):
            self.call("stage", *self.options, "--approve", self.preview(), success=False)
        self.host.prompt.unlink()
        self.assertIn("Neither worker was started", self.call("abandon", structured=False))
        self.assertEqual(self.host.model.effects, [])
        self.assertEqual(self.call("status")["step"], "abandoned")

    def test_abandon_removes_only_the_matching_stage_after_a_lost_publish_ack(self):
        model = self.interrupted_publication("unlink-stage")
        self.assertIn(model.stage_path, model.files)
        self.assertIn(model.unit_path, model.files)
        self.assertFalse(model.loaded)
        original = model.files[model.stage_path]
        model.files[model.stage_path] = b"foreign"
        self.call("abandon", success=False)
        self.assertEqual(model.effects, [])
        model.files[model.stage_path] = original
        self.assertEqual(self.call("abandon")["step"], "abandoned")
        self.assertEqual(model.effects, ["unlink-stage", "unlink-unit", "reload"])
        self.assertFalse(model.files or self.host.requests)

    def test_abandon_refuses_mismatches_started_or_busy_services_without_effects(self):
        model = self.interrupted_publication(None)
        model.files[model.unit_path] = b"foreign"
        self.call("abandon", success=False)
        model.files[model.unit_path] = model.loaded_definition
        backup = read_json(self.manifest)
        for update in ({"identity": "77" * 32}, {"adoption_pending": "55" * 16},
                       {"desired": "running"}, {"revision": 2}, {"sender_policy": {"mode": "anyone", "allowlist": []}}):
            write_json(self.manifest, {**backup, **update})
            self.call("abandon", success=False)
        write_json(self.manifest, backup)
        marker = self.host.bindings.root / "assistant.recovery-stage"
        data = read_json(marker)
        write_json(marker, {**data, "attempt": "88" * 16})
        self.call("abandon", success=False)
        write_json(marker, data)
        for update in ({"InvocationID": self.invoke}, {"MainPID": "42"}, {"UnitFileState": "enabled"},
                       {"DropInPaths": "/foreign"}, {"ActiveState": "active"}, {"ActiveState": "failed"},
                       {"Job": "53"}, {"ExecMainStatus": "3"}, {"NRestarts": "1"},
                       {"Job": None}, {"ExecMainPID": None}, {"NRestarts": None},
                       {"InvocationID": None}, {"ExecMainStartTimestampMonotonic": None}):
            model.overrides = update
            self.call("abandon", success=False)
        model.overrides.clear()
        with patch("buzz_server.account_supervisor.cgroup_empty", return_value=False):
            self.call("abandon", success=False)
        self.assertEqual(model.effects, [])
        self.assertEqual(self.call("status")["step"], "installing")
        self.assertEqual(self.call("abandon")["step"], "abandoned")
        self.assertEqual(model.effects, ["unlink-unit", "reload"])

    def test_abandon_refuses_truncated_or_wrong_absence_evidence(self):
        with patch.object(AccountSystemd, "install", side_effect=KeyboardInterrupt):
            self.call("stage", *self.options, "--approve", self.preview(), success=False)
        inspect = AccountSystemd.inspect
        for field in ("Id", "SubState", "Job", "UnitFileState", "ExecMainPID"):
            def incomplete(unit, **kwargs):
                state = inspect(unit, **kwargs)
                self.assertEqual(state["LoadState"], "not-found")
                if field == "Id":
                    state[field] = "other.service"
                else:
                    state.pop(field, None)
                return state

            with self.subTest(field=field), patch.object(AccountSystemd, "inspect", incomplete):
                self.call("abandon", success=False)
                self.assertEqual(self.call("status")["step"], "installing")
        self.assertEqual(self.host.model.effects, [])
        self.assertEqual(self.call("abandon")["step"], "abandoned")

    def test_abandon_rechecks_lost_removal_and_keeps_unrelated_state_intact(self):
        # Load the unit first. The *removal* reload below loses its acknowledgement.
        model = self.interrupted_publication(None)
        neighbor = {"id": "neighbor", "identity": "33" * 32, "revision": 1,
                    "version": 1, "desired": "stopped", "config": self.config}
        self.host.store.save(neighbor)
        model.fail = "reload"
        self.call("abandon", success=False)
        self.assertEqual(self.call("status")["step"], "abandoning")
        self.assertNotIn(model.unit_path, model.files)
        self.assertTrue(model.loaded)
        model.fail = None
        model.overrides["MainPID"] = "44"
        self.call("resume", success=False)
        model.overrides.clear()
        mark = adoption_record.Receipt.mark

        def lost_ack(receipt, step, **changes):
            mark(receipt, step, **changes)
            if step == "abandoned":
                raise KeyboardInterrupt

        with patch.object(adoption_record.Receipt, "mark", lost_ack):
            self.call("resume", success=False)
        final = self.call("abandon")
        self.assertEqual(final, self.call("status"))
        self.assertTrue(final["service_removed"])
        self.assertEqual(model.effects, ["unlink-unit", "reload", "reload"])
        self.assertEqual(self.host.store.load("neighbor"), neighbor)
        self.assertFalse(self.host.requests)
        self.assertTrue(self.host.deployment_files)
        self.assertNotIn("SYNTHETIC-PRIVATE", self.receipt.read_text())

    def test_abandon_never_withdraws_an_existing_trial(self):
        trial = self.trial()
        effects = self.host.model.effects.copy()
        self.assertIn("adopt exclude assistant", self.call("abandon", success=False)["message"])
        self.assertEqual(self.call("status")["step"], trial["step"])
        self.assertTrue(self.host.model.active)
        self.assertEqual(self.host.model.effects, effects)

    def test_completion_distinguishes_the_transfer_copy_from_both_workers_keys(self):
        transfer = "~/.buzz-server-adopt/assistant/identity.key"
        self.assertNotIn(transfer, self.trial()["next"])
        complete = self.call("finish")
        self.assertEqual(complete["step"], "complete")
        self.assertEqual(complete["next"], self.call("status")["next"])
        for guidance in (complete["next"], self.call("status", structured=False)):
            for term in ("fixture", "secure or retire", transfer, "backups", "managed key", "original host", "rollback"):
                self.assertIn(term, guidance)
            self.assertIn("adopt exclude assistant", guidance)
        self.assertNotIn(transfer, self.call("exclude")["next"])

    def test_lost_start_and_enable_ack_do_not_replay_and_recheck_the_same_thread(self):
        self.stage()
        model = self.host.model
        control = model.control

        def lose_ack(operation):
            control(operation)
            if operation in {"start", "enable"}:
                raise KeyboardInterrupt

        with patch.object(model, "control", side_effect=lose_ack):
            self.call("start", *START, success=False)
            self.assertEqual(self.call("status")["step"], "starting")
            self.call("start", *START, success=False)
            trial = self.call("resume")
            self.assertEqual(trial["step"], "trial")
            self.assertEqual(self.call("resume"), trial)
            self.assertTrue(model.active and not model.enabled)
            self.call("finish", success=False)
            self.assertEqual(self.call("status")["step"], "enabling")
            self.assertTrue(model.enabled)
            self.host.call("start", self.name, success=False)
            result = self.call("resume")
        self.assertEqual((model.effects.count("start"), model.effects.count("enable")), (1, 1))
        self.assertEqual(result["step"], "complete")
        self.assertEqual(result["reply_event"], "4b" * 32)
        self.assertNotIn("adoption_pending", read_json(self.manifest))
        self.assertEqual(self.host.call("status", self.name)["diagnostics"]["reply"]["outcome"], "operator_confirmed")
        self.host.call("stop", self.name)
        self.host.call("start", self.name)

    def test_lost_enable_ack_and_conflicting_reply_disables_autostart(self):
        self.trial()
        model = self.host.model
        control = model.control

        def lose_ack(operation):
            control(operation)
            if operation == "enable":
                raise KeyboardInterrupt

        with patch.object(model, "control", side_effect=lose_ack):
            self.call("finish", success=False)
        self.assertTrue(model.enabled)
        self.verify.return_value = "d0" * 32
        self.call("resume", success=False)
        self.assertFalse(model.enabled)
        self.assertEqual(self.call("status")["step"], "enabling")
        self.host.call("start", self.name, success=False)
        self.assertEqual(self.call("exclude")["step"], "excluded")

    def test_changed_target_during_profile_query_cannot_start(self):
        self.stage()
        self.profile.side_effect = lambda *_: setattr(self.private, "side_effect", Error("adoption_data", "Changed."))
        self.call("start", *START, success=False)
        self.assertEqual(self.call("status")["step"], "staged")
        self.assertFalse(self.host.model.active or self.host.model.enabled)

    def test_lost_completion_write_then_stopped_retry_reacquires_marker(self):
        trial = self.trial()
        original = adoption_record.Receipt.mark

        def lose_ack(receipt, step, **changes):
            if step == "complete":
                raise OSError()
            original(receipt, step, **changes)

        with patch.object(adoption_record.Receipt, "mark", lose_ack):
            self.call("finish", success=False)
        self.assertNotIn("adoption_pending", read_json(self.manifest))
        self.assertTrue(self.host.call("status", self.name)["adoption_active"])
        self.assertIn("adoption", self.host.call("fleet", "--attention")["agents"][0]["reasons"])
        self.host.call("start", self.name, success=False)
        self.host.call("stop", self.name)
        retry = self.call("start", *START)
        self.assertNotEqual(trial["challenge"], retry["challenge"])
        self.assertEqual(self.call("finish")["step"], "complete")
        self.assertEqual(self.call("exclude")["step"], "excluded")

    def test_failed_trial_or_invocation_change_cannot_enable(self):
        trial = self.trial()
        model = self.host.model
        self.assertEqual(self.verify.call_count, 0)
        model.overrides["InvocationID"] = "ab" * 16
        self.call("finish", success=False)
        self.verify.assert_not_called()
        model.overrides["InvocationID"] = self.invoke
        self.verify.side_effect = Error("adoption_reply", "No reply.")
        self.call("finish", success=False)
        self.assertFalse(model.enabled)
        self.assertEqual(self.call("status")["challenge"], trial["challenge"])
        self.host.call("stop", self.name)
        self.assertNotIn("challenge", self.call("status"))
        self.assertIn("adopt start", self.call("status")["next"])
        self.private.side_effect = Error("adoption_data", "Configuration changed.")
        self.call("start", *START, success=False)
        self.assertFalse(model.active or model.enabled)
        self.private.side_effect = None
        retry = self.call("start", *START)
        self.assertNotEqual(retry["challenge"], trial["challenge"])
        self.verify.side_effect = None
        original = model.control

        def change(operation):
            original(operation)
            if operation == "enable":
                model.overrides["InvocationID"] = "f0" * 16

        with patch.object(model, "control", side_effect=change):
            self.call("finish", success=False)
        self.assertFalse(model.enabled)

    def test_rollback_from_failed_trial_needs_exclusion_and_separate_fresh_reply(self):
        trial = self.trial()
        model = self.host.model
        self.verify.side_effect = Error("adoption_reply", "No reply.")
        self.call("finish", success=False)
        self.call("rollback", "--destination-excluded", success=False)
        self.assertTrue(model.active)
        self.private.side_effect = Error("adoption_data", "Unavailable.")
        model.fail = "reload"
        self.call("exclude", success=False)
        self.assertEqual(self.call("status")["step"], "excluding")
        self.assertIn("adopt resume assistant", self.host.call("status", self.name, success=False)["message"])
        self.call("rollback", "--destination-excluded", success=False)
        model.fail = None
        self.assertEqual(self.call("resume")["step"], "excluded")
        self.assertFalse(model.enabled or model.active or model.loaded)
        self.assertEqual(model.effects.count("unlink-unit"), 1)
        self.host.call("release", self.name, success=False)
        self.assertIn("adopt status assistant", self.host.call("stop", self.name, success=False)["message"])
        self.assertNotIn("buzz-server release", self.host.call("fleet", self.name, structured=False))
        self.call("rollback", success=False)
        model.files[model.unit_path] = b"foreign"
        self.call("rollback", "--destination-excluded", success=False)
        self.assertEqual(self.call("status")["step"], "excluded")
        model.files.clear()
        returned = self.call("rollback", "--destination-excluded")
        self.assertNotEqual(trial["challenge"], returned["challenge"])
        self.assertIn(returned["challenge"], returned["owner_command"])
        self.assertNotIn(trial["challenge"], returned["next"])
        self.assertIn("adopt resume assistant", self.call("status")["next"])
        self.assertIn("already running", self.call("resume")["next"])
        self.call("verify-return", success=False)
        self.assertEqual(self.verify.call_args.args[4], returned["challenge"])
        self.verify.side_effect = None
        model.files[model.stage_path] = b"foreign"
        self.call("verify-return", success=False)
        model.files.clear()
        self.assertEqual(self.call("verify-return")["step"], "returned")
        self.assertTrue(self.host.call("status", self.name)["retired"])
        self.assertEqual(self.host.call("fleet", "--attention")["agents"], [])
        for action in ("start", "release"):
            self.assertEqual(self.host.call(action, self.name, success=False)["code"], "agent_retired")
        self.assertTrue(self.host.call("delete", self.name)["data_retained"])
        self.assertFalse(model.active or model.loaded or model.enabled)

    def test_receipt_corruption_never_authorizes_start_or_return(self):
        self.stage()
        record = read_json(self.receipt)
        for damaged in ({"step": "returning"}, {"version": True}, {"attempt": "1a" * 16},
                        {"plan": {**record["plan"], "identity": "27" * 32}}):
            write_json(self.receipt, {**record, **damaged})
            self.call("start", *START, success=False)
            self.call("rollback", "--destination-excluded", success=False)
            self.host.call("start", self.name, success=False)
        self.assertFalse(self.host.model.active or self.host.model.enabled)
