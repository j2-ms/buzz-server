"""Journal, authority and byte evidence using the synthetic dedicated manager."""
from pathlib import Path
import unittest
from unittest.mock import patch

from buzz_server import charter_deployment as deployment, iron_route
from buzz_server.account_lifecycle import manifest_path
from buzz_server.errors import Error
from buzz_server.storage import read_json, write_json
import test_account_cli
from test_iron import CONNECT, ROUTE


TEXT = "SYNTHETIC-PRIVATE shared rule\n\nlocal exception\n"
REVISION = "a5" * 16


class CharterDeploymentTests(unittest.TestCase):
    def setUp(self):
        self.host = host = test_account_cli.DedicatedCliTests()
        self.addCleanup(host.doCleanups)
        host.setUp()
        self.store = host.store
        self.call = host.call

    def prepare(self, *, running=True, protected=False, previous=False):
        if protected:
            write_json(self.host.config, {**read_json(self.host.config),
                       "harness": {"kind": "pi", "command": "/usr/local/bin/pi-acp"},
                       "provider": {"kind": "pi-managed"}})
            self.enterContext(patch("buzz_server.runtime.check_system_tool"))
            self.enterContext(patch("buzz_server.runtime.node_version", return_value=(24, 24, 0)))
            self.enterContext(patch("buzz_server.iron_route.select", return_value=ROUTE))
        self.host.create()
        with self.assertRaisesRegex(Error, "worker upgrade"):
            deployment.snapshot(self.store, "assistant")
        model = self.model = self.host.model
        original = model.control
        self.starts = 0

        def control(action):
            original(action)
            if action == "start":
                self.starts += 1
                model.overrides["InvocationID"] = f"{self.starts:032x}"

        model.control = control
        packages, stage = self.host.upgrade_fixture()
        with packages, stage:
            self.call("worker", "upgrade", "assistant")
        if protected:
            self.call(*CONNECT)
        if previous:
            self.call("prompt", "activate", "assistant", "--file", str(self.host.prompt))
        if running:
            self.call("start", "assistant")
        self.model.effects.clear()
        self.host.run.reset_mock()
        self.before = deployment.snapshot(self.store, "assistant")
        self.assertTrue(deployment.valid(self.before))
        self.assertTrue(self.host.run.call_args_list)
        for call in self.host.run.call_args_list:
            self.assertEqual(call.args[0][0], "/usr/bin/systemctl")

    def test_oversized_prompt_preserves_charter_error(self):
        self.prepare(previous=True)
        path = next(p for p in self.host.deployment_files if p.name == "prompt")
        self.host.deployment_files[path] = b"x" * 65537
        with self.assertRaises(Error) as failure:
            deployment.snapshot(self.store, "assistant")
        self.assertEqual(failure.exception.code, "charter_target")

    def switch(self, operation=deployment.apply):
        with self.store.lock():
            return operation(self.store, self.before, TEXT, REVISION)

    def test_disabled_switch_and_offline_clear_never_start_or_change_agent(self):
        self.prepare(running=False)
        self.assertEqual(self.switch(deployment.rollback), self.before)
        self.assertEqual(self.model.effects, [])
        after = self.switch()
        self.assertEqual(after["identity"], self.before["identity"])
        self.assertEqual(after["prompt"], REVISION)
        self.assertTrue(after["charter"])
        self.assertIsNone(after["invocation"])
        self.assertEqual(self.switch(deployment.verify), after)
        restored = self.switch(deployment.rollback)
        self.assertTrue(deployment.reverted(self.before, restored, REVISION))
        self.assertIsNone(restored["prompt"])
        self.assertFalse(restored["charter"])
        self.assertNotIn(b"LoadCredential=", self.model.loaded_definition)
        self.assertFalse(self.model.enabled or self.model.active)
        self.assertNotIn("start", self.model.effects)
        self.assertNotIn("enable", self.model.effects)
        self.assertNotIn(TEXT, str(self.host.requests))

    def test_running_switch_and_rollback_keep_prior_snapshot_iron_and_fresh_invocations(self):
        self.prepare(previous=True, protected=True)
        prior_unit = self.model.loaded_definition
        self.host.prompt.unlink()
        self.host.config.unlink()
        after = self.switch()
        self.assertTrue(deployment.selected(self.before, after, REVISION))
        self.assertTrue(after["protected"])
        self.assertIn(iron_route.encode(ROUTE).encode(), self.model.loaded_definition)
        self.assertNotEqual(after["invocation"], self.before["invocation"])
        self.assertEqual(self.switch(), after)
        self.assertEqual(self.starts, 2)
        restored = self.switch(deployment.rollback)
        self.assertEqual(restored["prompt"], self.before["prompt"])
        self.assertEqual(restored["credential"], self.before["credential"])
        self.assertEqual(self.model.loaded_definition, prior_unit)
        self.assertTrue(self.model.active and self.model.enabled)
        self.assertEqual(self.switch(deployment.rollback), restored)
        self.assertEqual(self.starts, 3)

    def test_verification_after_operator_start_does_not_grant_restart_authority(self):
        self.prepare(running=False)
        self.switch()
        self.call("start", "assistant")
        with self.store.lock():
            current = deployment.verify(self.store, self.before, TEXT, REVISION, running=True)
        self.assertEqual(current["desired"], "running")
        self.assertEqual(self.call("status", "assistant")["deployment"]["charter_plan"], REVISION[:20])
        with self.assertRaises(Error):
            self.switch(deployment.rollback)
        self.call("stop", "assistant")
        self.assertEqual(self.switch(deployment.rollback)["desired"], "stopped")
        self.assertEqual(self.starts, 1)

    def test_late_approval_withdrawal_leaves_no_unit_effect_or_pending_switch(self):
        self.prepare()

        def withdrawn():
            raise Error("withdrawn", "Synthetic withdrawal")

        with self.store.lock(), self.assertRaisesRegex(Error, "withdrawal"):
            deployment.apply(self.store, self.before, TEXT, REVISION, authorize=withdrawn)
        self.assertEqual(deployment.snapshot(self.store, "assistant"), self.before)
        self.assertEqual(self.switch(deployment.rollback), self.before)
        self.assertEqual(self.model.effects, [])

    def test_drift_or_uncertain_state_blocks_before_any_service_effect(self):
        self.prepare()
        for overrides in ({"InvocationID": ""}, {"InvocationID": "5a" * 16}, {"SubState": "auto-restart"},
                          {"UnitFileState": "disabled"}, {"NeedDaemonReload": "yes"}):
            with self.subTest(overrides=overrides), patch.dict(self.model.overrides, overrides), self.assertRaises(Error):
                self.switch()
        path = manifest_path(self.host.bindings, "assistant")
        doc = read_json(path)
        for change in ({"revision": 3}, {"identity": "ff" * 32}, {"sender_policy_pending": True},
                       {"sender_policy": {"mode": "anyone", "allowlist": []}}):
            write_json(path, {**doc, **change})
            with self.subTest(change=change), self.assertRaises(Error):
                self.switch()
        write_json(path, doc)
        with patch("buzz_server.recovery_record.pending", return_value=True), self.assertRaises(Error):
            self.switch()
        self.assertEqual(self.model.effects, [])
        self.call("hold", "assistant")
        with self.assertRaises(Error):
            self.switch()

    def test_recheck_exact_bytes_and_fallback_before_rollback(self):
        self.prepare()
        self.switch()
        self.model.effects.clear()
        path = Path(next(line.split(":", 1)[1] for line in self.model.loaded_definition.decode().splitlines()
                         if line.startswith("LoadCredential=prompt:")))
        self.host.deployment_files[path] = b"other"
        with self.assertRaisesRegex(Error, "credential"):
            self.switch(deployment.verify)
        self.host.deployment_files[path] = TEXT.encode()
        self.host.target_digest = "00" * 32
        with self.assertRaisesRegex(Error, "fallback"):
            self.switch(deployment.rollback)
        self.assertEqual(self.model.effects, [])

    def test_interrupted_switch_cannot_bypass_approval_or_start_twice(self):
        self.prepare()
        self.model.fail = "reload"
        with self.assertRaises(Error):
            self.switch()
        self.model.fail = None
        refused = self.call("prompt", "activate", "assistant", "--file", str(self.host.prompt), success=False)
        self.assertEqual(refused["code"], "deployment_incomplete")
        with self.assertRaises(Error):
            deployment.apply(self.store, self.before, TEXT, "bd" * 16)
        with self.assertRaises(Error):
            deployment.apply(self.store, self.before, "different", REVISION)
        self.assertEqual(self.starts, 1)
        control = self.model.control

        def lose_ack(action):
            control(action)
            if action == "start":
                raise KeyboardInterrupt

        with patch.object(self.model, "control", side_effect=lose_ack), self.assertRaises(KeyboardInterrupt):
            self.switch()
        self.assertEqual(self.starts, 2)
        self.assertTrue(deployment.selected(self.before, self.switch(), REVISION))
        self.assertEqual(self.starts, 2)
        with patch.object(self.model, "control", side_effect=lose_ack), self.assertRaises(KeyboardInterrupt):
            self.switch(deployment.rollback)
        restored = self.switch(deployment.rollback)
        self.assertTrue(deployment.reverted(self.before, restored, REVISION))
        self.assertEqual(self.starts, 3)

    def test_cancel_partial_switch_keeps_agent_offline(self):
        self.prepare()
        self.model.fail = "replace"
        with self.assertRaises(Error):
            self.switch()
        self.model.fail = None
        restored = self.switch(deployment.rollback)
        self.assertEqual(restored["desired"], "stopped")
        self.assertEqual(restored["prompt"], self.before["prompt"])
        self.assertEqual(self.starts, 1)
        self.assertNotIn(self.model.stage_path, self.model.files)

    def test_resume_between_disable_and_stop_rechecks_the_original_invocation(self):
        self.prepare()
        self.model.fail = "stop"
        with self.assertRaises(Error):
            self.switch()
        self.model.fail = None
        self.assertTrue(self.model.active)
        self.assertFalse(self.model.enabled)
        with patch.dict(self.model.overrides, {"InvocationID": "d5" * 16}), self.assertRaises(Error):
            self.switch()
        self.assertEqual(self.starts, 1)
        self.assertTrue(deployment.selected(self.before, self.switch(), REVISION))
        self.assertEqual(self.model.effects.count("disable"), 1)
        self.assertEqual(self.starts, 2)

    def test_deliberate_stop_does_not_authorize_restart(self):
        self.prepare()
        self.switch()
        self.call("stop", "assistant")
        self.model.effects.clear()
        with self.assertRaises(Error):
            self.switch()
        self.assertEqual(self.switch(deployment.rollback)["desired"], "stopped")
        self.assertNotIn("start", self.model.effects)
        self.assertFalse(self.model.enabled)

    def test_failed_startup_can_restore_original_selection(self):
        self.prepare()
        control = self.model.control

        def fail(action):
            control(action)
            if action == "start":
                self.model.overrides.update(ActiveState="failed", MainPID="0", ExecMainCode="1", ExecMainStatus="76")

        with patch.object(self.model, "control", side_effect=fail), self.assertRaises(Error):
            self.switch()
        with self.assertRaises(Error):
            deployment.snapshot(self.store, "assistant")
        selected, state = deployment.selection(self.store, "assistant", REVISION)
        self.assertEqual((selected["prompt"], state), (REVISION, "failed"))
        control = self.model.control

        def recover(action):
            if action == "stop":
                self.model.overrides.clear()
            control(action)

        with patch.object(self.model, "control", side_effect=recover):
            restored = self.switch(deployment.rollback)
        self.assertEqual(restored["desired"], "running")
        self.assertIsNone(restored["prompt"])
        self.assertTrue(self.model.active and self.model.enabled)
