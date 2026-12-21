"""A mixed fleet over the real CLI, private rollout journals and target validators."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from buzz_server import account_deployment, cli, iron, maintenance_plan as plan, maintenance_worker as worker
from buzz_server.errors import Error
from buzz_server.storage import Store


def target(ident, n, *, running=True, protected=False):
    old = {**account_deployment.worker_metadata(b"prior"), "version": "0.9.0", "slot": 0}
    return {"id": ident, "account": ident, "uid": n + 1000, "revision": 1, "identity": f"{n:064x}",
            "harness": "pi" if protected else "goose", "protected": protected, "route": "e" * 64 if protected else None,
            "desired": "running" if running else "stopped", "invocation": f"{n:032x}" if running else None,
            "worker": old, "previous": None, "prompt": "7" * 32, "credential": "8" * 64,
            "fingerprint": "9" * 64, "bundle": "4" * 64, "retained": None}


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(Path(self.enterContext(tempfile.TemporaryDirectory())) / "operator")
        self.live = {"alice": target("alice", 1), "bob": target("bob", 2), "carol": target("carol", 3, running=False)}
        self.effects = []
        self.reasons = {}
        self.confirmed = set()
        self.candidate = account_deployment.worker_metadata(b"next")
        self.tools = {"files": "1" * 64, "versions": {"pi": "1.10.0", "pi_acp": "0.0.36", "node": "24.24.0"}}
        self.enterContext(patch.object(plan, "scan", side_effect=self.scan))
        self.external = self.enterContext(patch.object(plan, "external", return_value=self.tools))
        self.build = self.enterContext(patch.object(worker, "candidate", return_value=self.candidate))
        self.enterContext(patch.object(worker, "snapshot", side_effect=lambda store, ident, **k: self.live[ident]))
        self.enterContext(patch.object(worker, "verify", side_effect=lambda store, b, *a, **k: self.live[b["id"]]))
        self.enterContext(patch.object(worker, "iron_verified", side_effect=lambda s, i, token, **k: token in self.confirmed))
        self.apply = self.enterContext(patch.object(worker, "apply", side_effect=self.install))
        self.enterContext(patch.object(worker, "rollback", side_effect=self.restore))
        self.enterContext(patch("buzz_server.release.before_command", side_effect=AssertionError))
        self.enterContext(patch("buzz_server.release.location", return_value=None))

    def scan(self, store, args):
        return {i: {"id": i, "scope": "system", "worker_owner": "deployment", "harness": v["harness"],
                    "uid": v["uid"], "desired": v["desired"], "versions": {"worker": v["worker"]["version"]},
                    "iron": v["protected"], "login": {"status": "unknown"}, "error": None, "hold": None,
                    "shared_uid": False, "reasons": self.reasons.get(i, [])} for i, v in self.live.items()}, []

    def install(self, store, before, candidate, code, *, authorize, **options):
        authorize()
        ident = before["id"]
        if worker.selected(before, self.live[ident], candidate, code):
            return self.live[ident]
        self.assertEqual(self.live[ident], before)
        self.effects.append(ident)
        staged = {**candidate, "slot": 1, "maintenance": {"plan": code, "configuration": "6" * 64}}
        self.live[ident] = {**before, "worker": staged, "previous": before["worker"],
                            "bundle": "5" * 64, "retained": before["bundle"],
                            "invocation": f"{before['uid']:032x}" if before["invocation"] else None}
        return self.live[ident]

    def restore(self, store, before, *args, authorize, **options):
        authorize()
        ident = before["id"]
        self.effects.append("-" + ident)
        now = self.live[ident]
        self.live[ident] = {**before, "desired": now["desired"], "invocation": "f" * 32 if now["invocation"] else None}
        return self.live[ident]

    def command(self, *args, error=None, human=False):
        out, err = io.StringIO(), io.StringIO()
        prefix = ["--state-dir", str(self.store.root)] + ([] if human else ["--json"])
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.main([*prefix, "maintain", *args])
        self.assertEqual(status, int(error is not None), err.getvalue())
        self.assertEqual(out.getvalue() if error else err.getvalue(), "")
        value = err.getvalue() or out.getvalue()
        for secret in ("8" * 64, "9" * 64, "e" * 64, "6" * 64, str(self.store.root)):
            self.assertNotIn(secret, value)
        if human:
            return value
        response = json.loads(value)
        self.assertEqual(response["schema_version"], 1)
        if error:
            self.assertEqual(response["error"]["code"], error)
        else:
            return response["data"]

    def save(self):
        preview = self.command("preview")
        codes = preview["approval"]
        suffix = ["--iron-compatible", codes["iron"]] if codes["iron"] else []
        result = self.command("plan", *self.live, "--pilot", "alice", "--approve", codes["worker"], *suffix)
        self.assertFalse(self.effects)
        return result["plan"]

    def pilot(self):
        code = self.save()
        result = self.command("pilot", code, "--idle", "alice")
        self.assertEqual(result["state"], "check")
        self.assertEqual(self.effects, ["alice"])
        return code, self.live["alice"]["invocation"]

    def test_review_exact_selection_and_individual_consent_then_only_outstanding(self):
        before = list(self.store.root.iterdir())
        preview = self.command("preview", human=True)
        self.assertIn("maintain plan alice bob carol --pilot alice", preview)
        self.assertEqual(list(self.store.root.iterdir()), before)
        codes = self.command("preview")["approval"]
        self.command("plan", "alice", "--pilot", "alice", "--approve", codes["worker"], error="maintenance_approval")
        code = self.save()
        self.command("apply", code, "--idle", "bob", error="pilot_required")
        self.command("pilot", code, "--idle", "bob", error="usage")
        self.assertEqual(self.command("pilot", code)["state"], "paused")
        self.assertFalse(self.effects)
        row = self.command("resume", code, "--idle", "alice")["agents"][0]
        self.command("apply", code, "--idle", "bob", error="pilot_unverified")
        self.command("verify", code, "alice", "--confirm", "a" * 32, error="maintenance_check")
        self.command("verify", code, "alice", "--confirm", row["invocation"])
        self.command("resume", code)
        self.assertEqual(self.effects, ["alice"])
        self.assertEqual([r["id"] for r in self.command("status", code, "--attention")["agents"]], ["bob", "carol"])
        self.live["new"] = target("new", 7)
        self.assertEqual(self.command("apply", code, "--idle", "bob")["state"], "complete")
        self.assertEqual(self.effects, ["alice", "bob", "carol"])
        self.assertIsNone(self.live["carol"]["invocation"])
        self.assertEqual(self.command("status", code, "--attention")["agents"], [])
        self.assertEqual(self.command("status", "--attention")["plans"], [])
        self.assertIn(code, self.command("status", human=True))

    def test_protected_pilot_separate_qualification_runtime_and_fresh_traffic(self):
        self.live.update(alice=target("alice", 1, protected=True), bob=target("bob", 2, protected=True))
        self.assertEqual(self.command("preview")["agents"][0]["reason"], "iron_unverified")
        self.confirmed.update([self.live[i]["invocation"] for i in ("alice", "bob")])
        preview = self.command("preview")
        group = preview["groups"][-1]
        self.assertEqual(group, {"kind": "iron", "owner": "external", "agents": ["alice", "bob"],
                                 "versions": {"qualified": iron.VERSION, "observed": None}})
        self.command("plan", *self.live, "--pilot", "alice", "--approve", preview["approval"]["worker"],
                     error="maintenance_approval")
        code, token = self.pilot()
        self.command("verify", code, "alice", "--confirm", token, error="maintenance_check")
        self.assertIn("iron verify alice", self.command("status", code, human=True))
        self.confirmed.add(token)
        self.command("verify", code, "alice", "--confirm", token)
        self.external.return_value = {**self.tools, "files": "2" * 64}
        self.command("apply", code, "--idle", "bob", error="maintenance_changed")
        self.external.return_value = self.tools
        self.confirmed.remove(token)
        self.command("apply", code, "--idle", "bob", error="pilot_unverified")
        self.confirmed.add(token)
        self.command("apply", code, "--idle", "bob")
        self.assertEqual(self.effects, ["alice", "bob"])
        self.command("verify", code, "bob", "--failed", self.live["bob"]["invocation"])
        self.command("resume", code, error="pilot_unverified")
        self.assertEqual(self.command("status", code)["state"], "blocked")
        self.command("rollback", code, "--idle", "alice", "--idle", "bob")
        self.assertEqual(self.effects[-1], "-bob")
        self.command("verify", code, "bob", "--confirm", "f" * 32, error="maintenance_check")
        self.confirmed.add("f" * 32)
        self.command("verify", code, "bob", "--confirm", "f" * 32)
        self.command("resume", code, "--idle", "alice")
        self.assertEqual(self.effects[-1], "-alice")

    def test_failed_pilot_blocks_expansion_and_undo_is_offline(self):
        code, token = self.pilot()
        self.command("verify", code, "alice", "--failed", token)
        self.command("verify", code, "alice", "--confirm", token, error="maintenance_check")
        self.command("apply", code, "--idle", "bob", error="pilot_unverified")
        self.command("revoke", code)
        self.build.side_effect = AssertionError("offline")
        self.command("rollback", code)
        self.assertEqual(self.effects, ["alice"])
        self.command("rollback", code, "--idle", "alice")
        self.assertEqual(self.effects, ["alice", "-alice"])
        self.command("pilot", code, error="rollout_closed")
        self.assertEqual(self.command("verify", code, "alice", "--confirm", "f" * 32)["state"], "restored")
        self.assertFalse(self.command("status", code, "--attention")["agents"])

    def test_recheck_drift_and_revocation_before_effect(self):
        code = self.save()
        before = self.live["carol"]
        self.live["carol"] = {**before, "identity": "c" * 64}
        self.command("pilot", code, "--idle", "alice", error="maintenance_changed")
        self.live["carol"] = before
        self.reasons["bob"] = ["relay_failed"]
        self.command("pilot", code, "--idle", "alice", error="maintenance_deferred")
        self.reasons.clear()
        self.build.return_value = {**self.candidate, "version": "0.11.9"}
        self.command("pilot", code, "--idle", "alice", error="maintenance_changed")
        self.build.return_value = self.candidate
        self.command("revoke", code)
        self.command("resume", code, "--idle", "alice", error="maintenance_approval")
        self.assertFalse(self.effects)

    def test_lost_ack_reconciles_once_and_failure_is_durable(self):
        code = self.save()

        def lose(*args, **kwargs):
            self.install(*args, **kwargs)
            raise KeyboardInterrupt

        self.apply.side_effect = lose
        self.command("pilot", code, "--idle", "alice", error="interrupted")
        self.assertEqual(self.command("status", code)["agents"][0]["installation"], "selected")
        self.apply.side_effect = self.install
        token = self.command("resume", code, "--idle", "alice")["agents"][0]["invocation"]
        self.command("verify", code, "alice", "--confirm", token)
        self.apply.side_effect = Error("service_failed", "Check the unit.")
        self.command("resume", code, "--idle", "bob", error="service_failed")
        rows = self.command("status", code, "--attention")["agents"]
        self.assertEqual([(r["step"], r["failure"]) for r in rows], [("applying", "service_failed"), ("untouched", None)])
        self.assertEqual(self.effects, ["alice"])
        self.live["alice"] = {**self.live["alice"], "desired": "stopped", "invocation": None}
        self.command("resume", code, "--idle", "bob", error="pilot_unverified")
        self.command("rollback", code, "--idle", "bob", "--idle", "alice")
        self.assertEqual(self.effects[-2:], ["-bob", "-alice"])
        self.assertIsNone(self.live["alice"]["invocation"])

    def test_corrupt_receipt_is_visible_and_cannot_start_or_resume(self):
        code = self.save()
        receipt = self.store.root / "rollouts/worker" / code / "receipt.json"
        receipt.write_bytes(b"{}")
        self.command("resume", code, "--idle", "alice", error="rollout_record")
        self.assertEqual(self.command("status")["plans"][0]["state"], "unreadable")
        self.assertFalse(self.effects)

    def test_deferral_and_no_ambiguous_or_implicit_targets(self):
        self.live["alice"] = {**self.live["alice"], "harness": "codex"}
        self.reasons["bob"] = ["readiness_unknown"]
        preview = self.command("preview")
        self.assertIsNone(preview["approval"])
        self.assertEqual([r["reason"] for r in preview["agents"]], ["external_unqualified", "readiness_unknown", None])
        self.command("preview", "alice", "alice", error="usage")
        self.command("plan", "--pilot", "alice", "--approve", "abc", error="usage")
        self.assertFalse(self.effects)

    def test_restore_direction_persists_before_idle_and_respects_later_stop(self):
        code, token = self.pilot()
        self.command("verify", code, "alice", "--confirm", token)
        self.command("apply", code, "--idle", "bob")
        paused = self.command("rollback", code)
        self.assertIn("rollback " + code + " --idle bob", paused["next"][-1])
        self.assertEqual(self.effects[-1], "-carol")
        self.command("apply", code, error="rollout_closed")
        self.command("resume", code, "--idle", "bob")
        self.live["bob"] = {**self.live["bob"], "desired": "stopped", "invocation": None}
        self.command("resume", code, "--idle", "alice")
        self.assertEqual(self.effects[-3:], ["-carol", "-bob", "-alice"])
        self.assertIsNone(self.live["bob"]["invocation"])

    def test_gateway_outage_pauses_reverse_order_until_verified_stops(self):
        self.live = {i: target(i, n, protected=True) for n, i in enumerate(("alice", "bob"), 1)}
        self.confirmed.update(v["invocation"] for v in self.live.values())
        code, token = self.pilot()
        self.confirmed.add(token)
        self.command("verify", code, "alice", "--confirm", token)
        self.command("apply", code, "--idle", "bob")
        self.confirmed.clear()
        both = ("--idle", "bob", "--idle", "alice")
        paused = self.command("rollback", code, *both, human=True)
        self.assertIn("Rollback paused at bob", paused)
        self.assertIn("keep egress restricted", paused)
        self.command("verify", code, "bob", "--failed", self.live["bob"]["invocation"])
        self.command("resume", code, *both)
        self.assertEqual(self.effects, ["alice", "bob", "-bob"])
        # The operator elects to keep both protected services offline.
        for ident, current in self.live.items():
            self.live[ident] = {**current, "desired": "stopped", "invocation": None}
        restored = self.command("rollback", code, "--idle", "alice")
        self.assertEqual(self.effects, ["alice", "bob", "-bob", "-alice"])
        self.assertEqual(restored["state"], "restored")
        for row in restored["agents"]:
            self.assertEqual((row["service"], row["reply"], row["iron"]), ("stopped", "unknown", "unknown"))
            self.assertEqual(self.live[row["id"]]["route"], "e" * 64)

    def test_drift_clears_live_evidence_and_surfaces_in_attention(self):
        self.live = {"alice": self.live["alice"]}
        code, token = self.pilot()
        self.command("verify", code, "alice", "--confirm", token)
        self.live["alice"] = {**self.live["alice"], "invocation": "d" * 32}
        row, = self.command("status", code, "--attention")["agents"]
        self.assertEqual((row["reply"], row["checked"], row["installation"]), ("unknown", None, "changed"))
        self.assertEqual(self.command("status", "--attention")["plans"][0]["plan"], code)

    def test_recheck_baseline_and_pilot_after_staging(self):
        self.live["alice"] = target("alice", 1, protected=True)
        token = self.live["alice"]["invocation"]
        self.confirmed.add(token)
        code = self.save()
        self.confirmed.clear()
        self.command("pilot", code, "--idle", "alice", error="maintenance_deferred")
        self.confirmed.add(token)
        self.command("pilot", code, "--idle", "alice")
        token = self.live["alice"]["invocation"]
        self.confirmed.add(token)
        self.command("verify", code, "alice", "--confirm", token)

        def late_failure(*args, **kwargs):
            self.reasons["alice"] = ["relay_failed"]
            return self.install(*args, **kwargs)

        self.apply.side_effect = late_failure
        self.command("apply", code, "--idle", "bob", error="maintenance_deferred")
        self.assertEqual(self.effects, ["alice"])

    def test_uid_collision_vetoes_restore_without_forward_approval(self):
        code, _ = self.pilot()
        self.command("revoke", code)
        rows, warnings = self.scan(None, None)
        rows["alice"]["shared_uid"] = True
        with patch.object(plan, "scan", return_value=(rows, warnings)):
            self.command("rollback", code, "--idle", "alice", error="maintenance_deferred")
        self.assertEqual(self.effects, ["alice"])
        self.command("resume", code, "--idle", "alice")
        self.assertEqual(self.effects, ["alice", "-alice"])

    def test_revoking_before_pilot_leaves_no_work(self):
        code = self.save()
        self.assertEqual(self.command("revoke", code)["state"], "cancelled")
        self.assertEqual(self.command("status", "--attention")["plans"], [])
        self.command("resume", code, "--idle", "alice", error="maintenance_approval")
        self.assertFalse(self.effects)
