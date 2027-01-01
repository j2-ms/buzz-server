"""Private operator preparation on empty state. No target, key transfer or network."""
from contextlib import chdir, redirect_stdout, redirect_stderr
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import shlex
import stat
import tempfile
import unittest
from unittest.mock import patch

from buzz_server import cli, inputs, release, terminal
from buzz_server.errors import Error
from buzz_server.storage import atomic, read_json
import test_account_cli
import test_adoption
import test_update_pty
from test_charter_sources import git


OWNER = "ab" * 32
PEER = "ef" * 32
RELAY = "wss://relay.example.test"
SECRET = "SYNTHETIC-PRIVATE"
CONTENT = (SECRET + " instructions 🌱\n").encode()


class InputTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.root / "approved"
        self.output = self.root / "new input's"
        self.target = self.root / "elsewhere"
        self.transfer = self.root / "transfer"
        self.state = self.root / "uninitialized"
        atomic(self.source, CONTENT)
        self.base = ("prepare", "assistant", "--owner", OWNER, "--relay", RELAY, "--output", self.output)
        self.local = (*self.base, "--prompt", self.source)

    def call(self, *args, success=True, structured=True):
        argv = ["--state-dir", str(self.state), "inputs", *map(str, args)]
        if structured:
            argv.insert(0, "--json")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), patch.object(release, "before_command") as update:
            result = cli.main(argv)
        update.assert_not_called()
        stdout, stderr = out.getvalue(), err.getvalue()
        self.assertNotIn(SECRET, stdout + stderr)
        self.assertNotIn(PEER, stdout + stderr)
        self.assertNotIn("\033", stdout + stderr)
        self.assertFalse(self.state.exists())
        self.assertEqual(result, 0 if success else 1, stderr)
        self.assertEqual(stderr if success else stdout, "")
        text = stdout if success else stderr
        if not structured:
            return text
        response = json.loads(text)
        self.assertEqual(response["schema_version"], 1)
        self.assertIs(response["ok"], success)
        self.assertEqual(response["operation"], "inputs")
        return response["data" if success else "error"]

    def transfer_set(self, *args):
        prepared = self.call(*self.local, *args)
        result = self.call("export", self.output, "--output", self.transfer, "--check", prepared["check"])
        self.assertEqual(result["check"], sha256(self.transfer.read_bytes()).hexdigest())
        self.assertEqual(stat.S_IMODE(self.transfer.stat().st_mode), 0o600)
        self.assertNotIn(str(self.root), self.transfer.read_text())
        return ("import", self.transfer, "--output", self.target, "--check", result["check"])

    def test_new_set_has_exact_bytes_private_modes_and_copyable_next_step(self):
        result = self.call(*self.local, "--prompt-sha256", sha256(CONTENT).hexdigest())
        self.assertEqual(result["prompt_bytes"], len(CONTENT))
        self.assertIn("memory_enabled", result["defaults"])
        self.assertEqual(result["sender_policy"], {"mode": "owner-only", "allowlist_count": 0})
        self.assertEqual(result["profile"], {"name": "assistant", "about": "", "avatar": ""})
        self.assertEqual(shlex.split(result["next"])[-1], str(self.output / "pi.json"))
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o700)
        self.assertEqual(len(list(self.output.iterdir())), 3)
        for path in self.output.iterdir():
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(path.stat().st_uid, os.getuid())
        candidate, text = inputs.load_pi(result["config_path"], ident="assistant", purpose="create")
        self.assertEqual(text.encode(), CONTENT)
        self.assertEqual(Path(candidate["prompt_file"]).read_bytes(), CONTENT)
        self.assertNotIn(SECRET, (self.output / inputs.RECEIPT).read_text())
        human = self.call("verify", self.output, "--check", result["check"], structured=False)
        for value in ("Public name (default)", "owner-only", "channel (default)", "on (default)",
                      "same-owner", "SHA-256", "Next"):
            self.assertIn(value, human)
        self.assertIn("  " + result["next"], human.splitlines())

    def test_review_preserves_exact_public_values_before_saving(self):
        host = "relay." + "community." * 7 + "example.test"
        name = "Scout  🌱  京都"
        about = "Shade  garden\nLocal\tadvice for café owners"
        avatar = "https://images.example.test/" + "garden/" * 9 + "scout.png"
        args = ("prepare", "assistant", "--owner", OWNER, "--relay", "wss://" + host, "--output", self.output,
                "--prompt", self.source, "--name", name, "--about", about, "--avatar", avatar)
        for width in (44, 80):
            with (self.subTest(width=width), patch.dict(os.environ, TERM="dumb", COLUMNS=str(width)),
                  patch.object(terminal, "interactive", return_value=True),
                  patch.object(terminal, "ask", return_value=""), patch.object(terminal, "confirm", return_value=False)):
                lines = self.call(*args, structured=False).splitlines()
                for label, value in (("Relay host", host), ("Public name (chosen)", name),
                                     ("About (chosen)", json.dumps(about, ensure_ascii=False)),
                                     ("Avatar (chosen)", avatar)):
                    self.assertEqual(lines[lines.index(label) + 1], value)
                self.assertFalse(self.output.exists())
        saved = self.call(*args)
        self.assertEqual(saved["relay_host"], host)
        self.assertEqual(saved["profile"], {"name": name, "about": about, "avatar": avatar})

    def test_adoption_export_can_relocate_without_git_or_private_sources(self):
        additional = self.root / "restrictions"
        keys = self.root / "keys"
        atomic(additional, b"SYNTHETIC-PRIVATE\n")
        atomic(keys, (PEER + "\n").encode())
        args = self.transfer_set("--for", "adopt", "--name", "Public name", "--about", "Line one\nLine two",
                                 "--avatar", "https://images.example.test/agent", "--senders", "allowlist",
                                 "--allowlist", keys, "--sessions", "thread", "--memory", "off", "--add", additional)
        for path in (self.source, additional, keys):
            path.unlink()
        with patch("buzz_server.charter_sources._Git", side_effect=AssertionError):
            data = self.call(*args)
            self.assertEqual(self.call("verify", self.target)["check"], data["check"])
        self.assertEqual(data["defaults"], [])
        self.assertFalse(data["memory_enabled"])
        self.assertEqual(data["sender_policy"]["allowlist_count"], 1)
        self.assertEqual(data["session_policy"], "thread")
        self.assertIn("adopt compare", data["next"])
        self.assertIn("adopt_preview", data["unchecked"])
        config, text = inputs.load_pi(data["config_path"], ident="assistant", purpose="adopt")
        self.assertEqual(Path(config["prompt_file"]).parent, self.target)
        self.assertEqual(text.encode(), CONTENT + b"\n\nSYNTHETIC-PRIVATE\n")
        self.assertIn("adopt preview", self.call("verify", self.target, structured=False))

    def test_pinned_git_uses_only_the_approved_objects_and_private_additions(self):
        repo = self.root / "clone"
        repo.mkdir()
        git(repo, "init", "-b", "main")
        (repo / "rules").write_bytes(b"rule\n")
        (repo / "role").write_bytes(b"role")
        git(repo, "add", "--all")
        git(repo, "commit", "-m", "reviewed")
        commit = git(repo, "rev-parse", "HEAD")
        (repo / "rules").write_bytes(b"unapproved")
        base = (*self.base, "--repository", repo, "--branch", "main", "--file", "rules", "--file", "role")
        self.call(*base, "--commit", "0" * 40, success=False)
        self.call(*base, "--commit", commit, "--file", "../outside", success=False)
        self.call(*base, "--commit", commit, "--add", repo / "rules", success=False)
        result = self.call(*base, "--commit", commit, "--add", self.source)
        self.assertEqual(result["origin"]["commit"], commit)
        self.assertEqual(inputs.load_pi(result["config_path"])[1].encode(), b"rule\n\n\nrole\n\n" + CONTENT)
        self.call("export", self.output, "--output", self.transfer)
        repo.rename(self.root / "unavailable")
        self.source.unlink()
        self.call("import", self.transfer, "--output", self.target, "--check", result["check"])

    def test_untrusted_input_does_not_escape_in_errors_or_select_a_path(self):
        args = self.transfer_set()
        package = self.transfer.read_bytes()
        atomic(self.transfer, package.replace(b"instructions", b"tamper"))
        self.call(*args, success=False)
        for raw in (b'{"prompt":"SYNTHETIC-PRIVATE", "prompt":null}', b'[' * 2000,
                    b'{"version":1,"identity":"SYNTHETIC-PRIVATE"}', package + b" ",
                    package.replace(b'"owner":', b'"prompt_file":"/tmp/x","owner":'),
                    package.replace(b'"name":"assistant"', b'"name":"\\u001b[2J"'),
                    package.replace(b'"channel"', b'"SYNTHETIC-PRIVATE"'),
                    package.replace(b'"defaults":[', b'"defaults":[{},'),
                    package.replace(b'"version":1', b'"version":true'),
                    package.replace(b'"memory_enabled":true', b'"memory_enabled":false')):
            self.assertNotEqual(raw, package)
            atomic(self.transfer, raw)
            self.call(*args[:-1], sha256(raw).hexdigest(), success=False)
            self.assertFalse(self.target.exists())

    def test_wrong_hash_too_large_or_bad_text_and_unsafe_settings_create_nothing(self):
        for options in (("--prompt-sha256", "0" * 64), ("--senders", "allowlist"),
                        ("--name", "\x1b[2J"), ("--about", "\u202e"),
                        ("--avatar", "https://@invalid.example.test"),
                        ("--owner", SECRET), ("--relay", "ws://remote.example.test"),
                        ("--relay", f"wss://user:{SECRET}@example.test")):
            self.call(*self.local, *options, success=False)
        for raw in (b"\xff", b" \n", CONTENT + b"\0", b"x\r\n", b"x" * 65537):
            atomic(self.source, raw)
            self.call(*self.local, success=False)
        self.assertFalse(self.output.exists())
        atomic(self.source, b"x" * 65536)
        self.assertEqual(self.call(*self.local)["prompt_bytes"], 65536)

    def test_link_ancestor_modes_hardlinks_special_files_and_collisions(self):
        alias = self.root / "alias"
        alias.symlink_to(self.root)
        self.call(*self.base, "--prompt", alias / self.source.name, success=False)
        self.call(*self.local, "--output", alias / "unsafe", success=False)
        self.source.chmod(0o640)
        self.call(*self.local, success=False)
        self.source.chmod(0o600)
        extra = self.root / "linked"
        extra.hardlink_to(self.source)
        self.call(*self.local, success=False)
        extra.unlink()
        extra.symlink_to(self.source)
        self.call(*self.base, "--prompt", extra, success=False)
        self.call(*self.local, "--output", extra, success=False)
        extra.unlink()
        os.mkfifo(extra)
        self.call(*self.base, "--prompt", extra, success=False)
        self.assertFalse(self.output.exists())
        self.output.mkdir()
        self.call(*self.local, success=False)
        self.assertEqual(list(self.output.iterdir()), [])
        self.output.rmdir()
        self.call(*self.local)
        self.call(*self.local, success=False)
        self.call("export", self.output, "--output", self.source, success=False)
        self.assertEqual(self.source.read_bytes(), CONTENT)
        self.output.chmod(0o750)
        self.call("verify", self.output, success=False)

    def test_every_prepared_file_is_pinned_and_reverified_at_consumption(self):
        result = self.call(*self.local)
        path = self.output / "pi.json"
        for ident, purpose in (("another", "create"), ("assistant", "adopt")):
            with self.assertRaises(Error):
                inputs.load_pi(path, ident=ident, purpose=purpose)
        for member in list(self.output.iterdir()):
            raw = member.read_bytes()
            for bad in (raw + b" ", b""):
                atomic(member, bad)
                self.call("verify", self.output, success=False)
                with self.assertRaises(Error):
                    inputs.load_pi(path)
            member.unlink()
            with self.assertRaises(Error):
                inputs.load_pi(path)
            atomic(member, raw)
        atomic(self.output / "unknown", b"SYNTHETIC-PRIVATE")
        self.call("verify", self.output, success=False)
        self.assertIn("check", result)

    def test_export_and_import_cannot_spoil_an_existing_review(self):
        data = self.call(*self.local)
        error = self.call("export", self.output, "--output", self.output / "transfer", success=False)
        self.assertIn("outside", error["message"])
        self.call("export", self.output, "--output", self.transfer)
        self.call("import", self.transfer, "--check", data["check"], "--output", self.output / "nested", success=False)
        self.assertEqual(self.call("verify", self.output)["check"], data["check"])
        self.assertEqual(len(list(self.output.iterdir())), 3)

    def test_interruption_before_and_after_commit_never_overwrites_a_retry(self):
        with patch.object(inputs.files, "write_tree", side_effect=KeyboardInterrupt):
            self.assertEqual(self.call(*self.local, success=False)["code"], "interrupted")
        self.assertFalse(self.output.exists())
        publish = inputs.publish

        def lost(*args):
            publish(*args)
            raise KeyboardInterrupt

        with patch.object(inputs, "publish", side_effect=lost):
            self.assertEqual(self.call(*self.local, success=False)["code"], "interrupted")
        result = self.call("verify", self.output)
        self.call(*self.local, success=False)
        self.assertEqual(self.call("verify", self.output), result)
        self.assertFalse(list(self.root.glob(".buzz-inputs-*")))

    def test_interrupted_export_reports_a_file_and_is_recoverable(self):
        data = self.call(*self.local)
        export = ("export", self.output, "--output", self.transfer)
        with patch.object(inputs.os, "fsync", side_effect=[None, KeyboardInterrupt]):
            error = self.call(*export, success=False)
        self.assertEqual(error["code"], "interrupted")
        self.assertIn("sha256sum", error["message"])
        self.assertEqual(sha256(self.transfer.read_bytes()).hexdigest(), data["check"])
        self.call(*export, success=False)
        self.assertFalse(list(self.root.glob(".buzz-transfer-*")))

    def test_copying_or_renaming_a_prepared_config_never_bypasses_the_review(self):
        data = self.call(*self.local, "--for", "adopt")
        original = Path(data["config_path"])
        copied = self.root / "other.json"
        atomic(copied, original.read_bytes())
        renamed = self.output / "renamed.json"
        original.rename(renamed)
        host = test_account_cli.DedicatedCliTests()
        self.addCleanup(host.doCleanups)
        host.setUp()
        for path in (renamed, copied):
            with self.assertRaises(Error):
                inputs.load_pi(path, ident="assistant", purpose="adopt")
            host.call("create", "assistant", "--account", "fixture", "--config", str(path), success=False)
            self.assertFalse(host.bindings.path("assistant").exists())
            self.assertFalse(host.requests)

    def test_guided_destination_review_decline_and_explicit_approval(self):
        def guide(approve):
            answers = iter(["adopt", "", str(self.source), "", "Public name", "", "", "", "thread", "off",
                            str(self.output), approve])
            with patch.object(terminal, "interactive", return_value=True), \
                    patch.object(terminal, "ask", side_effect=answers) as ask:
                result = self.call("prepare", "assistant", "--owner", OWNER, "--relay", RELAY, structured=False)
            question, = [x.args[0] for x in ask.call_args_list if "Who may message" in x.args[0]]
            self.assertNotIn("selected", question)
            self.assertIn("same verified owner", " ".join(result.split()))
            return result
        self.assertIn("No files were created", guide(""))
        self.assertFalse(self.output.exists())
        self.assertIn("adopt compare", guide("yes"))
        self.assertTrue(self.output.exists())

    def test_installed_private_terminal_hides_source_paths_and_needs_consent(self):
        app = self.root / "test.pyz"
        release.build(Path(__file__).resolve().parents[1], app, "1.0.0")
        prefix, units = self.root / "cli", self.root / "units"
        release.install(app, prefix, self.state, units)
        private = self.root / "SYNTHETIC-PRIVATE.txt"
        self.source.rename(private)
        command = [prefix / "bin/buzz-server", "--state-dir", self.state, "--unit-dir", units, "inputs",
                   "prepare", "assistant", "--for", "create", "--output", self.output, "--name", "Scout",
                   "--relay", RELAY, "--owner", OWNER, "--about", "", "--avatar", "", "--senders", "owner-only",
                   "--memory", "off", "--sessions", "thread"]
        snapshot = sorted(self.state.rglob("*"))
        for answer in ("", "yes"):
            offset = 0
            steps = [(b"Read instructions", ""), (b"Approved private file", str(private)),
                     (b"Private addition", ""), (b"Save these private files?", answer)]

            def respond(fd, output):
                nonlocal offset
                if steps and (found := output.find(steps[0][0], offset)) >= 0:
                    prompt, value = steps.pop(0)
                    offset = found + len(prompt)
                    os.write(fd, value.encode() + b"\n")

            with patch.dict(os.environ, TERM="dumb", COLUMNS="44"):
                code, output = test_update_pty.UpdatePtyTests().terminal(command, observe=respond)
            self.assertFalse(SECRET.encode() in output or b"\x1b" in output)
            self.assertEqual(code, 0)
            self.assertFalse(steps)
            self.assertIn(b"off (chosen)", output)
            self.assertEqual(self.output.exists(), bool(answer))
            self.assertEqual(sorted(self.state.rglob("*")), snapshot)
        self.assertIn(b" --inputs-check ", output)
        self.assertEqual(inputs.verify(self.output)["prompt"].encode(), CONTENT)

    def test_selected_peers_are_explicit_and_do_not_escape_in_reports(self):
        keys = self.root / "peers"
        for wrong in (OWNER, PEER + "\n" + PEER, SECRET):
            atomic(keys, wrong.encode())
            self.call(*self.local, "--senders", "selected", "--allowlist", keys, success=False)
        atomic(keys, PEER.encode())
        self.call(*self.local, "--for", "adopt", "--senders", "selected", "--allowlist", keys, success=False)
        result = self.call(*self.local, "--senders", "selected", "--allowlist", keys)
        self.assertEqual(result["sender_policy"], {"mode": "selected", "allowlist_count": 1})
        self.assertNotIn("sender_policy", result["defaults"])
        self.assertIn("selected · the configured owner plus 1 explicit key", self.call("verify", self.output, structured=False))
        self.assertEqual(inputs.verify(self.output)["config"]["sender_policy"]["allowlist"], [PEER])

    def test_prepared_create_preserves_reviewed_prompt_before_binding(self):
        data = self.call(*self.local, "--sessions", "thread", "--memory", "off")
        host = test_account_cli.DedicatedCliTests()
        self.addCleanup(host.doCleanups)
        host.setUp()
        self.enterContext(patch("buzz_server.runtime.check_system_tool"))
        self.enterContext(patch("buzz_server.runtime.node_version", return_value=(24, 24, 0)))
        args = ("create", "assistant", "--account", "fixture", "--config", data["config_path"])
        host.call(*args, "--inputs-check", "0" * 64, success=False)
        host.call(*args, "--config", str(host.config), "--inputs-check", data["check"], success=False)
        prompt = Path(read_json(data["config_path"])["prompt_file"])
        atomic(prompt, b"changed")
        host.call(*args, success=False)
        self.assertFalse(host.bindings.path("assistant").exists())
        self.assertFalse(host.requests)
        atomic(prompt, CONTENT)
        host.call(*args, "--inputs-check", data["check"])
        request = next(request for name, request in host.requests if name == "apply")
        self.assertEqual(request["prompt"].encode(), CONTENT)
        self.assertEqual(request["config"]["session_policy"], "thread")
        self.assertIs(request["config"]["memory_enabled"], False)

    def test_ordinary_create_can_still_use_a_relative_manual_pi_json(self):
        fixture = test_account_cli.DedicatedCliTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        directory = fixture.config.parent / "from"
        directory.mkdir()
        manual = directory.parent / inputs.CONFIG
        fixture.config.rename(manual)
        with chdir(directory):
            result = fixture.call("create", "assistant", "--account", "fixture", "--config", "../pi.json")
        self.assertEqual(result["desired"], "stopped")
        self.assertEqual(len([op for op, _ in fixture.requests if op == "apply"]), 1)

    def test_prepared_adoption_reaches_independent_preview_only(self):
        data = self.call(*self.local, "--for", "adopt", "--sessions", "thread", "--memory", "off")
        fixture = test_adoption.AdoptionTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        options = ("--account", "fixture", "--config", data["config_path"], "--expect-identity", fixture.key,
                   "--channel", test_adoption.CHANNEL)
        fixture.call("preview", *options, "--inputs-check", "0" * 64, success=False)
        fixture.private.assert_not_called()
        result = fixture.call("preview", *options, "--inputs-check", data["check"])
        self.assertIn("--inputs-check " + data["check"], result["next"])
        self.assertEqual(result["session_policy"], "thread")
        self.assertFalse(result["memory_enabled"])
        fixture.private.assert_called_once()
        self.assertFalse(fixture.receipt.exists() or fixture.host.bindings.path(fixture.name).exists())
