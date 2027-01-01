"""Installed setup across logins, real private prompts and a loopback model."""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import termios
import textwrap
import time
from unittest.mock import patch
from uuid import uuid4

from buzz_server import accounts, first_reply, identity, profile, release
from buzz_server.account_commands import Commands
from buzz_server.storage import Store, atomic, read_json, write_json
import test_account_supervisor
import test_first_reply_query
import test_pi_provider as provider
import test_setup
import test_update_pty


ADMISSION_URL = "https://github.com/j2-ms/buzz-server/blob/main/docs/quickstart.md#admit-the-key-and-start"


@contextlib.contextmanager
def synthetic_host(root):
    """Only the fixture zipapp imports this. Keep manager state between launches."""
    if os.isatty(0):
        # Give only the disposable CLI the controlling PTY, so ^C interrupts
        # its foreground read and cannot signal the parent test process.
        os.setsid()
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
        os.tcsetpgrp(0, os.getpgrp())
        assert os.tcgetpgrp(0) == os.getpid()
        # A background guest runner can pass down an ignored or blocked
        # SIGINT. Reproduce a normal foreground shell only on this test PTY.
        signal.signal(signal.SIGINT, signal.default_int_handler)
        signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGINT})
        settings = termios.tcgetattr(0)
        settings[3] |= termios.ISIG | termios.ICANON
        settings[6][termios.VINTR] = b"\x03"
        settings[6][termios.VEOF] = b"\x04"
        termios.tcsetattr(0, termios.TCSANOW, settings)
    fixture = test_setup.HostFixture()
    fixture.setUp()
    host = fixture.host
    service = provider.Account(root, "dedicated", resume=True)
    host.initial_identity = read_json(service.root / "definition.json")["identity"]
    bindings = accounts.Bindings(Store(root / "buzz-server", create=False))
    model = host.model = test_account_supervisor.FakeCommands(bindings.root)
    model.binding = bindings.expected("trial", host.entry)
    commands = Commands(bindings, model.binding)
    model.unit_path, model.stage_path = commands.unit_path, commands.stage_path
    model.overrides["InvocationID"] = "12" * 16
    state = root / "manager.json"
    if state.exists():
        saved = read_json(state)
        model.loaded = True
        model.files[model.unit_path] = model.loaded_definition = saved["unit"].encode()
        model.enabled, model.active = saved["enabled"], saved["active"]
        host.target_doc = saved["target"]
        host.deployment_files = {Path(path): (root / f"file-{i}").read_bytes()
                                 for i, path in enumerate(saved["files"])}

    original = Commands.target

    def target(commands, program, *, input, **options):
        if program.endswith("\nprovider_main()\n"):
            binding, request = json.loads(input)
            assert binding == commands.binding.document() and binding["id"] == service.binding.id
            return service.target(program, input=json.dumps([service.binding.document(), request]).encode())
        if program.endswith(first_reply.QUERY):
            mention, reply = read_json(root / "events")
            parent = json.loads(input)[6]
            assert parent in (None, mention["id"])
            return profile.json_bytes(mention if parent is None else reply)
        return original(commands, program, input=input, **options)

    try:
        with patch.object(Commands, "target", target):
            yield
    finally:
        if model.effects or any(op == "senders-set" for op, _ in host.requests):
            for i, data in enumerate(host.deployment_files.values()):
                (root / f"file-{i}").write_bytes(data)
            write_json(state, {"unit": model.loaded_definition.decode(), "enabled": model.enabled,
                               "active": model.active, "effects": model.effects, "target": host.target_doc,
                               "files": list(map(str, host.deployment_files))})
        fixture.doCleanups()


class SetupPtyTests(provider.Loopback):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, HOME=str(self.root), XDG_DATA_HOME=str(self.root),
                                     XDG_CONFIG_HOME=str(self.root), COLUMNS="44"))
        self.store = Store(self.root / "buzz-server")
        self.service, doc = provider.dedicated(self.root)
        self.events = test_first_reply_query.SignedReplyTest()
        self.events.owner = identity.generate()
        self.events.agent = (self.service.root.joinpath("identity.key").read_text(), doc["identity"])
        self.events.channel = str(uuid4())
        doc["config"]["owner"] = self.events.owner[1]
        write_json(self.service.root / "definition.json", doc)
        here = Path(__file__).resolve().parent
        source, archive, prefix = self.root / "source", self.root / "test.pyz", self.root / "cli"
        shutil.copytree(here.parent / "buzz_server", source / "buzz_server")
        entry = (here.parent / "entry.py").read_text()
        (source / "entry.py").write_text(
            f"import sys\nfrom pathlib import Path\nsys.dont_write_bytecode = True\nsys.path.append({str(here)!r})\n"
            # Enter the packaged CLI first, as the installed launcher does.
            # The fixture imports lifecycle modules that depend on its command loader.
            "import buzz_server.cli\n"
            f"from test_setup_pty import synthetic_host\nwith synthetic_host(Path({str(self.root)!r})):\n"
            + textwrap.indent(entry, "    "))
        release.build(source, archive, "1.0.0")
        release.install(archive, prefix, self.store.root, self.root / "systemd/user")
        self.launcher = prefix / "bin/buzz-server"

    def drive(self, *args, steps=(), expected=0):
        pending = list(steps)
        offset = 0

        def respond(fd, output):
            nonlocal offset
            if pending and (start := output.find(pending[0][0], offset)) >= 0:
                marker, answer = pending.pop(0)
                offset = start + len(marker)
                if callable(answer):
                    answer = answer(output)
                os.write(fd, answer if isinstance(answer, bytes) else answer.encode() + b"\n")

        try:
            code, output = test_update_pty.UpdatePtyTests().terminal([self.launcher, *args], observe=respond)
        except subprocess.TimeoutExpired:
            step = pending[0][0] if pending else b"exit"
            self.fail(f"Timed out waiting for {step!r}")
        text = output.decode()
        private = ("SYNTHETIC-PRIVATE", self.events.agent[0], *self.events.owner,
                   str(self.root), "/home/fixture", "/var/lib/buzz-server")
        self.assertFalse(any(value in text for value in private), "Private input or a host path was printed")
        self.assertEqual(code, expected, text)
        if pending:
            self.fail(f"Exited before the prompt {pending[0][0]!r}")
        return text

    def send_reply(self, output):
        # Sign the code actually shown in the terminal, independently of the CLI's saved check.
        self.events.code = re.search(rb"honey-[0-9a-f]{16}", output).group().decode()
        now = int(time.time())
        pair = self.events.pair(content="@Trial " + first_reply.request(self.events.code), sent=now, answered=now)
        write_json(self.root / "events", pair)
        return "c"

    def test_setup_pause_resume_and_signed_reply(self):
        self.enterContext(patch.dict(os.environ, TERM="xterm-256color", COLORFGBG="15;0"))
        os.environ.pop("NO_COLOR", None)
        atomic(self.root / "trial.txt", test_setup.PROMPT.encode())
        home = self.drive()
        self.assertIn("first agent", home)
        self.assertIn("buzz-server setup", home)
        paused = self.drive("setup", steps=[
            (b"Short ID", "trial"), (b"Existing Linux account", "fixture"), (b"Name people", "Trial"),
            (b"Your public key (", "nsec1SYNTHETIC-PRIVATE-invalid"),
            (b"Your public key (", self.events.owner[1]), (b"Community relay URL", test_setup.RELAY),
            (b"Instructions (hidden", "SYNTHETIC-PRIVATE-discarded"), (b"Create this agent?", "back"),
            (b"Change [n]ame", "i"), (b"Instructions (hidden", ""), (b"~/trial.txt", "~/trial.txt"),
            (b"Create this agent?", "yes"), (b"Your choice [1]", ""),
            (b"API base URL", self.url), (b"Model ID", provider.MODEL),
            (b"API key (hidden", "SYNTHETIC-PRIVATE-rejected"), (b"[y/N/back]", "yes"),
            (b"API key (hidden", provider.KEY), (b"[y/N/back]", "yes"), (b"[y/N]", "")])
        self.assertIn("denied access", paused)
        self.assertLess(paused.index("1. Direct connection"), paused.index("API base URL"))
        self.assertNotIn("pause here with Ctrl+C", paused)
        self.assertIn("file 'trial.txt'", paused)
        self.assertEqual(paused.count("Sudo may ask"), 1)
        self.assertEqual(paused.count("Model ID"), 1)
        self.assertIn("trial is saved and stopped", paused)
        self.assertIn("\x1b[1;33m! The provider denied access", paused)
        self.assertIn("No settings changed", " ".join(paused.split()))
        self.assertIn("\x1b[1;32m✓ The model answered", paused)
        self.assertIn(self.events.agent[1], paused.splitlines())
        self.assertIn(self.events.agent[1], paused)
        self.assertLess(paused.index(self.events.agent[1]), paused.index(ADMISSION_URL))
        self.assertLess(paused.index(ADMISSION_URL), paused.index("Ready to publish"))
        saved = read_json(self.root / "manager.json")
        self.assertFalse(saved["active"] or saved["enabled"] or {"start", "enable"} & set(saved["effects"]))
        self.assertEqual(saved["target"]["desired"], "stopped")
        prompt, = (i for i, path in enumerate(saved["files"]) if Path(path).name == "prompt")
        self.assertTrue((self.root / f"file-{prompt}").read_bytes() == test_setup.PROMPT.encode())
        self.assertEqual(read_json(self.service.pi / "settings.json"),
                         {"defaultProvider": "buzz-server", "defaultModel": provider.MODEL})
        self.assertIn("buzz-server setup trial", self.drive())
        interrupted = self.drive("setup", "trial", steps=[(b"[y/N]", b"\x03")], expected=1)
        self.assertIn("trial is saved and stopped", interrupted)
        self.assertIn("  buzz-server setup trial", interrupted.splitlines())
        self.assertIn("No new test needed", " ".join(interrupted.split()))
        self.assertNotIn("Your choice", interrupted)
        self.assertEqual(self.counts["requests"], 2)
        self.assertFalse(read_json(self.root / "manager.json")["active"])
        resumed = self.drive("setup", "trial", steps=[(b"[y/N]", "yes"), (b"[c]heck", self.send_reply)])
        visible = re.sub(r"\x1b\[[0-9;]*m", "", resumed)
        self.assertIn("start trial and enable it after reboot?", " ".join(visible.split()))
        self.assertIn(self.events.agent[1], resumed)
        self.assertIn("trial answered!", resumed)
        self.assertIn("while signed out", " ".join(resumed.split()))
        self.assertIn("buzz-server check trial", resumed)
        self.assertIn("Sign out, then send the @mention", " ".join(resumed.split()))
        self.assertIn(first_reply.request(self.events.code), resumed.splitlines())
        self.assertEqual(resumed.count("Sudo may ask"), 1)
        saved = read_json(self.root / "manager.json")
        self.assertTrue(saved["active"] and saved["enabled"])
        self.assertEqual(saved["effects"].count("start"), 1)
        self.assertEqual(self.counts, {"requests": 2, "unauthorized": 1, "shell_calls": 0})
        home = self.drive()
        self.assertIn("signed reply verified", home)
        self.assertIn("buzz-server stop trial", home)
        report = self.drive("status", "trial")
        self.assertIn("file 'trial.txt'", " ".join(report.split()))
        self.assertNotIn("discarded", report)
        self.assertNotIn("SYNTHETIC", report)
        os.environ.update(COLUMNS="80", COLORFGBG="0;15")
        pending = self.drive("check", "trial", steps=[(b"[c]heck", "")])
        self.assertTrue(pending.startswith("\x1b[1mOver to Buzz."), pending[:70])
        self.assertIn("Sign out of SSH", pending)
        self.assertIn("Reply check paused", pending)
        self.assertRegex(pending, r"(?m)^Reply with just honey-[0-9a-f]{16}$")
        for width, term in (("44", "dumb"), ("80", "xterm")):
            os.environ.update(COLUMNS=width, TERM=term)
            if term == "xterm":
                os.environ["NO_COLOR"] = ""
            for state in (self.drive(), self.drive("status", "trial")):
                self.assertIn("Current check unfinished", state)
                self.assertIn("  buzz-server check trial", state.splitlines())
                self.assertNotIn("signed reply", state.lower())
                self.assertNotIn("\x1b", state)
        resumed_check = self.drive("check", "trial", steps=[(b"[c]heck", self.send_reply)])
        self.assertTrue(resumed_check.startswith("Continue checking trial"))
        self.assertIn("without resending", resumed_check)
        self.assertIn("trial answered!", resumed_check)
        self.assertEqual(self.counts["requests"], 2)

    def test_iron_and_later_leave_provider_files_and_requests_alone_across_logins(self):
        self.enterContext(patch.dict(os.environ, TERM="xterm-256color"))
        os.environ.pop("NO_COLOR", None)
        iron = self.drive("setup", "trial", "--account", "fixture", steps=[
            (b"Name people", "Trial"), (b"Your public key (", self.events.owner[1]),
            (b"Community relay URL", test_setup.RELAY), (b"Instructions (hidden", test_setup.PROMPT),
            (b"Create this agent?", "yes"), (b"Your choice [1]", "2")])
        self.assertIn("  buzz-server iron connect trial --help", iron.splitlines())
        self.assertIn("  " + ADMISSION_URL, iron.splitlines())
        self.assertIn("  buzz-server iron verify trial", iron.splitlines())
        state = read_json(self.root / "manager.json")
        self.assertFalse(state["active"] or state["enabled"])
        self.assertEqual(state["target"]["desired"], "stopped")
        os.environ["NO_COLOR"] = ""
        later = self.drive("setup", "trial", steps=[(b"Your choice [1]", "3")])
        self.assertNotIn("\x1b", later)
        self.assertIn("  buzz-server setup trial", later.splitlines())
        for text in (iron, later):
            self.assertIn("2. Iron Proxy", text)
            self.assertIn("3. Decide later", text)
            for prompt in ("API base URL", "API key (hidden", "Ready to publish"):
                self.assertNotIn(prompt, text)
        self.assertEqual(self.counts["requests"], 0)
        self.assertEqual(list(self.service.pi.iterdir()), [])
        self.assertEqual(read_json(self.root / "manager.json"), state)

    def _save_direct_connection(self):
        self.drive("setup", "trial", "--account", "fixture", steps=[
            (b"Name people", "Trial"), (b"Your public key (", self.events.owner[1]),
            (b"Community relay URL", test_setup.RELAY), (b"Instructions (hidden", test_setup.PROMPT),
            (b"Create this agent?", "yes"), (b"Your choice [1]", "1"),
            (b"API base URL", self.url), (b"Model ID", provider.MODEL),
            (b"API key (hidden", provider.KEY), (b"[y/N/back]", "yes"), (b"[y/N]", "")])

    def test_partial_yes_at_eof_is_not_approval_to_create_test_or_start(self):
        self.enterContext(patch.dict(os.environ, TERM="dumb", COLUMNS="44"))
        review = [(b"Name people", "Trial"), (b"Your public key (", self.events.owner[1]),
                  (b"Community relay URL", test_setup.RELAY), (b"Instructions (hidden", test_setup.PROMPT)]
        partial = b"yes\x04"
        discarded = self.drive("setup", "trial", "--account", "fixture", expected=1,
                               steps=[*review, (b"Create this agent?", partial)])
        self.assertIn("Setup answers discarded", " ".join(discarded.split()))
        self.assertFalse(accounts.setup_path(self.store, "trial").exists())
        self.assertFalse((self.root / "manager.json").exists())
        paused = self.drive("setup", "trial", "--account", "fixture", expected=1, steps=[
            *review, (b"Create this agent?", "yes"), (b"Your choice", ""),
            (b"API base URL", self.url), (b"Model ID", provider.MODEL),
            (b"API key (hidden", provider.KEY), (b"[y/N/back]", partial)])
        self.assertIn("  buzz-server setup trial", paused.splitlines())
        self.assertEqual(self.counts["requests"], 0)
        self.assertFalse(read_json(self.root / "manager.json")["active"])
        interrupted = self.drive("setup", "trial", expected=1, steps=[
            (b"Your choice", ""), (b"API base URL", self.url), (b"Model ID", provider.MODEL),
            (b"API key (hidden", provider.KEY), (b"[y/N/back]", "yes"), (b"[y/N]", partial)])
        self.assertIn("Continue setting up trial", interrupted)
        self.assertIn("  buzz-server setup trial", interrupted.splitlines())
        self.assertNotIn("buzz-server start trial", interrupted)
        self.assertEqual(self.counts["requests"], 1)
        saved = read_json(self.root / "manager.json")
        self.assertFalse(saved["active"] or saved["enabled"])

    def test_iron_after_expired_direct_test_warns_and_keeps_the_agent_stopped(self):
        self.enterContext(patch.dict(os.environ, TERM="dumb"))
        self._save_direct_connection()
        path = accounts.setup_path(self.store, "trial")
        record = read_json(path)
        self.assertEqual(record["phase"], "admit")
        record["tested"] -= 900
        write_json(path, record)
        self.assertEqual(self.counts["requests"], 1)
        files = [self.service.pi / name for name in ("models.json", "settings.json")]
        saved = [file.read_bytes() for file in files]

        iron = self.drive("setup", "trial", steps=[(b"Your choice [1]", "2")])
        visible = " ".join(iron.split())
        self.assertIn("If you start it before connecting Iron, it can still use a saved direct connection.", visible)
        self.assertIn("Connecting Iron does not remove saved API keys.", visible)
        self.assertIn("  " + ADMISSION_URL, iron.splitlines())
        self.assertNotIn("Ready to publish", iron)
        self.assertNotIn("buzz-server start trial", iron)
        self.assertEqual(self.counts["requests"], 1)
        self.assertTrue([file.read_bytes() for file in files] == saved, "Pi connection files changed")
        self.assertEqual(read_json(path), record)
        state = read_json(self.root / "manager.json")
        self.assertFalse(state["active"] or state["enabled"])
        self.assertEqual(state["target"]["desired"], "stopped")

    def test_installed_sender_review_hides_keys_and_preserves_the_stopped_setup(self):
        self.enterContext(patch.dict(os.environ, TERM="xterm-256color"))
        self._save_direct_connection()
        peer = identity.generate()[1]
        before = read_json(self.root / "manager.json")
        start = [(b"Mode or Enter", "selected"), (b"Public key 1", peer)]
        aborted = self.drive("senders", "trial", steps=[*start, (b"Public key 2", b"\x03")], expected=1)
        self.assertNotIn(peer, aborted)
        self.assertEqual(read_json(self.root / "manager.json"), before)
        approved = self.drive("senders", "trial", steps=[*start, (b"Public key 2", ""), (b"Apply this", "y")])
        status = self.drive("status", "trial", "--verbose")
        self.assertNotIn(peer, approved + status)
        self.assertIn("1 explicit key", " ".join(status.split()))
        self.assertIn("  buzz-server setup trial", status.splitlines())
        saved = read_json(self.root / "manager.json")
        self.assertFalse(saved["active"] or saved["enabled"] or saved["effects"])
        self.assertEqual(saved["target"]["sender_policy"], {"mode": "selected", "allowlist": [peer]})
        self.assertEqual(self.counts["requests"], 1)

    def test_control_c_and_eof_restart_cleanly_before_approval(self):
        self.enterContext(patch.dict(os.environ, TERM="dumb"))
        for interrupt in (b"\x03", b"\x04"):
            with self.subTest(interrupt=interrupt):
                visible = self.drive("setup", "trial", expected=1, steps=[(b"Existing Linux account", interrupt)])
                self.assertIn("buzz-trial is an example", visible)
                self.assertNotIn("^CError", visible)
                self.assertIn("\nError [interrupted]", visible)
                hidden = self.drive("setup", "trial", expected=1, steps=[
                    (b"Existing Linux account", "fixture"), (b"Name people", "Trial"),
                    (b"Your public key (", self.events.owner[1]), (b"Community relay URL", test_setup.RELAY),
                    (b"Instructions (hidden", interrupt)])
                for text in (visible, hidden):
                    self.assertIn("Setup answers discarded", " ".join(text.split()))
                    self.assertIn("  buzz-server setup trial", text.splitlines())
                    self.assertNotIn("last saved step", text)
                self.assertFalse(accounts.setup_path(self.store, "trial").exists())
                self.assertFalse((self.root / "manager.json").exists())
                self.assertEqual(self.counts["requests"], 0)

    def test_redirected_setup_refuses_before_creation(self):
        for flags in ([], ["--json"]):
            result = subprocess.run([self.launcher, *flags, "setup"], input=b"yes\n", capture_output=True, timeout=8)
            self.assertEqual((result.returncode, result.stdout), (1, b""))
            if flags:
                response = json.loads(result.stderr)
                self.assertEqual((response["schema_version"], response["operation"], response["ok"]),
                                 (1, "setup", False))
                self.assertEqual(response["error"]["code"], "interactive_required")
            else:
                self.assertIn(b"Error [interactive_required]", result.stderr)
        self.assertFalse((self.store.root / "accounts").exists())
        self.assertFalse((self.root / "manager.json").exists())
        self.assertEqual(self.counts["requests"], 0)
