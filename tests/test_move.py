"""Only synthetic Desktop records, NSS and systemd responses. No sudo or SSH."""
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
import io
import json
import os
import subprocess
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from buzz_server import adoption_record, cli, move, recovery_record
from buzz_server.storage import atomic, read_json, write_json


class MoveTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = self.root / "state"
        self.home = self.root / "desktop"
        self.agents = self.home / ".local/share/xyz.block.buzz.app/agents"
        self.agents.mkdir(parents=True, mode=0o700)
        self.registry = self.agents / move.REGISTRY
        self.fence = self.agents / move.FENCE
        # BIP-340 generator point (synthetic scalar 1).
        self.key = f"{1:064x}"
        self.pub = "79be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798"
        self.record = {"acp_command": "buzz-acp", "mcp_command": "", "turn_timeout_seconds": 320,
                       "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z",
                       "pubkey": self.pub, "name": "Fixture", "private_key_nsec": "nsec1" + "q" * 51 + "smhltgl",
                       "relay_url": "wss://relay.example.test", "agent_command": "goose", "agent_args": ["acp"],
                       "runtime": "goose", "backend": {"type": "local"}, "system_prompt": "SYNTHETIC-PRIVATE",
                       "respond_to": "allowlist", "respond_to_allowlist": ["ef" * 32]}
        write_json(self.registry, [self.record])
        self.owner = self.root / "owner"
        atomic(self.owner, b"ab" * 32)
        self.work = self.root / "recovery-note.txt"
        atomic(self.work, b"SYNTHETIC-WORK")
        self.challenge = self.root / "challenge"
        atomic(self.challenge, b"C" * 32)
        self.plan = self.root / "plan.json"
        self.destination = ["destination", "fixture", "--account", "worker", "--check-as-account",
                            "--challenge", self.challenge]
        self.common = ["--home", self.home, "--destination", self.plan, "--work-file", self.work,
                       "--owner-file", self.owner]
        self.enterContext(patch.object(move, "account", return_value=SimpleNamespace(
            pw_name="worker", pw_uid=20001, pw_gid=20001, pw_dir="/home/worker")))
        self.enterContext(patch.object(move, "destination_id", return_value="a" * 64))
        self.run = self.enterContext(patch("buzz_server.account_commands.run", side_effect=self.system))
        self.enterContext(patch.object(move, "offline", return_value=True))
        write_json(self.plan, self.invoke(*self.destination))

    def system(self, argv, **kwargs):
        if argv[0] == "/usr/bin/systemctl":
            self.assertEqual(argv[1:3], ["--system", "show"])
            return SimpleNamespace(returncode=0, stdout=(
                b"LoadState=not-found\nDropInPaths=\nFragmentPath=\nActiveState=inactive\nMainPID=0\nControlGroup=\n"))
        self.assertEqual(argv[:5], ["/usr/bin/sudo", "--non-interactive", "--user=#20001", "--group=#20001", "--"])
        self.assertIn(move.CHECK_TARGET, argv[-1])
        if kwargs["input"] is not None:
            self.assertEqual(kwargs["input"], sha256(self.work.read_bytes()).digest())
            return SimpleNamespace(returncode=0, stdout=b"staged\n")
        return SimpleNamespace(returncode=0, stdout=b"vacant\n")

    def invoke(self, *args, ok=True):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = cli.main(["--json", "--state-dir", str(self.state), "move", *map(str, args)])
        self.assertEqual(result, 0 if ok else 1, err.getvalue())
        self.assertFalse((err if ok else out).getvalue())
        output = (out if ok else err).getvalue()
        for secret in ("SYNTHETIC-", self.pub, self.record["private_key_nsec"], self.key, "ab" * 32, "ef" * 32):
            self.assertNotIn(secret, output)
        return json.loads(output)

    def test_unprivileged_target_probe_checks_siblings_and_work_digest(self):
        home = self.home
        data = home / ".local/share/buzz-server-managed/abc/fixture"
        (home / ".local").chmod(0o700)
        (home / ".local/share").chmod(0o700)

        def probe(digest=None):
            argv = ["probe", os.getuid(), os.getgid(), str(home), str(data), digest is not None]
            source = "import sys\nsys.argv = " + repr(argv) + "\n" + move.CHECK_TARGET
            return subprocess.run(["/usr/bin/python3", "-IB", "-c", source], input=digest or b"",
                                  capture_output=True, timeout=5).stdout

        self.assertEqual(probe(), b"vacant\n")
        sibling = data.parent / "other"
        for directory in (data.parent.parent, data.parent, sibling):
            directory.mkdir(mode=0o700)
        self.assertFalse(probe())
        sibling.rmdir()
        for directory in (data, data / "state", data / "state/agents", data / "state/agents/fixture"):
            directory.mkdir(mode=0o700)
        path = data / "state/agents/fixture/work/recovery-note.txt"
        digest = sha256(self.work.read_bytes()).digest()
        self.assertFalse(probe(digest))
        atomic(path, self.work.read_bytes())
        self.assertFalse(probe())
        self.assertFalse(probe(b"x" * 32))
        self.assertEqual(probe(digest), b"staged\n")

    def test_read_only_preview_and_conflicts(self):
        before = self.registry.read_bytes()
        data = self.invoke("preview", *self.common)["data"]
        self.assertFalse(data["ready_for_fence"])
        self.assertIsNone(data["approval"])
        self.assertIn("memory", data["excluded"])
        self.assertIn("work/recovery-note.txt", data["moves"])
        self.assertEqual(before, self.registry.read_bytes())
        self.assertFalse(self.fence.exists())
        self.assertFalse(self.state.exists())
        self.assertEqual(self.run.call_count, 2)
        (self.state / "agents/fixture").mkdir(parents=True)
        self.invoke(*self.destination, ok=False)
        self.assertEqual(self.run.call_count, 2)

    def test_reject_unsupported_ambiguous_or_live(self):
        for changes in ({"private_key_nsec": ""}, {"runtime_pid": 44}, {"agent_command": "other"},
                        {"backend": {"type": "provider"}}, {"auth_tag": "unsupported"},
                        {"respond_to": "selected"},
                        {"pubkey": "bb" * 32}, {"env_vars": {"PRIVATE": "SYNTHETIC-PRIVATE"}}):
            with self.subTest(fields=list(changes)):
                write_json(self.registry, [{**self.record, **changes}])
                self.invoke("preview", *self.common, "--offline", ok=False)
        write_json(self.registry, [self.record, self.record])
        self.invoke("preview", *self.common, ok=False)
        write_json(self.registry, [self.record])
        atomic(self.agents / "agent-pids/stale", b"1")
        self.invoke("preview", *self.common, ok=False)
        self.assertFalse(self.fence.exists())

    def test_changed_work_or_missing_stop_proof(self):
        approval = self.invoke("preview", *self.common, "--offline")["data"]["approval"]
        fence = ["fence", *self.common, "--offline", "--approve", approval]
        with patch.object(move, "offline", return_value=False):
            self.invoke(*fence, ok=False)
        atomic(self.work, b"changed")
        self.invoke(*fence, ok=False)
        self.assertTrue(self.registry.exists())
        self.assertFalse(self.fence.exists())

    def test_accept_dispatch_refuses_foreign_ticket_without_host_effects(self):
        backup = self.root / "operator"
        write_json(backup / "ticket.json", {"id": "other"})
        atomic(backup / "config.json", b"{}")
        self.run.reset_mock()
        result = self.invoke("accept", "fixture", "--account", "worker", "--backup", backup,
                             "--challenge", self.challenge, ok=False)
        self.assertEqual(result["error"]["code"], "move_refused")
        self.run.assert_not_called()
        self.assertFalse(self.state.exists())
        self.assertFalse(self.fence.exists())

    def staged_move(self):
        approval = self.invoke("preview", *self.common, "--offline")["data"]["approval"]
        self.invoke("fence", *self.common, "--offline", "--approve", approval)
        return ["accept", "fixture", "--account", "worker", "--backup", self.fence / "operator",
                "--challenge", self.challenge]

    def test_retained_adoption_reserves_id_account_and_known_key_without_a_binding(self):
        accept = self.staged_move()
        config = {**read_json(self.fence / "operator/config.json"), "provider": {"kind": "pi-managed"},
                  "harness": {"kind": "pi", "command": "/usr/local/bin/pi-acp"}}
        for ident, account, key in (("fixture", "other", "cd" * 32),
                                    ("other", "worker", "cd" * 32), ("other", "other", self.pub)):
            with self.subTest(ident=ident, account=account):
                self.state = self.root / f"state-{ident}-{account}"
                store = move.Store(self.state)
                receipt = adoption_record.Receipt.new(store, {
                    "id": ident, "account": account, "uid": 20001 if account == "worker" else 20002,
                    "home": f"/home/{account}", "host": "ad" * 32, "identity": key, "config": config,
                    "channel": "c9e8c578-d9bc-40bd-8c60-773e86e9a180", "prompt_sha256": "12" * 32,
                    "source_harness": "goose"})
                receipt.mark("abandoning", abandonment={"origin": "reserving", "reserved": True,
                                                       "bound": False, "published": False, "staged": False})
                receipt.mark("abandoned")
                # Only accept has the public identity from the fenced backup.
                self.invoke(*self.destination, ok=key == self.pub)
                self.run.reset_mock()
                self.assertIn("adopt status", self.invoke(*accept, ok=False)["error"]["message"])
                self.run.assert_not_called()
                self.assertFalse((self.state / "moves").exists() or (self.state / "accounts").exists())
                self.assertTrue(adoption_record.pending(store, ident))

    def test_recovery_reserved_during_target_probe_prevents_move_intent(self):
        accept = self.staged_move()
        store = move.Store(self.state)
        current = recovery_record.current_path(store, "fixture")

        def reserve(*_):
            attempt = "ed" * 16
            write_json(current, {"attempt": attempt})
            write_json(current.parent / attempt / "receipt.json",
                       {"id": "fixture", "step": "reserving", "attempt": attempt})

        with patch.object(move, "check_target", side_effect=reserve):
            self.assertEqual(self.invoke(*accept, ok=False)["error"]["code"], "recovery_refused")
        self.invoke(*self.destination, ok=False)
        self.assertFalse((self.state / "moves").exists())

    def test_bound_setup_cannot_be_claimed_as_an_interrupted_move(self):
        accept = self.staged_move()
        bindings = move.Bindings(move.Store(self.state))
        with patch("buzz_server.accounts.account", move.account):
            bindings.reserve("fixture", "worker")
            atomic(bindings.root / "fixture.setup-stage", b"SYNTHETIC-PRIVATE")
            self.run.reset_mock()
            self.assertEqual(self.invoke(*accept, ok=False)["error"]["code"], "already_exists")
            self.run.assert_not_called()
        self.assertFalse((self.state / "moves").exists())

    def test_interruption_between_reservation_and_first_manifest(self):
        accept = self.staged_move()
        execute = cli.execute
        restores = []

        def restore(args):
            if args.operation != "create":
                return execute(args)
            restores.append(args.expect_identity)
            return {"identity": self.pub, "desired": "stopped"}

        bindings = move.Bindings(move.Store(self.state))
        with (patch("buzz_server.accounts.account", move.account),
              patch.object(cli, "execute", side_effect=restore)):
            bindings.reserve("fixture", "worker")
            self.assertTrue(self.invoke(*accept)["data"]["identity_preserved"])
            intent = self.state / "moves/fixture.json"
            original = intent.read_bytes()
            self.assertTrue(self.invoke(*accept)["data"]["identity_preserved"])
            self.assertEqual(intent.read_bytes(), original)
            atomic(bindings.root / "fixture.unit-operation.json", b"{}")
            self.assertEqual(self.invoke(*accept, ok=False)["error"]["code"], "move_refused")
            self.assertEqual(restores, [self.pub, self.pub])

    def test_offline_fence_and_verified_rollback(self):
        original = self.registry.read_bytes()
        approval = self.invoke("preview", *self.common, "--offline")["data"]["approval"]
        self.invoke("fence", *self.common, "--offline", "--approve", approval)
        self.assertFalse(self.registry.exists())
        self.assertEqual((self.fence / move.REGISTRY).read_bytes(), original)
        target = self.fence / "target"
        operator = self.fence / "operator"
        ticket = operator / "ticket.json"
        self.assertEqual((target / "identity.key").read_text(), self.key)
        self.assertEqual((target / "work/recovery-note.txt").read_bytes(), self.work.read_bytes())
        self.assertEqual((operator / "prompt.txt").read_text(), self.record["system_prompt"])
        self.assertEqual(read_json(operator / "config.json")["sender_policy"]["allowlist"], ["ef" * 32])
        for path in self.fence.rglob("*"):
            self.assertEqual(path.stat().st_mode & 0o077, 0)
        accept = ["accept", "fixture", "--account", "worker", "--backup", operator, "--challenge", self.challenge]
        execute = cli.execute

        def restore(args):
            if args.operation != "create":
                return execute(args)
            self.assertEqual(args.account, "worker")
            self.assertEqual(args.expect_identity, self.pub)
            self.assertEqual(args._move_ticket, sha256(ticket.read_bytes()).hexdigest())
            self.assertEqual(read_json(args.config)["prompt_file"], str(operator / "prompt.txt"))
            return {"identity": self.pub, "desired": "stopped"}

        with patch.object(move.Commands, "target", return_value=b""):
            self.invoke(*accept, ok=False)
        with patch.object(cli, "execute", side_effect=restore):
            self.assertTrue(self.invoke(*accept)["data"]["identity_preserved"])
            destination_record = self.state / "moves" / "fixture.json"
            self.assertFalse(read_json(destination_record)["released"])
            self.assertEqual(read_json(destination_record)["ticket"], sha256(ticket.read_bytes()).hexdigest())
            # A crash before binding reserves the ID for the original ticket.
            self.invoke(*self.destination, ok=False)
            store = move.Store(self.state, create=False)
            with self.assertRaisesRegex(move.Error, "reserved by a move"):
                move.guard_creation(store, "fixture")
            with self.assertRaisesRegex(move.Error, "reserved by a move"):
                move.guard_creation(store, "fixture", move_ticket="00" * 32)
            move.guard_creation(store, "fixture", move_ticket=sha256(ticket.read_bytes()).hexdigest())
            self.assertTrue(self.invoke(*accept)["data"]["identity_preserved"])
            atomic(operator / "prompt.txt", b"changed")
            self.invoke(*accept, ok=False)
        receipt = self.root / "receipt"
        rollback = ["rollback", "--home", self.home, "--offline", "--receipt", receipt]
        write_json(receipt, {"operation": "move", "schema_version": 1, "ok": True, "data": {
            "retired": True, "ticket": sha256(ticket.read_bytes()).hexdigest(), "opening": "aa" * 32}})
        self.invoke(*rollback, ok=False)
        release = ["release", "fixture", "--ticket", ticket, "--challenge", self.challenge]
        doc = {"phase": "deleted", "desired": "stopped", "identity": self.pub}
        with (patch.object(move.Bindings, "load"), patch.object(move.account_lifecycle, "load", return_value=doc),
              patch.object(move.account_lifecycle, "Lifecycle") as lifecycle):
            supervisor = lifecycle.return_value.supervisor
            supervisor.detached.return_value = False
            self.invoke(*release, ok=False)
            self.assertFalse(self.registry.exists())
            supervisor.detached.return_value = True
            write_json(receipt, self.invoke(*release))
            self.assertTrue(read_json(destination_record)["released"])
        self.invoke(*rollback)
        self.assertEqual(self.registry.read_bytes(), original)
        self.invoke(*rollback, ok=False)
