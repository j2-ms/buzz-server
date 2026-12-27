"""Synthetic, offline mixed-fleet scans through the public command."""
import contextlib
from datetime import datetime
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import test_accounts
from buzz_server import cli, fleet
from buzz_server.account_commands import Commands
from buzz_server.account_deployment import worker_metadata
from buzz_server.account_lifecycle import manifest_path
from buzz_server.account_supervisor import AccountSystemd
from buzz_server.errors import Error
from buzz_server.storage import Store, atomic, write_json
from buzz_server.supervisor import Systemd


NOW = int(datetime.fromisoformat("2026-12-18T12:00:00Z").timestamp())  # Friday
ACTIVE = {"ActiveState": "active", "SubState": "running", "MainPID": "23", "UnitFileState": "enabled",
          "Type": "notify", "InvocationID": "1" * 32, "ControlGroup": ""}
STOPPED = {**ACTIVE, "ActiveState": "inactive", "SubState": "dead", "MainPID": "0", "UnitFileState": "disabled"}


class FleetTests(unittest.TestCase):
    def setUp(self):
        test_accounts.AccountTests.setUp(self)
        self.units = self.store.root.parent / "units"
        self.states = {}
        patch("time.time", return_value=NOW).start()
        self.user = patch.object(Systemd, "inspect", side_effect=self.states.__getitem__).start()
        self.system = patch.object(AccountSystemd, "inspect", return_value=ACTIVE).start()
        self.status = patch.object(Commands, "startup_status", return_value=b"").start()
        self.run.side_effect = AssertionError("must not run a target or sudo")

    def local(self, ident="local", *, desired="running", state=ACTIVE):
        self.store.save({"id": ident, "version": 1, "identity": "ab" * 32, "revision": 1, "desired": desired,
                         "config": {"relay_url": "wss://relay.example.test", "owner": "ab" * 32,
                                    "profile": {"name": "SYNTHETIC", "about": "", "avatar": ""},
                                    "prompt_file": "/SYNTHETIC", "harness": {"kind": "goose", "command": "/bin/goose"},
                                    "provider": {"kind": "goose-managed"}}})
        write_json(self.store.directory(ident) / "ready.json", {"revision": 1, "worker_pid": 23, "child_pid": 24})
        self.states[ident] = state

    def dedicated(self, ident="assistant", **fields):
        self.bindings.reserve(ident, "fixture")
        path = manifest_path(self.bindings, ident)
        write_json(path, {"version": 1, "id": ident, "identity": "cd" * 32, "phase": "ready",
                          "revision": 1, "desired": "running", **fields})
        return path

    def test_shared_runtime_impact_uses_only_local_records_and_keeps_stopped_workers(self):
        self.dedicated("scout", harness="pi", desired="stopped")
        self.local()
        root = self.store.root
        with patch.object(Path, "mkdir", side_effect=AssertionError("read-only inspection")):
            self.assertEqual(fleet.pi_impact(root, node=True),
                             {"pi_workers": ["scout"], "possible_node_workers": [], "complete": True})
            missing = fleet.pi_impact(root / "new", node=True)
            self.assertTrue(missing["state_missing"])
            self.assertFalse(missing["complete"])
            self.assertFalse(missing["pi_workers"])
        self.assertFalse((root / "new").exists())
        self.user.assert_not_called()
        self.system.assert_not_called()
        self.run.assert_not_called()
        for ident, fields in [("other", {"harness": "codex"}),
                              ("held", {"harness": "pi", "hold": "held", "desired": "stopped"}),
                              ("gone", {"harness": "pi", "phase": "deleted", "desired": "stopped"})]:
            write_json(manifest_path(self.bindings, ident),
                       {"version": 1, "id": ident, "identity": "cd" * 32, "phase": "ready",
                        "revision": 1, "desired": "running", **fields})
        self.assertEqual(fleet.pi_impact(root, node=True),
                         {"pi_workers": ["held", "scout"], "possible_node_workers": ["other"], "complete": True})
        self.assertFalse(fleet.pi_impact(root, node=False)["possible_node_workers"])
        atomic(manifest_path(self.bindings, "unknown"), b"SYNTHETIC-PRIVATE")
        impact = fleet.pi_impact(root, node=True)
        self.assertFalse(impact["complete"])
        self.assertEqual(impact["pi_workers"], ["held", "scout"])
        self.assertNotIn("SYNTHETIC", str(impact))

    def call(self, *args, structured=True, error=None, root=None):
        out, err = io.StringIO(), io.StringIO()
        argv = ["--state-dir", str(root or self.store.root), "--unit-dir", str(self.units), "fleet", *args]
        if structured:
            argv.insert(0, "--json")
        with (
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err),
            patch.object(cli.release, "before_command", side_effect=AssertionError("no update check")),
            patch.object(Store, "lock", side_effect=AssertionError("no mutation lock")),
            patch.object(Path, "mkdir", side_effect=AssertionError("no directory creation")),
        ):
            code = cli.main(argv)
        self.assertNotIn("SYNTHETIC", out.getvalue() + err.getvalue())
        if error:
            self.assertEqual((code, out.getvalue()), (1, ""))
            self.assertEqual(json.loads(err.getvalue())["error"]["code"], error)
            return
        self.assertEqual((code, err.getvalue()), (0, ""))
        if not structured:
            return out.getvalue()
        result = json.loads(out.getvalue())
        self.assertEqual((result["schema_version"], result["operation"], result["ok"]), (1, "fleet", True))
        return result["data"]

    def terminal(self, *args, expected=0):
        out, err = io.StringIO(), io.StringIO()
        out.isatty = err.isatty = lambda: True
        argv = ["--state-dir", str(self.store.root), "--unit-dir", str(self.units), *args]
        with (contextlib.redirect_stdout(out), contextlib.redirect_stderr(err),
              patch("sys.stdin.isatty", return_value=True),
              patch.object(cli.release, "before_command", side_effect=AssertionError("no update check")),
              patch.object(Store, "lock", side_effect=AssertionError("no mutation lock")),
              patch.object(Path, "mkdir", side_effect=AssertionError("no directory creation"))):
            self.assertEqual(cli.main(argv), expected, err.getvalue())
        self.assertEqual((out if expected else err).getvalue(), "")
        result = (err if expected else out).getvalue()
        self.assertNotIn("SYNTHETIC", result)
        return result

    def test_returning_operator_sees_alert_before_list_and_stops_stay_quiet(self):
        self.local("ivy", state={**STOPPED, "ActiveState": "failed"})
        self.local("alder", desired="stopped", state=STOPPED)
        self.local("basil")
        self.dedicated("scout", harness="pi")
        for width in ("44", "80"):
            with self.subTest(width=width), patch.dict(os.environ, COLUMNS=width, TERM="dumb"):
                home = self.terminal()
                fleet = self.terminal("fleet")
                for report in (home, fleet):
                    self.assertIn("1 now   0 check   0 soon", report)
                    self.assertIn("2 running   1 stopped", report)
                    self.assertIn("buzz-server status ivy", [line.strip() for line in report.splitlines()])
                    self.assertNotIn("buzz-server start alder", report)
                    self.assertNotIn("\x1b", report)
                self.assertIn("ivy · Act now", home)
                self.assertLess(home.index("buzz-server status ivy"), home.index("See all agents"))
                self.assertLess(home.index("buzz-server list"), home.index("Add another agent"))
                self.assertNotIn("1 to check", home)
                self.assertNotIn("alder", home)
                self.assertIn("Stopped by request", fleet)
                self.assertIn("  buzz-server list", home.splitlines())
        self.states["ivy"] = ACTIVE
        quiet = self.terminal()
        self.assertIn("scout · running", quiet)
        self.assertIn("alder · stopped by request", quiet)
        self.assertLess(quiet.index("buzz-server list"), quiet.index("Add another agent"))
        self.assertNotIn("Act now", quiet)
        atomic(self.bindings.path("unreadable"), b"SYNTHETIC-PRIVATE")
        for home in (self.terminal(), self.terminal("--verbose")):
            self.assertIn("Coverage incomplete", home)
            self.assertIn("  buzz-server fleet", home.splitlines())
            self.assertNotIn("Add another", home)
            self.assertNotIn("buzz-server list", home)
            self.assertNotIn("buzz-server setup", home)
        self.assertIn("scout", self.terminal("fleet"))
        self.run.assert_not_called()

    def test_missing_status_id_has_two_copyable_commands_and_json_stays_structured(self):
        with patch.dict(os.environ, TERM="xterm", COLUMNS="44"):
            text = self.terminal("status", expected=1)
            self.assertIn("  buzz-server status scout", text.splitlines())
            self.assertIn("  buzz-server list", text.splitlines())
            result = self.terminal("--json", "status", expected=1)
            self.assertNotIn("\x1b", result)
            self.assertEqual(json.loads(result)["error"]["code"], "usage")
        self.user.assert_not_called()
        self.system.assert_not_called()

    def test_home_and_list_agree_after_retired_linux_login_disappears(self):
        self.dedicated("gone", phase="deleted", desired="stopped")
        self.local("scout")
        with (patch.object(type(self.bindings), "load", side_effect=AssertionError("retired login")),
              patch.object(Systemd, "check")):
            self.assertIn("buzz-server list", self.terminal())
            args = cli.parser().parse_args(["--state-dir", str(self.store.root), "--unit-dir", str(self.units),
                                            "--json", "list"])
            self.assertEqual([item["id"] for item in cli.execute(args)["agents"]], ["scout"])
            self.system.assert_not_called()

    def test_triage_mixed_inventory_and_respect_stops(self):
        self.local("sleep", desired="stopped", state=STOPPED)
        self.local("live")
        self.local("lost", state={**STOPPED, "ActiveState": "failed"})
        self.local("waiting", state={**ACTIVE, "ActiveState": "activating"})
        self.dedicated()
        scan = self.call()
        self.assertTrue(scan["complete"])
        self.assertEqual(scan["summary"], {"now": 1, "check": 1, "soon": 0, "running": 2, "stopped": 1})
        self.assertEqual([r["id"] for r in scan["agents"]], ["lost", "waiting", "assistant", "live", "sleep"])
        self.assertIn("unexpected_stop", scan["agents"][0]["reasons"])
        self.assertTrue(scan["agents"][-1]["shared_uid"])
        brief = self.call("--attention")
        self.assertEqual(scan["summary"], brief["summary"])
        self.assertEqual([r["id"] for r in brief["agents"]], ["lost", "waiting"])
        text = self.call(structured=False)
        self.assertIn("buzz-server status lost", text)
        self.assertIn("Stopped by request", text)
        self.assertIn("No login or reply tested", text)
        self.assertIn("Shares your operator login", self.call("live", structured=False))

    def test_inactive_alone_is_insufficient(self):
        self.local("enabled", desired="stopped", state={**STOPPED, "UnitFileState": "enabled"})
        self.local("uncertain", desired="stopped", state={**STOPPED, "ControlGroup": "/fixture"})
        with patch.object(fleet, "cgroup_empty", return_value=False):
            rows = self.call()["agents"]
        self.assertEqual([r["reasons"] for r in rows], [["stop_mismatch"], ["stop_unverified"]])

    def test_unreadable_entries_do_not_hide_peers_or_disclose_raw_data(self):
        self.local()
        self.dedicated()
        self.system.side_effect = Error("unit_conflict", "SYNTHETIC")
        atomic(self.bindings.path("orphan"), b"SYNTHETIC")
        atomic(self.bindings.root / "SYNTHETIC.json", b"SYNTHETIC")
        atomic(self.store.directory("damaged") / "definition.json", b"[" * 1500 + b"SYNTHETIC")
        self.store.directory("link").symlink_to(self.store.directory("local"))
        scan = self.call()
        self.assertFalse(scan["complete"])
        self.assertEqual(scan["warnings"], ["system_inventory"])
        self.assertEqual({r["id"]: r["error"] for r in scan["agents"]},
                         {"local": None, "assistant": "unit_conflict", "orphan": "unreadable",
                          "damaged": "unreadable", "link": "unreadable"})
        self.assertIn("Coverage incomplete", self.call(structured=False))
        self.assertTrue(all(c.args == ("local",) for c in self.user.call_args_list))

    def test_scope_failure_retained_state_and_incomplete_records(self):
        self.local()
        self.dedicated("creating", phase="creating", identity=None)
        self.dedicated("retired", phase="deleted", desired="stopped")
        self.store.directory("removed").mkdir(mode=0o700)
        self.assertEqual([r["id"] for r in self.call()["agents"]], ["creating", "local"])
        self.store.agents.chmod(0o755)
        scan = self.call()
        self.assertEqual(scan["warnings"], ["user_inventory"])
        self.assertEqual(scan["agents"][0]["error"], "account_incomplete")
        self.system.assert_not_called()

    def test_login_window_is_utc_and_reminders_do_not_claim_auth_failure(self):
        self.local("now")
        self.local("later")
        self.local("soon")
        self.local("unknown")
        self.local("paused", desired="stopped", state=STOPPED)
        path = self.store.root / "dates"
        write_json(path, {"now": "2026-12-18T12:00:00Z", "later": "2026-12-22T00:00:00Z",
                          "soon": "2026-12-21T23:59:59Z", "paused": "2026-12-01T00:00:00Z"})
        scan = self.call("--deadlines", str(path))
        self.assertEqual(scan["through"], "2026-12-21")
        rows = {r["id"]: r for r in scan["agents"]}
        self.assertEqual(rows["now"]["reasons"], ["login_past"])
        self.assertEqual(rows["paused"]["priority"], "stopped")
        self.assertEqual(rows["soon"]["priority"], "soon")
        self.assertEqual(rows["soon"]["login"]["source"], "operator")
        self.assertEqual(rows["unknown"]["login"]["source"], "unknown")
        self.assertEqual(rows["later"]["login"]["status"], "later")
        self.assertEqual(self.call("--through", "2026-12-22", "--deadlines", str(path))["summary"]["soon"], 2)
        self.call("--through", "2026-12-17", error="usage")
        self.call("--through", "SYNTHETIC", error="usage")

    def test_bad_deadlines_warn_and_preserve_agent_rows(self):
        self.local()
        path = self.store.root / "dates"
        write_json(path, {"local": "2026-12-19T12:00:00Z", "other": "SYNTHETIC"})
        data = self.call("--deadlines", str(path))
        self.assertEqual(data["warnings"], ["deadlines"])
        self.assertEqual(data["agents"][0]["priority"], "soon")
        path.chmod(0o644)
        data = self.call("--deadlines", str(path))
        self.assertFalse(data["complete"])
        self.assertEqual(data["agents"][0]["login"]["status"], "unknown")

    def test_unreadable_service_keeps_overdue_reminder_and_epoch_sorts_first(self):
        self.local("newer")
        self.local("epoch")
        self.dedicated("lost")
        self.system.side_effect = Error("unit_conflict", "unavailable")
        write_json(self.store.root / "login-deadlines.json",
                   {"lost": "2020-01-01T00:00:00Z", "newer": "2026-01-01T00:00:00Z", "epoch": "1970-01-01T00:00:00Z"})
        rows = self.call("--attention")["agents"]
        self.assertEqual([r["id"] for r in rows], ["epoch", "lost", "newer"])
        self.assertEqual(rows[1]["priority"], "now")
        self.assertEqual(rows[1]["reasons"], ["unit_conflict", "login_past"])

    def test_saved_reminder_and_iron_advice(self):
        self.dedicated(harness="pi", iron={"proxy": "http://127.0.0.1:8443",
                       "destination": "model.example.test", "ca": "/etc/SYNTHETIC.crt", "sha256": "a" * 64})
        path = self.store.root / "login-deadlines.json"
        write_json(path, {"assistant": "2026-12-19T12:00:00Z"})
        row, = self.call()["agents"]
        self.assertEqual(row["priority"], "soon")
        self.assertTrue(row["iron"]["running"])
        self.assertFalse(row["iron"]["verified"])
        self.assertNotIn("invocation", row["iron"])
        text = self.call("assistant", structured=False)
        self.assertIn("proxy host", text)
        self.assertNotIn("inference configure", text)
        override = self.store.root / "other"
        write_json(override, {})
        self.assertEqual(self.call("--deadlines", str(override))["summary"]["soon"], 0)

    def test_diagnostics_keep_history_separate_from_fresh_failures(self):
        self.dedicated(reply_observation={"observed_at": NOW - 10, "invocation": "1" * 32, "revision": 1})
        self.status.return_value = f"buzz-server:observations-v1|ready:{NOW}|refused:{NOW}|authorization_failed:{NOW}".encode()
        row = self.call()["agents"][0]
        self.assertEqual(row["priority"], "now")
        self.assertEqual(row["reasons"], ["relay_failed", "authorization_failed"])
        reply = row["diagnostics"]["reply"]
        self.assertEqual(reply, {"outcome": "operator_confirmed", "observed_at": NOW - 10, "stale": False})
        self.status.return_value = f"buzz-server:observations-v1|ready:{NOW}|refused:{NOW - 901}|SYNTHETIC".encode()
        self.system.return_value = {**ACTIVE, "InvocationID": "2" * 32}
        row = self.call()["agents"][0]
        self.assertEqual(row["priority"], "running")
        self.assertTrue(row["diagnostics"]["relay"]["stale"])
        self.assertTrue(row["diagnostics"]["reply"]["stale"])
        self.assertEqual(row["diagnostics"]["harness"]["outcome"], "unknown")
        self.assertIn("stale", self.call("assistant", structured=False))

    def test_version_and_account_ownership(self):
        self.dedicated("assistant", harness="pi")
        self.dedicated("other")
        write_json(self.bindings.root / "assistant.deployment.json", {
            "version": 1, "active": {"worker": {**worker_metadata(b"fixture"), "slot": 0}, "prompt": None},
            "previous": {"worker": None, "prompt": None}, "pending": None})
        scan = self.call("assistant")
        self.system.assert_called_once()
        row, = scan["agents"]
        self.assertEqual(row["harness_owner"], "external")
        self.assertEqual(row["worker_owner"], "deployment")
        self.assertEqual(row["versions"]["running_worker"], scan["cli_version"])
        self.assertIsNone(row["versions"]["harness"])
        self.assertTrue(row["tool_permissions"]["shell"])
        self.assertIn("shared_uid", row["reasons"])
        self.assertIn("unattended", self.call("assistant", structured=False))

    def test_missing_state_stays_missing(self):
        path = self.store.root / "absent"
        self.assertEqual(self.call(root=path)["warnings"], ["state_missing"])
        self.assertFalse(path.exists())
        self.call("absent", error="not_found")

    def test_color_only_for_enabled_terminals(self):
        self.local("lost", state=STOPPED)
        data = self.call()
        with patch.dict(os.environ, {"TERM": "xterm"}):
            os.environ.pop("NO_COLOR", None)
            self.assertNotIn("\033", self.call(structured=False))
            with patch("sys.stdout.isatty", return_value=True):
                self.assertIn("\033[1;31mAct now", fleet.render(data))
                os.environ["NO_COLOR"] = "1"
                self.assertNotIn("\033", fleet.render(data))
