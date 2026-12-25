"""Packaged CLI, narrow PTY, real private files and model traffic on loopback."""
import json
import os
from pathlib import Path
from unittest.mock import patch

from buzz_server import cli, release
from buzz_server.account_commands import Commands
from buzz_server.storage import write_json
import test_account_cli
import test_pi_provider as fixture
import test_update_pty


def exercise(root):
    # This child imports Buzz Server only from the release zipapp. Reuse the
    # synthetic manager but send the actual helper to an isolated private home.
    os.environ["COLUMNS"] = "44"
    os.umask(0o077)
    service, doc = fixture.dedicated(Path(root))
    host = test_account_cli.DedicatedCliTests()
    host.setUp()
    try:
        host.initial_identity = doc["identity"]
        write_json(host.config, doc["config"])
        host.enterContext(patch("buzz_server.pi.preflight"))
        host.enterContext(patch("buzz_server.runtime.check_system_tool"))
        host.enterContext(patch("buzz_server.runtime.node_version", return_value=(24, 24, 0)))
        host.call("create", "trial", "--account", "fixture", "--config", str(host.config))
        host.model.effects.clear()

        def target(commands, program, *, input):
            binding, request = json.loads(input)
            assert binding == commands.binding.document() and binding["id"] == service.binding.id
            return service.target(program, input=json.dumps([service.binding.document(), request]).encode())

        host.enterContext(patch.object(Commands, "target", target))
        args = ["--state-dir", str(host.store.root), "--unit-dir", str(host.units), "inference", "connect", "trial"]
        # Fix a bad key, return to the saved connection, then decline a test.
        assert [cli.main(args) for _ in range(3)] == [0, 0, 1]
        assert not host.model.effects and not host.model.active and not host.model.enabled
    finally:
        host.doCleanups()


class PrivateTerminalTests(fixture.Loopback):
    def test_real_prompts_do_not_echo_secrets_or_autostart(self):
        archive = self.root / "buzz-server.pyz"
        here = Path(__file__).resolve().parent
        release.build(here.parent, archive, "1.0.0")
        program = ("import sys; sys.path[:0] = sys.argv[1:3]; "
                   "from test_pi_provider_pty import exercise; exercise(sys.argv[3])")
        command = ["/usr/bin/python3", "-IB", "-c", program, archive, here, self.root]
        steps = [(b"API base URL", self.url), (b"Model ID", fixture.MODEL),
                 (b"API key (hidden", "SYNTHETIC-PRIVATE-rejected"), (b"[y/N/back]", "yes"),
                 (b"API key (hidden", fixture.KEY), (b"[y/N/back]", "y"),
                 (b"[y/N/back]", "yes"), (b"[y/N/back]", "")]
        offset = 0

        def respond(fd, output):
            nonlocal offset
            if steps and (start := output.find(steps[0][0], offset)) >= 0:
                marker, answer = steps.pop(0)
                offset = start + len(marker)
                os.write(fd, answer.encode() + b"\n")

        code, output = test_update_pty.UpdatePtyTests().terminal(command, observe=respond)
        self.assertFalse(b"SYNTHETIC-PRIVATE" in output)
        self.assertEqual(code, 0, output)
        self.assertFalse(steps)
        self.assertEqual(output.count(b"API base URL"), 1)
        self.assertEqual(output.count(b"API key (hidden"), 2)
        self.assertEqual(output.count(b"Waiting for the model"), 3)
        self.assertIn(b"denied access", output)
        self.assertEqual(self.counts, {"requests": 3, "unauthorized": 1, "shell_calls": 0})
