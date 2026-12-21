"""Drive real Git, CLI, receipts and signed proof over a deterministic fleet."""
import contextlib
import io
import json
from pathlib import Path
import secrets
import shlex
import tempfile
import time
import unittest
from unittest.mock import patch

from buzz_server import charter, charter_deployment as deployment, cli, identity, profile
from buzz_server.errors import Error
from buzz_server.storage import Store, atomic, read_json, write_json
from test_charter_sources import git


class CharterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.owner, cls.agent = identity.generate(), identity.generate()

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root / "state")
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-b", "main")
        self.path = self.root / "approved.json"
        self.exception = self.root / "private.md"
        atomic(self.exception, b"SYNTHETIC-PRIVATE")
        self.state = {}
        self.doc = {"version": 1, "repository": str(self.repo), "branch": "main",
                    "shared": ["shared.md"], "roles": {"writer": ["w.md"], "editor": ["e.md"]}, "agents": {}}
        for index, ident in enumerate(("alice", "bob", "eve"), start=1):
            self.doc["agents"][ident] = {"role": "writer" if index == 1 else "editor",
                                        "owner": self.owner[1], "check": f"Sample-{ident}"}
            self.state[ident] = {
                "id": ident, "identity": self.agent[1] if index == 1 else str(index) * 64,
                "revision": 1, "account": "acct-" + ident, "uid": 5000 + index, "harness": "pi",
                "protected": index == 1, "fingerprint": "a" * 64, "desired": "stopped" if index == 3 else "running",
                "invocation": None if index == 3 else secrets.token_hex(16), "charter": False,
                "prompt": None, "credential": None, "previous": None, "previous_credential": None}
        self.doc["agents"]["alice"]["local"] = str(self.exception)
        (self.repo / "w.md").write_text("write")
        (self.repo / "e.md").write_text("edit")
        self.commit("SYNTHETIC-RULE")
        self.effects = []
        self.interrupt = self.failure = None
        self.enterContext(patch.object(cli.release, "before_command", side_effect=AssertionError("update offer")))
        self.enterContext(patch.object(deployment, "snapshot", side_effect=self.snapshot))
        self.enterContext(patch.object(deployment, "apply", side_effect=self.install))
        self.enterContext(patch.object(deployment, "rollback", side_effect=self.restore))
        self.enterContext(patch.object(deployment, "verify", side_effect=self.inspect))
        self.enterContext(patch("buzz_server.profile.post", side_effect=AssertionError("network")))

    def commit(self, rule):
        (self.repo / "shared.md").write_text(rule)
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "shared rule")
        self.doc["commit"] = git(self.repo, "rev-parse", "HEAD")
        write_json(self.path, self.doc)

    def snapshot(self, store, ident):
        if ident not in self.state:
            raise Error("unavailable", "Synthetic unavailable target.")
        return self.state[ident].copy()

    def inspect(self, store, before, text, revision, **kwargs):
        current = self.snapshot(store, before["id"])
        self.assertTrue(deployment.selected(before, current, revision, running=kwargs.get("running", False)))
        return current

    def install(self, store, before, text, revision, *, authorize, **kwargs):
        ident = before["id"]
        current = self.state[ident]
        if deployment.selected(before, current, revision):
            return current.copy()
        self.assertEqual(current, before)
        authorize()
        if self.failure == ident:
            raise Error("start_unverified", "Check service.")
        self.effects.append(("apply", ident, text))
        current.update(prompt=revision, previous=before["prompt"], previous_credential=before["credential"],
                       credential=secrets.token_hex(32), charter=True)
        if before["invocation"]:
            current["invocation"] = secrets.token_hex(16)
        if self.interrupt == ident:
            self.interrupt = None
            raise KeyboardInterrupt
        return current.copy()

    def restore(self, store, before, text, revision, **kwargs):
        ident = before["id"]
        if self.state[ident]["prompt"] == revision:
            self.effects.append(("restore", ident, text))
            self.state[ident] = before.copy()
            if self.interrupt == ident:
                self.interrupt = None
                raise KeyboardInterrupt
        return self.state[ident].copy()

    def call(self, *args, error=None, human=False, operation="charter"):
        out, err = io.StringIO(), io.StringIO()
        argv = ["--state-dir", str(self.store.root), *([] if human else ["--json"]), "charter", *map(str, args)]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv)
        self.assertEqual(rc, int(bool(error)), err.getvalue())
        self.assertEqual((out if error else err).getvalue(), "")
        raw = (err if error else out).getvalue()
        for secret in ("SYNTHETIC", "Sample-alice", "Sample-bob", str(self.exception), str(self.path), self.owner[0]):
            self.assertNotIn(secret, raw)
        if human:
            return raw
        response = json.loads(raw)
        self.assertEqual((response["schema_version"], response["operation"], response["ok"]), (1, operation, not error))
        if error:
            self.assertEqual(response["error"]["code"], error, raw)
            return response["error"]
        return response["data"]

    def plan(self):
        return self.call("plan", self.path, "--pilot", "alice")["plan"]

    def answer(self, code, *, wrong=False):
        row = self.call("status", code)["agents"][0]
        now = int(time.time())
        token = row["challenge"]
        mention = profile.signed_event(*self.owner, 9, "Charter check " + token,
                                       [["h", "room"], ["p", self.agent[1]]], now)
        reply = profile.signed_event(*self.agent, 9, ("Other" if wrong else "Sample-alice") + " " + token,
                                     [["h", "room"], ["e", mention["id"], "", "reply"]], now)
        events = self.root / "events"
        write_json(events, [mention, reply])
        return self.call("verify", code, "alice", "--events", events, error="charter_mismatch" if wrong else None)

    def pilot(self):
        code = self.plan()
        self.call("pilot", code, "--idle")
        self.answer(code)
        return code

    def test_one_shared_change_two_roles_exception_and_offline_reversal(self):
        self.assertIn("REVIEWED_FULL_COMMIT", self.call("example", human=True))
        before = set(self.store.root.iterdir())
        preview = self.call("preview", self.path, human=True)
        self.assertIn("shared shared.md → role w.md → private exception", preview)
        self.assertIn("2 to restart", preview)
        self.assertEqual(set(self.store.root.iterdir()), before)
        code = self.plan()
        self.assertIn(code, self.call("status", human=True))
        self.assertIn("pilot " + code, self.call("status", code, human=True))
        copy = Path(self.call("review", code, "alice")["file"])
        self.assertEqual(copy.stat().st_mode & 0o777, 0o600)
        self.assertEqual(copy.read_text(), "SYNTHETIC-RULE\n\nwrite\n\nSYNTHETIC-PRIVATE")
        copy.write_text("ignored")
        self.call("pilot", code, error="charter_idle")
        self.call("apply", code, "--idle", error="pilot_unverified")
        self.assertFalse(self.effects)
        hint = self.call("pilot", code, "--idle", human=True)
        message, = [s.strip() for s in hint.splitlines() if s.strip().startswith("buzz messages send ")]
        challenge = self.call("status", code)["agents"][0]["challenge"]
        self.assertEqual(shlex.split(message), ["buzz", "messages", "send", "--channel", "$CHANNEL_ID",
                                               "--mention", self.agent[1], "--content", "Charter check " + challenge])
        self.call("apply", code, "--idle", error="pilot_unverified")
        self.assertEqual(self.effects, [("apply", "alice", "SYNTHETIC-RULE\n\nwrite\n\nSYNTHETIC-PRIVATE")])
        self.answer(code)
        rows = self.call("apply", code, "--idle")["agents"]
        self.assertEqual([r["behavior"] for r in rows], ["verified", "unknown", "unknown"])
        self.assertEqual([r["loading"] for r in rows], ["worker_ready", "worker_ready", "unknown"])
        self.assertEqual(rows[2]["service"], "stopped")
        self.assertEqual(self.effects[-1][2], "SYNTHETIC-RULE\n\nedit")
        self.assertEqual(self.call("preview", self.path)["pilots"], [])
        self.commit("SYNTHETIC-NEW")
        self.assertEqual(len(self.effects), 3)
        rows = self.call("preview", self.path)["agents"]
        self.assertEqual([r["layers"] for r in rows], [["shared"]] * 3)
        self.assertEqual(rows[0]["local"], "preserved")
        second = self.pilot()
        self.call("apply", second, "--idle")
        self.assertIn("SYNTHETIC-PRIVATE", self.effects[3][2])
        self.repo.rename(self.root / "unavailable")
        self.path.unlink()
        self.exception.unlink()
        with patch.object(charter.charter_sources, "load", side_effect=AssertionError("Git during rollback")):
            self.interrupt = "bob"
            self.call("rollback", second, "--idle", error="interrupted")
            rows = self.call("rollback", second, "--idle")["agents"]
        self.assertEqual([i for _, i, _ in self.effects[-3:]], ["eve", "bob", "alice"])
        self.assertTrue(all(r["installation"] == "restored" for r in rows))
        self.assertEqual(self.call("status", code)["approval"], "unknown")

    def test_approval_and_target_rechecked_before_resume_without_duplicate_switch(self):
        code = self.pilot()
        self.interrupt = "bob"
        self.call("apply", code, "--idle", error="interrupted")
        rows = self.call("status", code)["agents"]
        self.assertEqual([r["step"] for r in rows], ["installed", "applying", "untouched"])
        atomic(self.exception, b"new")
        self.call("resume", code, "--idle", error="charter_changed")
        atomic(self.exception, b"SYNTHETIC-PRIVATE")
        self.state["eve"]["revision"] += 1
        self.call("resume", code, "--idle", error="charter_drift")
        self.state["eve"]["revision"] -= 1
        self.call("resume", code, "--idle")
        self.assertEqual([i for _, i, _ in self.effects], ["alice", "bob", "eve"])

    def test_failed_or_expired_check_and_changed_invocation_close_gate(self):
        code = self.pilot()
        self.call("challenge", code, "alice")
        self.answer(code, wrong=True)
        self.assertEqual(self.call("status", code)["agents"][0]["behavior"], "failed")
        self.call("apply", code, "--idle", error="pilot_unverified")
        self.call("challenge", code, "alice")
        self.answer(code)
        with patch("time.time", return_value=int(time.time()) + charter.FRESH):
            self.call("apply", code, "--idle", error="pilot_unverified")
        self.state["alice"]["invocation"] = "b" * 32
        self.call("apply", code, "--idle", error="charter_drift")
        self.assertEqual(self.call("status", code)["agents"][0]["behavior"], "unknown")
        self.assertEqual(len(self.effects), 1)

    def test_requested_second_check_also_blocks_widening_after_interruption(self):
        code = self.pilot()
        self.failure = "eve"
        self.call("apply", code, "--idle", error="start_unverified")
        self.failure = None
        with patch.object(charter.charter_proof, "verify", side_effect=Error("charter_mismatch", "Mismatch.")):
            self.call("verify", code, "bob", "--query", error="charter_mismatch")
        self.call("resume", code, "--idle", error="charter_check")
        self.call("challenge", code, "bob")
        self.call("resume", code, "--idle", error="charter_check")
        self.assertEqual(len(self.effects), 2)
        with patch.object(charter.charter_proof, "verify", return_value="a" * 64):
            self.call("verify", code, "bob", "--query")
        self.call("resume", code, "--idle")
        self.assertEqual(len(self.effects), 3)

    def test_interrupted_between_rollbacks_and_moved_branch_are_visible(self):
        code = self.pilot()
        self.call("apply", code, "--idle")
        (self.repo / "shared.md").write_text("revised")
        git(self.repo, "commit", "-am", "moved")
        self.assertEqual(self.call("status", code)["approval"], "changed")
        save = charter.Rollout.save

        def disconnect(journal):
            save(journal)
            if journal.entries["eve"]["step"] == "reverted":
                raise KeyboardInterrupt

        with patch.object(charter.Rollout, "save", disconnect):
            self.call("rollback", code, "--idle", error="interrupted")
        self.assertIn(f"charter rollback {code} --idle", self.call("status", code, human=True))
        self.call("rollback", code, "--idle")
        self.assertEqual([name for _, name, _ in self.effects[-3:]], ["eve", "bob", "alice"])

    def test_failed_pilot_and_offline_status_never_advance(self):
        code = self.plan()
        self.failure = "alice"
        self.call("pilot", code, "--idle", error="start_unverified")
        rows = self.call("status", code)["agents"]
        self.assertEqual(rows[0]["failure"], "start_unverified")
        self.assertEqual(rows[1]["step"], "untouched")
        self.call("apply", code, "--idle", error="pilot_unverified")
        self.failure = None
        self.call("resume", code, "--idle")
        self.assertEqual(len(self.effects), 1)
        del self.state["alice"]
        self.assertEqual(self.call("status", code)["agents"][0]["service"], "unknown")
        self.assertEqual(self.call("preview", self.path)["agents"][0]["step"], "blocked")
        self.call("plan", self.path, "--pilot", "bob", error="charter_blocked")

    def test_local_removal_is_explicit_and_identical_assemblies_are_skipped(self):
        self.call("apply", self.pilot(), "--idle")
        del self.doc["agents"]["alice"]["local"]
        write_json(self.path, self.doc)
        self.call("plan", self.path, "--pilot", "alice", error="charter_local")
        plan = self.call("plan", self.path, "--pilot", "alice", "--remove-local", "alice")
        self.assertEqual(plan["order"], ["alice"])
        self.assertEqual(plan["agents"][1]["step"], "unchanged")

    def test_private_plan_binding_receipt_corruption_and_unknown_actions(self):
        self.call("status", "../secret", error="usage", operation="unknown")
        self.call("plan", self.path, "--pilot", "eve", error="pilot_required")
        code = self.plan()
        directory = self.store.root / "rollouts" / code
        for name in ("plan.json", "receipt.json"):
            path = directory / name
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            raw = path.read_bytes()
            write_json(path, {**read_json(path), "extra": "SYNTHETIC"})
            self.call("pilot", code, "--idle", error="rollout_record")
            atomic(path, raw)
        self.assertFalse(self.effects)

    def test_agent_keys_and_dedicated_accounts_must_be_distinct(self):
        for field in ("identity", "uid"):
            with patch.dict(self.state["bob"], {field: self.state["alice"][field]}):
                self.call("plan", self.path, "--pilot", "alice", error="charter_blocked")

    def test_later_manual_start_can_be_checked_without_changing_planned_state(self):
        code = self.pilot()
        self.call("apply", code, "--idle")
        self.state["eve"].update(invocation="a" * 32, desired="running")
        with patch.object(charter.charter_proof, "verify", return_value="c" * 64):
            self.call("challenge", code, "eve")
            self.call("verify", code, "eve", "--query")
        eve = self.call("status", code)["agents"][2]
        self.assertEqual((eve["prior_state"], eve["service"], eve["behavior"]), ("stopped", "running", "verified"))
        self.assertEqual(len(self.effects), 3)
