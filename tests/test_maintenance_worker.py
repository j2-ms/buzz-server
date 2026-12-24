"""Synthetic, serial worker switches over the dedicated CLI fixture."""
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from buzz_server import account_deployment, dependencies, iron_route, maintenance_worker as worker, worker_payload
from buzz_server.account_lifecycle import manifest_path
from buzz_server.errors import Error
from buzz_server.storage import read_json, write_json
import test_account_cli
from test_iron import CONNECT, ROUTE


PLAN = "ab" * 10
AGENT = "assistant"


class WorkerMaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.host = host = test_account_cli.DedicatedCliTests()
        self.addCleanup(host.doCleanups)
        host.setUp()
        self.store = host.store
        self.call = host.call
        self.addCleanup(worker._verified_file.cache_clear)

    def prepare(self, *, protected=False, running=True):
        host = self.host
        if protected:
            write_json(host.config, {**read_json(host.config), "harness": {"kind": "pi", "command": "/usr/local/bin/pi-acp"},
                       "provider": {"kind": "pi-managed"}})
            self.enterContext(patch("buzz_server.runtime.check_system_tool"))
            self.enterContext(patch("buzz_server.runtime.node_version", return_value=(24, 24, 0)))
            self.enterContext(patch.object(iron_route, "select", return_value=ROUTE))
            self.enterContext(patch.object(iron_route, "trust", return_value=(None, ROUTE["sha256"])))
            self.runtime = self.enterContext(patch.object(iron_route, "require_runtime"))
            self.enterContext(patch.object(iron_route, "probe", side_effect=AssertionError("No network")))
        host.create()
        with self.assertRaisesRegex(Error, "worker upgrade"):
            worker.snapshot(self.store, AGENT)
        self.model = host.model
        self.starts = 0
        original = self.model.control

        def control(action):
            original(action)
            if action == "start":
                self.starts += 1
                self.model.overrides["InvocationID"] = f"{self.starts:032x}"

        self.model.control = control
        packages, stage = host.upgrade_fixture()
        self.enterContext(packages)
        self.stage = self.enterContext(stage)
        for package in dependencies.PACKAGES:
            names = ("goose",) if package["name"] == "goose" else ("buzz", "buzz-acp")
            package["members"] = {name: (name, len(name)) for name in names}
            package["member_sha256"] = {name: sha256(name.encode()).hexdigest() for name in names}
        self.enterContext(patch.object(worker, "file_digest",
                          side_effect=lambda path, limit: sha256(host.deployment_files[path]).hexdigest()))
        with patch.object(account_deployment, "__version__", "0.9.0"), patch.object(worker_payload, "build", return_value=b"old"):
            self.call("worker", "upgrade", AGENT)
        self.call("prompt", "activate", AGENT, "--file", str(host.prompt))
        if protected:
            self.call(*CONNECT)
        if running:
            self.call("start", AGENT)
        self.stage.reset_mock()
        self.model.effects.clear()
        host.run.reset_mock()
        self.before = worker.snapshot(self.store, AGENT)
        self.assertTrue(worker.valid(self.before))
        self.assertTrue(host.run.call_args_list)
        for call in host.run.call_args_list:
            self.assertEqual(call.args[0][0], "/usr/bin/systemctl")
        self.enterContext(patch.object(worker_payload, "build", return_value=b"new"))
        self.approved = worker.candidate()
        self.assertTrue(worker.upgradeable(self.before, self.approved))

    def switch(self, action=worker.apply, **kwargs):
        with self.store.lock():
            return action(self.store, self.before, self.approved, PLAN, **kwargs)

    def later_cli(self):
        pins = tuple({**package, "version": "v9.9.9", "sha256": "01" * 32,
                      "member_sha256": {name: "02" * 32 for name in package["member_sha256"]}}
                     for package in dependencies.PACKAGES)
        self.enterContext(patch.object(dependencies, "PACKAGES", pins))
        self.stage.side_effect = AssertionError("No staging during rollback")
        worker._verified_file.cache_clear()

    def test_exact_member_reader_limits_size_and_refuses_symlinks(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = folder / "member"
        path.write_bytes(b"synthetic")
        self.assertEqual(worker.file_digest(path, 9), sha256(b"synthetic").hexdigest())
        with self.assertRaises(Error):
            worker.file_digest(path, 8)
        link = folder / "link"
        link.symlink_to(path)
        with self.assertRaises(OSError):
            worker.file_digest(link, 9)

    def test_upgrade_and_offline_rollback_preserve_route_prompt_and_account(self):
        self.prepare(protected=True)
        original = self.model.loaded_definition
        self.assertTrue(self.before["route"])
        self.call("iron", "verify", AGENT, "--confirm", self.before["invocation"])
        self.assertTrue(worker.iron_verified(self.store, AGENT, self.before["invocation"]))
        after = self.switch()
        self.assertTrue(worker.selected(self.before, after, self.approved, PLAN))
        self.assertFalse(worker.selected(self.before, after, self.approved, "ff" * 10))
        self.assertTrue(worker.current(after, self.approved))
        self.assertEqual(after["retained"], self.before["bundle"])
        self.assertEqual(self.switch(worker.verify), after)
        self.assertEqual(self.switch(), after)
        self.assertEqual(self.starts, 2)
        self.assertFalse(worker.iron_verified(self.store, AGENT, self.before["invocation"]))
        self.assertFalse(worker.iron_verified(self.store, AGENT, after["invocation"]))
        self.assertIn(iron_route.encode(ROUTE).encode(), self.model.loaded_definition)
        self.assertEqual(after["credential"], self.before["credential"])
        self.runtime.assert_called()
        self.stage.side_effect = AssertionError("No staging during rollback")
        with patch.object(worker_payload, "build", side_effect=AssertionError("No rebuild")):
            restored = self.switch(worker.rollback)
            self.assertEqual(self.switch(worker.rollback), restored)
        self.assertTrue(worker.reverted(self.before, restored, self.approved, PLAN))
        self.assertEqual(restored["worker"], self.before["worker"])
        self.assertEqual(self.model.loaded_definition, original)
        self.assertEqual(self.starts, 3)
        self.assertTrue(self.model.active and self.model.enabled)
        self.assertFalse(worker.iron_verified(self.store, AGENT, restored["invocation"]))

    def test_deliberately_stopped_worker_never_starts(self):
        self.prepare(running=False)
        self.assertEqual(self.switch(worker.rollback), self.before)
        self.assertIsNone(self.switch()["invocation"])
        self.assertEqual(self.switch(worker.rollback)["desired"], "stopped")
        self.assertFalse({"start", "enable", "disable", "stop"}.intersection(self.model.effects))

    def test_later_cli_uses_frozen_tools_only_for_rollback_and_restored_status(self):
        self.prepare(protected=True)
        after = self.switch()
        self.call("iron", "verify", AGENT, "--confirm", after["invocation"])
        self.later_cli()
        with self.assertRaises(Error):
            worker.snapshot(self.store, AGENT)
        with self.assertRaises(Error):
            self.switch(worker.verify)
        with self.assertRaises(Error):
            self.switch()
        with patch.object(worker_payload, "build", side_effect=AssertionError("No rebuild")):
            restored = self.switch(worker.rollback)
            self.assertEqual(restored["worker"], self.before["worker"])
            self.assertEqual(self.switch(worker.verify, restored=True), restored)
            self.assertEqual(worker.snapshot(self.store, AGENT, frozen=self.before), restored)
            pin, state = worker.selection(self.store, AGENT, PLAN, frozen=self.before)
            self.assertEqual((pin["bundle"], state), (self.before["bundle"], "active"))
            for token in (after["invocation"], restored["invocation"]):
                self.assertFalse(worker.iron_verified(self.store, AGENT, token, frozen=self.before))
            self.call("iron", "verify", AGENT, "--confirm", restored["invocation"])
            self.assertTrue(worker.iron_verified(self.store, AGENT, restored["invocation"], frozen=self.before))
            with patch.dict(self.model.overrides, {"InvocationID": "cd" * 16}):
                self.assertFalse(worker.iron_verified(self.store, AGENT, restored["invocation"], frozen=self.before))

    def test_later_cli_still_checks_every_file_in_both_slots_before_downtime(self):
        self.prepare()
        self.switch()
        self.later_cli()
        self.model.effects.clear()
        files = self.host.deployment_files
        for path, data in list(files.items()):
            if path.name == "prompt":
                continue
            damaged = b"x" * max(1, len(data))
            with self.subTest(path=path), patch.dict(files, {path: damaged}), self.assertRaises(Error):
                self.switch(worker.rollback)
        with patch.dict(self.before, {"bundle": "ef" * 32}), self.assertRaises(Error):
            self.switch(worker.rollback)
        self.assertEqual(self.model.effects, [])

    def test_later_cli_cancels_an_interrupted_candidate_without_restarting(self):
        self.prepare()
        self.model.fail = "reload"
        with self.assertRaises(Error):
            self.switch()
        self.model.fail = None
        self.later_cli()
        restored = self.switch(worker.rollback)
        self.assertEqual(restored["worker"], self.before["worker"])
        self.assertEqual(restored["desired"], "stopped")
        self.assertEqual(self.starts, 1)

    def test_explicit_stop_withdraws_restart_authority(self):
        self.prepare()
        self.switch()
        self.call("stop", AGENT)
        self.model.effects.clear()
        with self.assertRaises(Error):
            self.switch()
        self.assertEqual(self.switch(worker.rollback)["desired"], "stopped")
        self.assertNotIn("start", self.model.effects)

    def test_protected_offline_restore_after_deliberate_stop_never_contacts_gateway(self):
        self.prepare(protected=True)
        self.switch()
        self.call("stop", AGENT)
        self.model.effects.clear()
        current = self.switch(worker.rollback)
        self.assertEqual(current["desired"], "stopped")
        self.assertIsNone(current["invocation"])
        self.assertEqual(self.switch(worker.verify, restored=True), current)
        self.assertIn(iron_route.encode(ROUTE).encode(), self.model.loaded_definition)
        self.assertFalse({"start", "enable"}.intersection(self.model.effects))

    def test_unsupported_or_changed_candidate_and_late_withdrawal_block_before_downtime(self):
        self.prepare()
        self.assertFalse(worker.upgradeable(self.before, {**self.approved, "version": "0.8.9"}))
        self.assertTrue(worker.upgradeable(self.before, {**self.approved, "version": "0.9.0"}))
        with patch.object(worker_payload, "build", return_value=b"different"), self.assertRaises(Error):
            self.switch()
        with patch.object(worker_payload, "build", side_effect=[b"new", b"different"]), self.assertRaises(Error):
            self.switch()
        self.stage.assert_not_called()
        with patch.dict(self.model.overrides, {"SubState": "auto-restart"}), self.assertRaises(Error):
            self.switch()
        with patch.dict(self.model.overrides, {"InvocationID": "cd" * 16}), self.assertRaises(Error):
            self.switch()

        def refuse():
            raise Error("withdrawn", "Synthetic withdrawal")

        with self.assertRaisesRegex(Error, "withdrawal"):
            self.switch(authorize=refuse)
        self.assertEqual(worker.snapshot(self.store, AGENT), self.before)
        self.assertEqual(self.model.effects, [])

    def test_preserve_and_recheck_the_actual_old_files(self):
        self.prepare()
        files = self.host.deployment_files
        for path, data in list(files.items()):
            if path.name == "prompt":
                continue
            with self.subTest(path=path), patch.dict(files, {path: b"x" * len(data) if data else b"x"}), self.assertRaises(Error):
                self.switch()
        self.assertEqual(self.model.effects, [])
        self.switch()
        prior = next(path for path in files if path.name == "worker.pyz" and files[path] == b"old")
        files[prior] = b"bad"
        self.model.effects.clear()
        with self.assertRaises(Error):
            self.switch(worker.rollback)
        self.assertEqual(self.model.effects, [])

    def test_older_worker_only_qualifies_with_default_bridge_options(self):
        self.prepare()
        path = self.host.bindings.root / (AGENT + account_deployment.SUFFIX)
        record = read_json(path)
        del record["active"]["worker"]["bridge_options_supported"]
        write_json(path, record)
        self.assertTrue(worker.valid(worker.snapshot(self.store, AGENT)))
        manifest = manifest_path(self.host.bindings, AGENT)
        doc = read_json(manifest)
        for change in ({"session_policy": "thread"}, {"memory_enabled": False}):
            write_json(manifest, {**doc, **change})
            with self.subTest(change=change), self.assertRaisesRegex(Error, "cannot preserve"):
                worker.snapshot(self.store, AGENT)
        self.assertEqual(self.model.effects, [])

    def test_unknown_archive_hash_and_config_or_route_drift_block(self):
        self.prepare(protected=True)
        path = self.host.bindings.root / (AGENT + account_deployment.SUFFIX)
        original = read_json(path)
        modified = read_json(path)
        modified["active"]["worker"]["tools"]["buzz"]["sha256"] = "ef" * 32
        write_json(path, modified)
        with self.assertRaises(Error):
            worker.snapshot(self.store, AGENT)
        write_json(path, original)
        with patch.object(iron_route, "trust", return_value=(None, "00" * 32)), self.assertRaises(Error):
            self.switch()
        manifest = manifest_path(self.host.bindings, AGENT)
        doc = read_json(manifest)
        for change in ({"identity": "ba" * 32}, {"owner_change_pending": True}, {"revision": 3}):
            write_json(manifest, {**doc, **change})
            with self.assertRaises(Error):
                self.switch()
        write_json(manifest, doc)
        self.assertEqual(self.model.effects, [])
        self.switch()
        self.host.target_digest = "31" * 32
        self.model.effects.clear()
        with self.assertRaises(Error):
            self.switch(worker.rollback)
        self.assertEqual(self.model.effects, [])

    def test_interrupted_reload_and_lost_start_acknowledgements_are_reconciled(self):
        self.prepare()
        self.model.fail = "reload"
        with self.assertRaises(Error):
            self.switch()
        self.model.fail = None
        self.assertEqual(self.call("worker", "upgrade", AGENT, success=False)["code"], "deployment_incomplete")
        with self.assertRaises(Error):
            worker.apply(self.store, self.before, self.approved, "ed" * 10)
        control = self.model.control

        def lose_ack(action):
            control(action)
            if action == "start":
                raise KeyboardInterrupt

        with patch.object(self.model, "control", side_effect=lose_ack), self.assertRaises(KeyboardInterrupt):
            self.switch()
        self.assertEqual(self.starts, 2)
        self.assertTrue(worker.selected(self.before, self.switch(), self.approved, PLAN))
        self.assertEqual(self.starts, 2)
        self.stage.assert_called_once()
        with patch.object(self.model, "control", side_effect=lose_ack), self.assertRaises(KeyboardInterrupt):
            self.switch(worker.rollback)
        self.assertTrue(worker.reverted(self.before, self.switch(worker.rollback), self.approved, PLAN))
        self.assertEqual(self.starts, 3)

    def test_failed_protected_startup_preserves_iron_for_rollback(self):
        self.prepare(protected=True)
        control = self.model.control

        def fail(action):
            control(action)
            if action == "start":
                self.model.overrides.update(ActiveState="failed", MainPID="0", ExecMainCode="1", ExecMainStatus="80")

        with patch.object(self.model, "control", side_effect=fail), self.assertRaisesRegex(Error, "maintain status"):
            self.switch()
        installed, state = worker.selection(self.store, AGENT, PLAN)
        self.assertEqual((installed["worker"]["sha256"], state), (self.approved["sha256"], "failed"))
        self.assertIn(iron_route.encode(ROUTE).encode(), self.model.loaded_definition)

        def recover(action):
            if action == "stop":
                self.model.overrides.clear()
            control(action)

        with patch.object(self.model, "control", side_effect=recover):
            restored = self.switch(worker.rollback)
        self.assertEqual(restored["route"], self.before["route"])
        self.assertEqual(restored["desired"], "running")
        self.assertIn(iron_route.encode(ROUTE).encode(), self.model.loaded_definition)
