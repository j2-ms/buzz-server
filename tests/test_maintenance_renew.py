"""Synthetic operator terminal, native screen and service managers."""
import sys
import unittest
from unittest.mock import patch

import test_charter_deployment
from test_fleet import ACTIVE, STOPPED
from buzz_server import cli, fleet, identity, maintenance_renew as renew
from buzz_server.account_commands import Commands
from buzz_server.account_lifecycle import manifest_path
from buzz_server.errors import Error
from buzz_server.storage import atomic, private_dir, read_json, write_json
from buzz_server.supervisor import Systemd


DUE = "2004-01-02T03:04:05Z"
LATER = "2099-01-01T00:00:00Z"


class RenewalTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_charter_deployment.CharterDeploymentTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.host = self.fixture.host
        self.store = self.host.store
        self.dates = self.store.root / "login-deadlines.json"
        write_json(self.dates, {"assistant": DUE, "future": LATER})
        self.enterContext(patch.object(sys.stdin, "isatty", return_value=True))

    def command(self, *args, **kwargs):
        with patch.object(cli.release, "before_command", side_effect=AssertionError("unexpected update")):
            return self.host.call("maintain", "renew", *args, **kwargs)

    def plan(self, **kwargs):
        self.fixture.prepare(**kwargs)
        self.host.requests.clear()
        plan = self.command("plan")
        self.assertEqual([row["id"] for row in plan["agents"]], ["assistant"])
        self.assertFalse(self.host.requests)
        self.assertFalse(self.host.model.effects)
        return plan["plan"]

    def local(self, ident="guest"):
        key, public = identity.generate()
        config = {**read_json(self.host.config), "provider": {"kind": "goose-managed"},
                  "harness": {"kind": "goose", "command": "/unused/goose"}}
        self.store.save({"version": 1, "id": ident, "identity": public, "config": config, "desired": "stopped", "revision": 1})
        atomic(self.store.directory(ident) / "identity.key", key.encode())
        supervisor = Systemd(self.store, private_dir(self.host.units))
        atomic(supervisor.unit_dir / supervisor.name(ident), supervisor.content(ident))
        self.user_state = self.enterContext(patch.object(Systemd, "inspect", return_value=STOPPED))
        self.setup = self.enterContext(patch.object(cli, "configure_harness", return_value={"setup_exited": True}))
        write_json(self.dates, {**read_json(self.dates), ident: DUE})

    def test_idle_terminal_and_explicit_sign_in_evidence(self):
        plan = self.plan()
        cmd = ("resume", plan, "assistant")
        error = self.command(*cmd, "--idle", success=False)
        self.assertEqual(error["code"], "interactive_required")
        with patch.object(sys.stdin, "isatty", return_value=False):
            self.command(*cmd, "--idle", structured=False, success=False)
        self.command(*cmd, structured=False, success=False)
        self.assertFalse(self.host.requests or self.host.model.effects)
        text = self.command(*cmd, "--idle", structured=False)
        self.assertIn("setup exited", text)
        self.assertIn("--verified", text)
        self.assertEqual(self.host.model.effects, ["disable", "stop"])
        self.assertEqual(read_json(self.dates)["assistant"], DUE)
        row, = self.command("status", plan)["agents"]
        self.assertEqual((row["step"], row["service"], row["access"]), ("exited", "stopped", "unknown"))
        self.assertTrue(row["restart_available"])
        self.command(*cmd, "--idle", structured=False, success=False)
        self.assertEqual(sum(k == "inference" for k, _ in self.host.requests), 1)
        confirm = ("confirm", plan, "assistant", "--verified", "--restart")
        self.command(*confirm, "--next", LATER, success=False)
        self.command(*confirm, "--idle", "--next", "1999-12-01", success=False)
        self.assertEqual(self.host.model.effects, ["disable", "stop"])
        done = self.command(*confirm, "--idle", "--next", LATER)
        self.assertEqual(done["agents"][0]["access"], "operator_confirmed")
        self.assertEqual(done["agents"][0]["service"], "running")
        self.assertEqual(self.host.model.effects, ["disable", "stop", "enable", "start"])
        self.assertEqual(read_json(self.dates), {"assistant": LATER, "future": LATER})
        self.assertEqual(self.command("status", plan, "--attention")["agents"], [])
        self.assertEqual(self.command("status", "--attention")["plans"], [])
        self.assertEqual(self.command("status")["plans"][0]["plan"], plan)
        folder = self.store.root / "rollouts" / "renew" / plan
        for path in folder.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn(b"SYNTHETIC", path.read_bytes())
            self.assertNotIn(str(self.host.prompt).encode(), path.read_bytes())

    def test_failed_wizard_never_replayed_and_only_one_agent_at_a_time(self):
        self.fixture.prepare()
        self.local()
        plan = self.command("plan")["plan"]
        with patch.object(renew._Dedicated, "setup", side_effect=KeyboardInterrupt()) as wizard:
            for _ in range(2):
                self.command("resume", plan, "assistant", "--idle", structured=False, success=False)
            wizard.assert_called_once()
        row = self.command("status", plan)["agents"][0]
        self.assertEqual((row["failure"], row["setup"], row["service"]), ("setup_failed", "unknown", "stopped"))
        self.command("resume", plan, "guest", structured=False, success=False)
        self.setup.assert_not_called()
        self.command("defer", plan, "assistant")
        self.command("resume", plan, "guest", structured=False)
        self.setup.assert_called_once()
        self.command("confirm", plan, "guest", "--verified", "--clear", "--restart", "--idle", success=False)
        self.command("confirm", plan, "guest", "--verified", "--clear")
        self.assertEqual(read_json(self.dates), {"assistant": DUE, "future": LATER})
        self.assertEqual(self.host.model.effects, ["disable", "stop"])
        self.command("resume", plan, "assistant", "--idle", structured=False, success=False)
        self.assertEqual([r["id"] for r in self.command("status", plan, "--attention")["agents"]], ["assistant"])

    def test_explicit_stop_after_setup_revokes_restart_but_allows_reminder_confirmation(self):
        plan = self.plan()
        self.command("resume", plan, "assistant", "--idle", structured=False)
        self.host.call("stop", "assistant")
        self.assertFalse(self.command("status", plan)["agents"][0]["restart_available"])
        confirm = ("confirm", plan, "assistant", "--verified", "--clear")
        self.command(*confirm, "--restart", "--idle", success=False)
        self.assertEqual(read_json(self.dates)["assistant"], DUE)
        self.command(*confirm)
        self.assertNotIn("start", self.host.model.effects)
        self.assertNotIn("assistant", read_json(self.dates))

    def test_preexisting_second_plan_cannot_reenter_a_stopped_sign_in(self):
        first = self.plan(running=False)
        second = self.command("plan")["plan"]
        self.assertFalse(renew.busy(self.store, "assistant"))
        self.command("resume", first, "assistant", structured=False)
        self.assertTrue(renew.busy(self.store, "assistant"))
        self.assertEqual(self.command("status", second)["agents"][0]["reason"], "active_attempt")
        self.command("resume", second, "assistant", structured=False, success=False)
        self.assertEqual(sum(k == "inference" for k, _ in self.host.requests), 1)
        self.command("defer", first, "assistant")
        self.assertFalse(renew.busy(self.store, "assistant"))
        atomic(renew._attempt(self.store, "assistant"), b"bad")
        self.assertTrue(renew.busy(self.store, "assistant"))
        self.command("resume", second, "assistant", structured=False, success=False)
        self.assertEqual(sum(k == "inference" for k, _ in self.host.requests), 1)

    def test_running_local_uses_existing_setup_and_checks_the_new_invocation(self):
        self.local()
        self.store.save({**self.store.load("guest"), "desired": "running"})
        ready = self.store.directory("guest") / "ready.json"
        write_json(ready, {"worker_pid": 23, "child_pid": 24, "revision": 1})
        self.user_state.return_value = ACTIVE
        plan = self.command("plan", "guest")["plan"]

        def stop(ident):
            self.user_state.return_value = STOPPED

        def start(ident, check):
            self.user_state.return_value = {**ACTIVE, "InvocationID": "f1" * 16}
            write_json(ready, {"worker_pid": 23, "child_pid": 24, "revision": 1})

        with (patch.object(Systemd, "stop", side_effect=stop) as stopped,
              patch.object(Systemd, "start", side_effect=start) as started,
              patch.object(Systemd, "install"), patch.object(cli, "prepare")):
            self.command("resume", plan, "guest", "--idle", structured=False)
            stopped.assert_called_once_with("guest")
            self.setup.assert_called_once()
            started.assert_not_called()
            done = self.command("confirm", plan, "guest", "--verified", "--restart", "--idle", "--clear")
            started.assert_called_once()
        self.assertEqual(done["agents"][0]["service"], "running")
        self.assertEqual(self.store.load("guest")["desired"], "running")

    def test_untrusted_receipt_and_local_identity_drift_never_run_setup(self):
        self.local()
        plan = self.command("plan", "guest")["plan"]
        atomic(self.store.directory("guest") / "identity.key", identity.generate()[0].encode())
        self.command("resume", plan, "guest", structured=False, success=False)
        receipt = self.store.root / "rollouts" / "renew" / plan / "receipt.json"
        data = read_json(receipt)
        data["entries"]["guest"]["step"] = "done"
        write_json(receipt, data)
        self.assertEqual(self.command("status", plan, success=False)["code"], "rollout_record")
        self.assertIsNone(self.command("status")["plans"][0]["pending"])
        self.command("resume", plan, "guest", structured=False, success=False)
        self.setup.assert_not_called()

    def test_interrupted_stop_preserves_later_deliberate_stop(self):
        plan = self.plan()
        original = renew._Dedicated.stop

        def lost(target):
            original(target)
            raise Error("interrupted", "Lost response")

        with patch.object(renew._Dedicated, "stop", lost):
            self.command("resume", plan, "assistant", "--idle", structured=False, success=False)
        self.assertEqual(self.command("status", plan)["agents"][0]["step"], "stopping")
        self.host.call("stop", "assistant")
        self.command("resume", plan, "assistant", "--idle", structured=False)
        self.command("confirm", plan, "assistant", "--verified", "--restart", "--idle", "--clear", success=False)
        self.command("confirm", plan, "assistant", "--verified", "--clear")
        self.assertNotIn("start", self.host.model.effects)

    def test_no_replayed_start_or_reminder_after_lost_acks(self):
        plan = self.plan()
        self.command("resume", plan, "assistant", "--idle", structured=False)
        original = renew._Dedicated.start
        edit = fleet.save_reminder

        def lost_start(target):
            original(target)
            raise Error("interrupted", "Lost start response")

        def lost_edit(*args):
            edit(*args)
            raise Error("interrupted", "Lost reminder response")

        with patch.object(renew._Dedicated, "start", lost_start):
            self.command("confirm", plan, "assistant", "--verified", "--clear", "--restart", "--idle", success=False)
        self.assertIn("assistant", read_json(self.dates))
        with patch.object(fleet, "save_reminder", side_effect=lost_edit) as record:
            self.command("resume", plan, "assistant", success=False)
            self.assertNotIn("assistant", read_json(self.dates))
            self.assertEqual(self.command("resume", plan, "assistant")["done"], 1)
            record.assert_called_once()
        self.assertEqual(self.host.model.effects, ["disable", "stop", "enable", "start"])

    def test_late_reminder_or_invocation_drift_before_stop(self):
        plan = self.plan()
        invoke = ("resume", plan, "assistant", "--idle")
        with patch.object(Commands, "authenticate", side_effect=lambda: write_json(self.dates, {"assistant": LATER})):
            self.command(*invoke, structured=False, success=False)
        self.assertEqual(self.command("status", plan)["agents"][0]["reason"], "reminder_changed")
        write_json(self.dates, {"assistant": DUE})
        self.host.model.overrides["InvocationID"] = "ff" * 16
        self.command(*invoke, structured=False, success=False)
        self.assertFalse(self.host.model.effects)
        self.assertNotIn("inference", [k for k, _ in self.host.requests])

    def test_iron_and_unverifiable_agents_are_deferred_without_hiding_peers(self):
        self.fixture.prepare(protected=True)
        self.local()
        write_json(self.dates, {**read_json(self.dates), "missing": DUE})
        self.host.requests.clear()
        with patch.object(renew.Store, "lock", side_effect=AssertionError("preview is read-only")):
            rows = self.command("preview")["agents"]
        self.assertEqual([(r["id"], r["reason"]) for r in rows],
                         [("assistant", "iron_required"), ("guest", None), ("missing", "unavailable")])
        self.assertFalse((self.store.root / "rollouts").exists())
        plan = self.command("plan")["plan"]
        self.command("resume", plan, "assistant", "--idle", structured=False, success=False)
        self.assertFalse(self.host.model.effects or self.host.requests)
        self.assertIn("proxy host", self.command("status", plan, structured=False))

    def test_shared_dedicated_uid_and_pending_changes_veto_old_plan(self):
        plan = self.plan()
        path = manifest_path(self.host.bindings, "assistant")
        write_json(path, {**read_json(path), "sender_policy_pending": True})
        self.command("resume", plan, "assistant", "--idle", structured=False, success=False)
        doc = read_json(path)
        del doc["sender_policy_pending"]
        write_json(path, doc)
        self.host.bindings.reserve("other", "fixture")
        write_json(manifest_path(self.host.bindings, "other"), {**doc, "id": "other"})
        self.assertEqual(self.command("preview")["agents"][0]["reason"], "shared_uid")
        self.command("resume", plan, "assistant", "--idle", structured=False, success=False)
        self.assertFalse(self.host.model.effects or self.host.requests)

    def test_dedicated_stopped_sign_in_keeps_stop_and_revalidates_configuration(self):
        plan = self.plan(running=False)
        self.command("resume", plan, "assistant", structured=False)
        self.host.target_digest = "da" * 32
        self.command("confirm", plan, "assistant", "--verified", "--clear", success=False)
        self.assertEqual(read_json(self.dates)["assistant"], DUE)
        self.host.target_digest = "ac" * 32
        self.command("confirm", plan, "assistant", "--verified", "--clear")
        self.assertFalse(self.host.model.effects)
        self.assertFalse(self.host.model.active or self.host.model.enabled)
