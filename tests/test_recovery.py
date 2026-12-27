"""Two synthetic operator installations. Exercise the public CLI and real private receipts."""
from pathlib import Path
import unittest
from unittest.mock import patch

from buzz_server import identity, iron_route, profile, recovery, recovery_record
from buzz_server.accounts import Bindings
from buzz_server.errors import Error
from buzz_server.storage import Store, read_json, write_json
import test_account_cli
from test_iron import CONNECT, ROUTE


class RecoveryFlowTests(unittest.TestCase):
    def setUp(self):
        self.host = host = test_account_cli.DedicatedCliTests()
        self.addCleanup(host.doCleanups)
        host.setUp()
        self.owner = identity.generate()
        self.agent = identity.generate()
        host.initial_identity = self.agent[1]
        self.original = read_json(host.config)
        self.pi = {**self.original, "owner": self.owner[1], "harness": {"kind": "pi", "command": "/usr/local/bin/pi-acp"},
                   "provider": {"kind": "pi-managed"}}
        write_json(host.config, self.pi)
        self.enterContext(patch("buzz_server.runtime.check_system_tool"))
        self.enterContext(patch("buzz_server.runtime.node_version", return_value=(24, 24, 0)))
        self.enterContext(patch("buzz_server.pi.preflight"))
        self.vacant = self.enterContext(patch("buzz_server.move.check_target"))
        self.enterContext(patch("buzz_server.move.destination_id",
                                side_effect=lambda binding: recovery_record.code(binding.document())))
        self.enterContext(patch("buzz_server.iron_route.select", return_value=ROUTE))
        self.data = {"files": 3, "bytes": 211, "sessions": 1, "digest": "1a" * 32}
        self.inspect = self.enterContext(patch("buzz_server.recovery_data.inspect", side_effect=self.check))
        self.cmd = host.call
        self.config = ("--config", str(host.config))
        self.name = "assistant"
        self.events = host.store.root.parent / "events.json"
        self.invoke_id = "34" * 16
        self.other = None

    def check(self, commands, operation, attempt, key, **kwargs):
        self.assertEqual(key, self.agent[1])
        if operation == "backup":
            self.assertFalse(self.host.model.active or self.host.model.enabled or self.host.model.loaded)
        if operation in {"rehearse", "restore"}:
            self.assertFalse(self.host.model and self.host.model.loaded)
            self.assertEqual(kwargs["expected"], self.data["digest"])
        if "config" in kwargs:
            self.assertEqual(kwargs["config"], {**self.pi, "prompt_file": "/user-prompt.txt"})
            self.assertEqual(kwargs["prompt"], self.host.prompt.read_text())
        return self.data.copy()

    def call(self, operation, *args, **kw):
        return self.cmd("recover", operation, self.name, *args, **kw)

    def switch(self):
        # Each side has its own namespace, state, deployed files, target and manager.
        host = self.host
        old = host.store, host.model, host.target_doc, host.deployment_files
        host.store, host.model, host.target_doc, host.deployment_files = (
            self.other or (Store(host.store.root.parent / "destination"), None, None, {}))
        host.bindings = Bindings(host.store)
        self.other = old

    def source(self, *, protected=False):
        self.host.create()
        for stage in self.host.upgrade_fixture():
            self.enterContext(stage)
        if protected:
            self.cmd("worker", "upgrade", self.name)
            self.cmd("prompt", "activate", self.name, "--file", str(self.host.prompt))
            self.cmd(*CONNECT)
            self.config += ("--approved-prompt", str(self.host.prompt))
        self.cmd("start", self.name)
        model = self.host.model
        effects = model.effects.copy()
        preview = self.call("preview", *self.config)
        self.assertEqual(model.effects, effects)
        self.assertTrue(model.active)
        self.assertEqual(preview["identity"], self.agent[1])
        return preview["approval"]

    def backup(self, **kw):
        approval = self.source(**kw)
        saved = self.call("backup", *self.config, "--approve", approval)
        self.assertEqual(saved["step"], "saved")
        self.assertFalse(self.host.model.loaded or self.host.model.active or self.host.model.enabled)
        for key in ("operator_backup", "receipt"):
            path = Path(saved[key])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn(self.agent[0], path.read_text())
            self.assertNotIn(ROUTE["proxy"], path.read_text())
        self.assertNotIn("SYNTHETIC-PRIVATE", Path(saved["receipt"]).read_text())
        self.assertEqual(self.call("status"), saved)
        self.assertIn(saved["check"], self.call("status", structured=False))
        for action in ("release", "start", "delete", "hold"):
            self.assertEqual(self.cmd(action, self.name, success=False)["code"], "recovery_active")
        self.switch()
        self.dest = ("--account", "fixture", "--backup", saved["operator_backup"])
        self.saved = saved
        return saved

    def rehearse(self, **kw):
        saved = self.backup(**kw)
        result = self.call("rehearse", *self.dest, "--check", saved["check"])
        self.assertIsNone(self.host.model)
        self.assertFalse(self.host.bindings.path(self.name).exists())
        self.restore_args = (*self.dest, "--approve", result["approval"])

    def restored(self, *, protected=False):
        self.rehearse(protected=protected)
        if protected:
            self.assertEqual(self.call("restore", *self.restore_args, success=False)["code"], "iron_required")
            self.assertFalse(self.host.bindings.path(self.name).exists())
            self.restore_args += (*CONNECT[3:], "--iron-authorized")
        result = self.call("restore", *self.restore_args)
        self.assertEqual(result["step"], "restored")
        self.assertEqual(result["identity"], self.agent[1])
        self.assertFalse(self.host.model.enabled or self.host.model.active)
        self.assertEqual(self.host.target_doc["desired"], "stopped")
        self.assertEqual(self.cmd("start", self.name, success=False)["code"], "recovery_active")
        self.assertEqual(self.cmd("configure", self.name, *self.config[:2], success=False)["code"], "recovery_active")
        self.assertEqual(self.cmd("worker", "rollback", self.name, success=False)["code"], "recovery_active")
        self.host.model.overrides["InvocationID"] = self.invoke_id

    def begin(self, *, rollback=False, success=True):
        flag = "--destination-excluded" if rollback else "--source-excluded"
        return self.call("start", flag, "--access-ready", success=success)

    def signed(self, trial):
        from time import time
        now = int(time())
        request = profile.signed_event(*self.owner, 9, "Check " + trial["challenge"],
                                       [["h", "channel"], ["p", self.agent[1]]], now)
        reply = profile.signed_event(*self.agent, 9, trial["challenge"],
                                     [["h", "channel"], ["e", request["id"], "", "reply"]], now)
        write_json(self.events, [request, reply])
        return reply["id"]

    def finish(self, **kw):
        return self.call("finish", "--events", str(self.events), **kw)

    def test_restore_requires_fence_and_same_invocation_signed_reply_before_autostart(self):
        self.restored()
        self.call("start", "--source-excluded", success=False)
        self.begin(rollback=True, success=False)
        self.assertNotIn("start", self.host.model.effects)
        trial = self.begin()
        self.assertEqual(trial["step"], "trial")
        self.assertTrue(self.host.model.active)
        self.assertFalse(self.host.model.enabled)
        self.assertIn(trial["challenge"], self.call("status", structured=False))
        self.assertEqual(self.finish(success=False)["code"], "recovery_reply")
        expected = self.signed(trial)
        self.host.model.overrides["InvocationID"] = "bc" * 16
        self.finish(success=False)
        self.assertFalse(self.host.model.enabled)
        self.host.model.overrides["InvocationID"] = self.invoke_id
        self.assertEqual(self.finish()["reply_event"], expected)
        self.assertTrue(self.host.model.enabled and self.host.model.active)
        self.assertEqual(self.cmd("status", self.name)["diagnostics"]["reply"]["outcome"], "operator_confirmed")
        self.assertEqual(self.call("resume")["step"], "complete")
        self.cmd("stop", self.name)
        self.cmd("start", self.name)

    def test_stop_interrupted_after_removal_preserves_source_and_recovers_in_place(self):
        approval = self.source()
        model = self.host.model
        model.fail = "reload"
        self.call("backup", *self.config, "--approve", approval, success=False)
        self.assertEqual(self.call("status")["step"], "holding")
        self.cmd("start", self.name, success=False)
        self.assertNotIn("backup", [c.args[1] for c in self.inspect.call_args_list])
        model.fail = None
        self.assertEqual(self.call("resume")["step"], "saved")
        self.assertEqual(model.effects.count("unlink-unit"), 1)
        self.assertEqual(self.call("return", "--never-transferred")["step"], "returned")
        self.assertFalse(model.active or model.enabled)
        self.assertEqual(self.cmd("start", self.name)["identity"], self.agent[1])

    def test_preview_refuses_mismatched_bridge_options_before_inspection(self):
        self.source()
        self.inspect.reset_mock()
        for change in ({"session_policy": "thread"}, {"memory_enabled": False}):
            with self.subTest(change=change):
                write_json(self.host.config, {**self.pi, **change})
                error = self.call("preview", *self.config, success=False)
                self.assertEqual(error["code"], "recovery_refused")
                self.inspect.assert_not_called()
                self.assertTrue(self.host.model.active)

    def test_changed_plan_stays_live_and_wrong_backup_never_reserves(self):
        approval = self.source()
        self.data["bytes"] += 4
        self.call("backup", *self.config, "--approve", approval, success=False)
        self.assertTrue(self.host.model.active)
        self.assertFalse(recovery_record.current_path(self.host.store, self.name).exists())
        write_json(self.host.config, self.original)
        self.call("preview", *self.config, success=False)
        self.assertTrue(self.host.model.active)

    def test_setup_stage_after_rehearsal_prevents_a_competing_restore_receipt(self):
        self.rehearse()
        stage = self.host.bindings.root / (self.name + ".setup-stage")
        write_json(stage, {"fixture": True})
        self.vacant.reset_mock()
        self.assertEqual(self.call("restore", *self.restore_args, success=False)["code"], "already_exists")
        self.vacant.assert_not_called()
        self.assertFalse(recovery_record.current_path(self.host.store, self.name).parent.exists())
        self.assertFalse(self.host.bindings.path(self.name).exists())
        self.assertEqual(read_json(stage), {"fixture": True})

    def test_modified_operator_config_or_destination_is_refused_before_mutation(self):
        saved = self.backup()
        check = ("--check", saved["check"])
        self.call("rehearse", *self.dest, "--check", "bad", success=False)
        approved = self.call("rehearse", *self.dest, *check)["approval"]
        backup = Path(saved["operator_backup"])
        value = read_json(backup)
        value["config"]["profile"]["name"] = "different"
        write_json(backup, value)
        self.call("restore", *self.dest, "--approve", approved, success=False)
        value["config"] = self.original
        write_json(backup, value)
        self.call("rehearse", *self.dest, *check, success=False)
        self.assertFalse(self.host.bindings.path(self.name).exists())

    def test_interrupted_iron_restore_and_rollback_never_install_a_direct_worker(self):
        self.rehearse(protected=True)
        route = {**ROUTE, "proxy": "http://10.0.0.8:8080"}
        self.restore_args += (*CONNECT[3:], "--iron-authorized")
        original = recovery.deployment.install

        def interrupt(manager, *args, **kwargs):
            manager.supervisor.root_file(manager.commands.unit_path, exact=False, missing=True)
            self.host.model.fail = "publish"
            return original(manager, *args, **kwargs)

        with (patch.object(iron_route, "select", return_value=route),
              patch.object(recovery.deployment, "install", side_effect=interrupt)):
            self.call("restore", *self.restore_args, success=False)
        self.assertEqual(self.call("status")["step"], "installing")
        self.cmd("create", self.name, "--account", "fixture", *self.config[:2],
                 "--expect-identity", self.agent[1], success=False)
        self.assertFalse(self.host.model.loaded)
        self.host.model.fail = None
        self.assertEqual(self.call("resume")["step"], "restored")
        self.assertIn(iron_route.encode(route).encode(), self.host.model.loaded_definition)
        self.assertEqual([c.args[1] for c in self.inspect.call_args_list].count("restore"), 1)
        self.host.model.overrides["InvocationID"] = self.invoke_id
        trial = self.begin()
        self.signed(trial)
        self.assertEqual(self.finish(success=False)["code"], "iron_unverified")
        self.assertFalse(self.host.model.enabled)
        self.cmd("iron", "verify", self.name, "--confirm", trial["invocation"])
        self.assertEqual(self.finish()["step"], "complete")
        self.switch()
        self.call("rollback", "--proof", str(self.events), "--destination-excluded", success=False)
        self.assertFalse(self.host.model.loaded)
        self.switch()
        proof = self.call("exclude")["proof"]
        self.assertFalse(self.host.model.active or self.host.model.loaded or self.host.model.enabled)
        self.cmd("release", self.name, success=False)
        self.switch()
        args = ("--proof", proof, "--destination-excluded")
        self.assertEqual(self.call("rollback", *args)["step"], "rolled_back")
        self.assertFalse(self.host.model.active or self.host.model.enabled)
        self.assertIn(iron_route.encode(ROUTE).encode(), self.host.model.loaded_definition)
        self.assertIn(b"LoadCredential=prompt:", self.host.model.loaded_definition)
        self.cmd("start", self.name, success=False)
        self.host.model.overrides["InvocationID"] = "bc" * 16
        trial = self.begin(rollback=True)
        self.signed(trial)
        self.assertEqual(self.finish(success=False)["code"], "iron_unverified")
        self.cmd("iron", "verify", self.name, "--confirm", trial["invocation"])
        self.assertEqual(self.finish()["step"], "complete")

    def test_lost_start_ack_does_not_replay_and_enable_retry_rechecks_start(self):
        self.restored()
        model = self.host.model
        real = model.control

        def lose_ack(operation):
            real(operation)
            if operation in {"start", "enable"}:
                raise Error("timeout", "Synthetic interruption.")

        with patch.object(model, "control", side_effect=lose_ack):
            self.begin(success=False)
            self.assertEqual(self.call("status")["step"], "starting")
            self.begin(success=False)
            trial = self.call("resume")
            self.assertEqual(trial["step"], "trial")
            self.signed(trial)
            self.finish(success=False)
            self.assertEqual(self.call("status")["step"], "enabling")
            self.assertEqual(self.call("resume")["step"], "complete")
        self.assertEqual((model.effects.count("start"), model.effects.count("enable")), (1, 1))

    def test_missing_journal_cannot_release_or_start_a_restored_agent(self):
        self.restored()
        recovery_record.current_path(self.host.store, self.name).unlink()
        self.cmd("start", self.name, success=False)
        self.cmd("configure", self.name, *self.config, success=False)
        self.assertNotIn("start", self.host.model.effects)

    def test_interrupted_attempt_pointer_reuses_only_prepared_restore(self):
        self.rehearse()
        current = recovery_record.current_path(self.host.store, self.name)

        def interrupt(path, value):
            if path == current:
                raise OSError()
            write_json(path, value)

        with patch.object(recovery_record, "write_json", side_effect=interrupt):
            self.call("restore", *self.restore_args, success=False)
        self.assertFalse(current.exists() or self.host.bindings.path(self.name).exists())
        self.assertEqual(self.call("restore", *self.restore_args)["step"], "restored")

    def test_trial_changes_require_review_and_new_start_before_a_new_code(self):
        self.restored()
        original = self.begin()
        self.cmd("stop", self.name)
        self.assertIn("recover start", self.call("status")["next"])
        self.data["sessions"] += 1
        error = self.begin(success=False)
        self.assertIn("--accept-trial-state", error["message"])
        code = error["message"].split()[-1].rstrip(".")
        self.assertFalse(self.host.model.active or self.host.model.enabled)
        args = ("--source-excluded", "--access-ready", "--accept-trial-state", code)
        again = self.call("start", *args)
        self.assertNotEqual(again["challenge"], original["challenge"])
        self.signed(original)
        self.finish(success=False)

    def test_normalized_owner_only_and_destination_check(self):
        result = self.call("check", "--account", "fixture")
        self.vacant.assert_called_once()
        self.assertTrue(result["vacant"])
        self.assertFalse(result["reserved"] or self.host.bindings.path(self.name).exists())
        write_json(self.host.config, {**self.pi, "sender_policy": {"mode": "owner-only", "allowlist": []}})
        self.source()

    def test_selected_senders_are_unchanged_during_recovery_trial(self):
        policy = {"mode": "selected", "allowlist": ["ef" * 32]}
        self.pi["sender_policy"] = policy
        write_json(self.host.config, self.pi)
        self.restored()
        trial = self.begin()
        expected = {"identity": self.agent[1], "owner": self.owner[1], "sender_policy": policy, "revision": 1}
        self.assertIn(("selection-check", expected), self.host.requests)
        self.assertIn(("desired", {**expected, "desired": "running"}), self.host.requests)
        self.assertNotIn(policy["allowlist"][0], str(trial))
        self.signed(trial)
        self.finish()
        summary = self.cmd("status", self.name)["configuration"]["sender_policy"]
        self.assertEqual(summary, {"mode": "selected", "allowlist_count": 1})

    def test_missing_status_keeps_state_absent_and_gives_first_step(self):
        self.host.store.root = self.host.store.root / "absent"
        message = self.call("status", success=False)
        self.assertEqual(message["code"], "recovery_missing")
        self.assertIn("recover --help", message["message"])
        self.assertFalse(self.host.store.root.exists())

    def test_retire_after_move_is_terminal_and_preserves_a_safe_delete_path(self):
        self.restored()
        self.signed(self.begin())
        proof = Path(self.finish()["proof"])
        self.assertEqual(proof.stat().st_mode & 0o777, 0o600)
        self.switch()
        model = self.host.model
        before = model.effects.copy()
        args = ("--proof", str(proof), "--confirm-complete")
        valid = read_json(proof)
        for wrong in ({"version": True}, {"role": "source"}, {"attempt": "11" * 16}, {"backup": "33" * 32}, {"reply": None}):
            write_json(proof, {**valid, **wrong})
            self.call("retire", *args, success=False)
            self.assertEqual(self.call("status")["step"], "saved")
        write_json(proof, valid)
        model.files[model.unit_path] = b"foreign"
        self.call("retire", *args, success=False)
        model.files.clear()
        retired = self.call("retire", *args)
        self.assertEqual(retired["step"], "retired")
        self.assertTrue(self.cmd("status", self.name)["retired"])
        self.assertEqual(self.cmd("fleet", "--attention")["agents"], [])
        self.assertNotIn("buzz-server release", self.cmd("fleet", self.name, structured=False))
        self.assertIn("Retired", self.cmd("status", self.name, structured=False))
        self.assertFalse(model.enabled or model.loaded or model.active)
        for action in ("hold", "release", "start", "stop"):
            self.assertEqual(self.cmd(action, self.name, success=False)["code"], "agent_retired")
        self.call("return", "--never-transferred", success=False)
        self.call("rollback", "--proof", str(proof), "--destination-excluded", success=False)
        self.assertEqual(self.call("resume")["step"], "retired")
        self.assertEqual(model.effects, before)
        self.assertTrue(self.cmd("delete", self.name)["data_retained"])
        self.cmd("start", self.name, success=False)
        self.cmd("release", self.name, success=False)
        self.assertFalse(model.enabled or model.loaded or model.active)

    def test_retire_excluded_destination_after_rollback_recovers_lost_ack(self):
        self.restored()
        proof = self.call("exclude")["proof"]
        self.switch()
        self.call("rollback", "--proof", proof, "--destination-excluded")
        self.host.model.overrides["InvocationID"] = "bc" * 16
        self.signed(self.begin(rollback=True))
        complete = self.finish()["proof"]
        self.switch()
        mark = recovery_record.Receipt.mark

        def lose_ack(receipt, step, **options):
            if step == "retired":
                raise OSError()
            mark(receipt, step, **options)

        with patch.object(recovery_record.Receipt, "mark", lose_ack):
            self.call("retire", "--proof", complete, "--confirm-complete", success=False)
        self.cmd("release", self.name, success=False)
        self.assertEqual(self.call("status")["step"], "retiring")
        self.assertEqual(self.call("resume")["step"], "retired")
        self.cmd("start", self.name, success=False)
        self.assertFalse(self.host.model.loaded or self.host.model.active)

    def test_recovery_advice_and_terminal_receipt_survive_upgrade(self):
        self.restored()
        self.assertIn("recover status", self.cmd("fleet", self.name, structured=False))
        self.assertIn("recover status", self.cmd("status", self.name, structured=False))
        trial = self.begin()
        self.signed(trial)
        self.finish()
        with patch.object(recovery_record, "__version__", "9.9.9"):
            self.assertEqual(self.call("status")["step"], "complete")
            self.cmd("stop", self.name)
            self.cmd("start", self.name)
            self.call("preview", *self.config)
        self.cmd("configure", self.name, *self.config)
        self.host.model.fail = "reload"
        self.call("exclude", success=False)
        self.host.model.fail = None
        self.assertEqual(self.call("resume")["step"], "excluded")
        advice = self.cmd("fleet", self.name, structured=False)
        self.assertNotIn("buzz-server release", advice)
        self.assertIn("recover status", advice)
