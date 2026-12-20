"""Offline monitoring over synthetic mixed fleet inventories and manager responses."""
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_fleet
from buzz_server import __version__, fleet, monitor_signals as signals
from buzz_server.account_deployment import worker_metadata
from buzz_server.errors import Error
from buzz_server.storage import Store, atomic, read_json, write_json


NOW = test_fleet.NOW


class SignalTests(unittest.TestCase):
    local = test_fleet.FleetTests.local
    dedicated = test_fleet.FleetTests.dedicated

    def setUp(self):
        test_fleet.FleetTests.setUp(self)
        self.args = SimpleNamespace(state_dir=self.store.root, unit_dir=self.units)
        self.checks = self.store.root / "login-observations.json"

    def scan(self, **agents):
        agents = agents or {"assistant": "bee"}
        with (patch.object(Store, "lock", side_effect=AssertionError("scan cannot lock")),
              patch.object(Path, "mkdir", side_effect=AssertionError("scan cannot create state"))):
            result = signals.scan(self.args, agents)
        expected = [(None, "collector")] + [(alias, stage) for alias in sorted(agents.values())
                                            for stage in ("worker", "login", "version")]
        self.assertEqual([(s["agent"], s["signal"]) for s in result], expected)
        for row in result:
            self.assertEqual(set(row), {"agent", "signal", "status", "reason", "observed_at"})
            self.assertIn(row["reason"], signals.REASONS)
            self.assertIn(row["status"], {"ok", "warning", "critical", "unknown", "unsupported"})
            self.assertIs(type(row["observed_at"]), int)
        for private in ("assistant", "fixture", "SYNTHETIC", "cd" * 32, "ab" * 32, __version__, str(self.store.root)):
            self.assertNotIn(private, json.dumps(result))
        return [(s["status"], s["reason"]) for s in result]

    def record(self, result, ident="assistant"):
        return signals.record_login(SimpleNamespace(state_dir=self.store.root, id=ident, result=result))

    def test_stop_intent_and_missing_service_evidence(self):
        self.local("lost", state=test_fleet.STOPPED)
        self.local("paused", desired="stopped", state=test_fleet.STOPPED)
        self.local("mismatch", desired="stopped")
        self.local("steady")
        self.local("private", state=test_fleet.STOPPED)
        result = self.scan(steady="d", lost="a", paused="b", mismatch="c")
        self.assertEqual(result[0], ("ok", "coverage_complete"))
        self.assertEqual(result[1::3], [("critical", "unexpected_stop"), ("ok", "requested_stop"),
                                        ("critical", "stop_mismatch"), ("ok", "worker_ready")])
        self.assertEqual(result[2:4], [("unsupported", "login_unsupported"), ("unsupported", "version_unsupported")])
        self.states["paused"] = {**test_fleet.STOPPED, "ControlGroup": "/fixture"}
        with patch.object(fleet, "cgroup_empty", return_value=False):
            self.assertEqual(self.scan(paused="b")[1], ("unknown", "stop_unverified"))
        self.assertFalse(self.checks.exists())

    def test_readiness_transitions_and_recent_worker_failure(self):
        self.local("assistant")
        for changes, reason in (({"ActiveState": "activating"}, "transition"),
                                ({"MainPID": "30"}, "readiness_unknown"),
                                ({"UnitFileState": "disabled"}, "autostart")):
            self.states["assistant"] = {**test_fleet.ACTIVE, **changes}
            self.assertEqual(self.scan()[1], ("warning", reason))
        self.dedicated("system")
        self.status.return_value = f"buzz-server:observations-v1|failed:{NOW}|-|-".encode()
        self.assertEqual(self.scan(system="bee")[1], ("critical", "worker_failed"))

    def test_active_worker_failures_use_recent_evidence_and_keep_auth_separate(self):
        self.dedicated()
        for phase in ("disconnected", "connection_failed", "refused"):
            self.status.return_value = f"buzz-server:observations-v1|ready:{NOW}|{phase}:{NOW}|-".encode()
            self.assertEqual(self.scan()[1], ("critical", "relay_failed"))
        self.status.return_value = f"buzz-server:observations-v1|ready:{NOW}|connected:{NOW}|failed:{NOW}".encode()
        self.assertEqual(self.scan()[1:3], [("critical", "harness_failed"), ("unknown", "login_unknown")])
        self.status.return_value = f"buzz-server:observations-v1|ready:{NOW}|refused:{NOW - 901}|failed:{NOW - 901}".encode()
        self.assertEqual(self.scan()[1], ("ok", "worker_ready"))
        self.status.return_value = f"buzz-server:observations-v1|ready:{NOW}|-|authorization_failed:{NOW}".encode()
        self.assertEqual(self.scan()[1:3], [("ok", "worker_ready"), ("critical", "authorization_failed")])

    def test_incomplete_changes_take_priority_over_local_readiness_or_stop(self):
        path = self.dedicated(profile_change_pending="cd" * 32)
        self.assertEqual(self.scan()[1], ("warning", "configuration_incomplete"))
        doc = read_json(path)
        del doc["profile_change_pending"]
        write_json(path, {**doc, "harness": "pi", "recovery": "c" * 32})
        self.assertEqual(self.scan()[1], ("warning", "recovery"))
        self.system.return_value = test_fleet.STOPPED
        self.assertEqual(self.scan()[1], ("critical", "unexpected_stop"))
        write_json(path, {**read_json(path), "desired": "stopped"})
        self.assertEqual(self.scan()[1], ("warning", "recovery"))
        self.local("old")
        local = self.store.load("old")
        local["config"]["provider"] = {"kind": "openai", "env_file": "/SYNTHETIC", "model": "test"}
        self.store.save(local)
        self.assertEqual(self.scan(old="legacy")[1], ("warning", "obsolete_config"))

    def test_fleet_errors_keep_peers_and_never_echo_private_evidence(self):
        self.local()
        self.dedicated()
        self.system.side_effect = Error("account_binding", "SYNTHETIC")
        result = self.scan(assistant="a", gone="b", local="c")
        self.assertEqual(result[0], ("warning", "coverage_partial"))
        self.assertEqual(result[1:4], [("unknown", "agent_unreadable")] * 3)
        self.assertEqual(result[4:7], [("unknown", "agent_missing")] * 3)
        self.assertEqual(result[7], ("ok", "worker_ready"))
        self.local("assistant")
        self.assertEqual(self.scan()[1:], [("unknown", "agent_ambiguous")] * 3)

    def test_missing_stale_and_failed_scans_preserve_all_signals(self):
        self.args.state_dir = self.store.root / "missing"
        self.assertEqual(self.scan(), [("critical", "coverage_missing")] + [("unknown", "coverage_missing")] * 3)
        self.assertFalse(self.args.state_dir.exists())
        with patch.object(fleet, "execute", side_effect=Error("unsafe_state", "SYNTHETIC")):
            self.assertEqual(self.scan()[0], ("critical", "coverage_missing"))
        for when in (NOW - 901, NOW + 1):
            with patch.object(fleet, "execute", return_value={"as_of": when, "warnings": []}):
                self.assertEqual(self.scan(), [("critical", "coverage_stale")] + [("unknown", "coverage_stale")] * 3)

    def test_timeout_keeps_the_approved_aliases_and_order(self):
        result = signals.timed_out({"private": "z", "assistant": "a"})
        self.assertEqual([s["agent"] for s in result], [None, "a", "a", "a", "z", "z", "z"])
        self.assertEqual([s["signal"] for s in result], ["collector"] + ["worker", "login", "version"] * 2)
        self.assertEqual([s["status"] for s in result], ["critical"] + ["unknown"] * 6)
        self.assertTrue(all(s["reason"] == "coverage_stale" and s["observed_at"] == NOW for s in result))

    def test_legacy_current_and_different_selected_worker(self):
        self.dedicated()
        self.assertEqual(self.scan()[3], ("unknown", "version_unknown"))
        worker = {**worker_metadata(b"SYNTHETIC"), "slot": 0}
        for version, expected in ((__version__, ("ok", "version_current")), ("99.0.1", ("warning", "version_drift"))):
            worker["version"] = version
            write_json(self.bindings.root / "assistant.deployment.json", {
                "version": 1, "active": {"worker": worker, "prompt": None},
                "previous": {"worker": None, "prompt": None}, "pending": None})
            self.assertEqual(self.scan()[3], expected)

    def test_no_expiry_inferred_from_deadline_reply_or_failure(self):
        self.dedicated(reply_observation={"observed_at": NOW, "invocation": "1" * 32, "revision": 1})
        self.status.return_value = f"buzz-server:observations-v1|ready:{NOW}|-|failed:{NOW}".encode()
        self.assertEqual(self.scan()[2], ("unknown", "login_unknown"))
        self.status.return_value = f"buzz-server:observations-v1|ready:{NOW}|-|authorization_failed:{NOW - 901}".encode()
        self.assertEqual(self.scan()[2], ("unknown", "login_stale"))
        for date, code in (("2026-12-19", "login_due"), ("2026-12-17", "login_past")):
            write_json(self.store.root / "login-deadlines.json", {"assistant": date + "T12:00:00Z"})
            self.assertEqual(self.scan()[2], ("warning", code))
        self.status.return_value = f"buzz-server:observations-v1|ready:{NOW}|-|authorization_failed:{NOW}".encode()
        self.assertEqual(self.scan()[2], ("critical", "authorization_failed"))

    def test_fresh_explicit_checks_and_ordered_authorization_evidence(self):
        self.dedicated()
        self.assertEqual(self.record("expired"), {"id": "assistant", "result": "expired", "observed_at": NOW})
        self.assertEqual(self.checks.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.scan()[2], ("critical", "login_expired"))
        with patch("time.time", return_value=NOW + 901):
            self.assertEqual(self.scan()[2], ("unknown", "login_stale"))
        self.record("verified")
        self.status.return_value = f"buzz-server:observations-v1|ready:{NOW}|-|authorization_failed:{NOW - 1}".encode()
        self.assertEqual(self.scan()[2], ("ok", "login_verified"))
        with patch("time.time", return_value=NOW + 901):
            self.assertEqual(self.scan()[2], ("unknown", "login_stale"))
        self.record("inconclusive")
        self.assertEqual(self.scan()[2], ("critical", "authorization_failed"))
        self.status.return_value = b""
        self.assertEqual(self.scan()[2], ("unknown", "login_inconclusive"))
        self.record("verified")
        for delta in (0, 1):
            with patch("time.time", return_value=NOW + delta):
                self.status.return_value = f"buzz-server:observations-v1|ready:{NOW}|-|authorization_failed:{NOW + delta}".encode()
                self.assertEqual(self.scan()[2], ("critical", "authorization_failed"))

    def test_binding_check_to_configuration_and_clear_one_only(self):
        self.local("assistant")
        self.local("other")
        self.record("verified")
        self.record("expired", "other")
        self.assertEqual(self.scan()[2], ("ok", "login_verified"))
        self.store.save({**self.store.load("assistant"), "revision": 2})
        self.assertEqual(self.scan()[2], ("unknown", "login_changed"))
        self.record("clear")
        self.assertEqual(set(read_json(self.checks)), {"other"})
        self.assertEqual(self.scan()[2], ("unsupported", "login_unsupported"))
        with self.assertRaises(Error):
            self.record("verified", "absent")
        with self.assertRaises(Error):
            self.record("SYNTHETIC")

    def test_invalid_login_records_are_never_replaced_or_accepted(self):
        self.local("assistant")
        self.record("verified")
        valid = self.checks.read_bytes()
        for raw in (b'{"assistant": {}, "assistant": {}}', valid.replace(b'"verified"', b'"SYNTHETIC"'),
                    valid.replace(str(NOW).encode(), str(NOW + 1).encode()), b"[" * 2000):
            atomic(self.checks, raw)
            self.assertEqual(self.scan()[:3], [("warning", "coverage_partial"), ("ok", "worker_ready"),
                                               ("unknown", "login_unreadable")])
            with self.assertRaises(Error):
                self.record("clear")
            self.assertEqual(self.checks.read_bytes(), raw)
        self.checks.unlink()
        self.checks.symlink_to(self.store.root / "missing")
        with self.assertRaises(Error):
            self.record("verified")
        self.assertTrue(self.checks.is_symlink())
