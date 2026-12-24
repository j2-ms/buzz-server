"""Offline invocation contract for preinstalled dedicated-account tools."""
import json
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from buzz_server import config, runtime
from buzz_server.errors import Error
from buzz_server.storage import Store, atomic


class HarnessTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="buzz-harness-")
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / "state")
        self.agent = self.store.directory("fixture")
        self.tools = Path(temp.name) / "deployed"
        self.tools.mkdir(mode=0o700)
        for name in ("buzz", "buzz-acp"):
            atomic(self.tools / name, b"synthetic")
            (self.tools / name).chmod(0o700)
        atomic(self.agent / "identity.key", b"0" * 63 + b"1")
        atomic(self.agent / "prompt", b"SYNTHETIC-PRIVATE")
        self.c = {"relay_url": "wss://relay.example.test", "owner": "ab" * 32,
                  "profile": {"name": "Synthetic", "about": "", "avatar": ""},
                  "prompt_file": str(self.agent / "prompt"),
                  "harness": {"kind": "codex", "command": "/usr/local/bin/codex-acp"},
                  "provider": {"kind": "codex-managed"}}

    def test_bridge_options(self):
        doc = {"id": "fixture", "config": self.c, "identity": "ab" * 32}
        with (patch.object(runtime, "check_system_tool"), patch.object(runtime, "public", return_value=doc["identity"]),
              patch.object(runtime, "help_check") as check):
            for options in [{}, *({"session_policy": scope, "memory_enabled": enabled}
                                  for scope in ("thread", "channel") for enabled in (True, False))]:
                with self.subTest(options=options):
                    doc["config"] = config.validate_stored({**self.c, **options})
                    cmd, _, _ = runtime.prepare(self.store, doc, tools=self.tools)
                    flags = check.call_args.args[1]
                    for args in (cmd, flags):
                        self.assertEqual("--session-policy" in args, options.get("session_policy") == "thread")
                        self.assertEqual("--no-memory" in args, options.get("memory_enabled") is False)
                    if "--session-policy" in cmd:
                        self.assertEqual(cmd[cmd.index("--session-policy") + 1], "thread")
                    self.assertEqual(cmd[cmd.index("--respond-to") + 1], "owner-only")
        for key, values in (("session_policy", ["dm", None, False, []]), ("memory_enabled", ["false", 0, 1, None])):
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(Error) as caught:
                    config.validate_stored({**self.c, key: value})
                self.assertEqual(caught.exception.code, "invalid_config")

    def test_expired_grant_permits_launch_only_if_authentic(self):
        from buzz_server.identity import public, schnorr_sign
        from buzz_server.profile import owner_digest
        owner_key = "02" * 32
        owner = self.c["owner"] = public(owner_key)
        agent = public("0" * 63 + "1")
        conditions = "kind=0&created_at<101"
        tag = ["auth", owner, conditions, schnorr_sign(owner_key, owner_digest(agent, conditions)).hex()]
        doc = {"id": "fixture", "config": self.c, "identity": agent, "owner_auth": tag}
        with patch.object(runtime, "check_system_tool"), patch.object(runtime, "help_check"):
            for scope in ("", "kind=0", conditions):
                tag[2] = scope
                tag[3] = schnorr_sign(owner_key, owner_digest(agent, scope)).hex()
                cmd, env, _ = runtime.prepare(self.store, doc, tools=self.tools)
                self.assertNotIn(tag[3], str(cmd))
                if scope == "":
                    self.assertEqual(json.loads(env["BUZZ_AUTH_TAG"]), tag)
                else:
                    self.assertNotIn("BUZZ_AUTH_TAG", env)
            tag[3] = "00" * 64
            with self.assertRaises(Error) as error:
                runtime.prepare(self.store, doc, tools=self.tools)
            self.assertEqual(error.exception.code, "invalid_attestation")

    def launch(self, login):
        config.validate(self.c)
        self.assertTrue(config.current(self.c))
        with self.assertRaises(Error) as caught:
            config.require_goose(self.c)
        self.assertEqual(caught.exception.code, "dedicated_required")
        doc = {"id": "fixture", "config": self.c, "identity": "ab" * 32}
        ambient = {k: "SYNTHETIC-PRIVATE" for k in ("HOME", "PATH", "LD_PRELOAD", "OPENAI_API_KEY",
                   "CODEX_PATH", "CODEX_HOME", "CLAUDE_CODE_EXECUTABLE", "ANTHROPIC_API_KEY",
                   "PI_CODING_AGENT_DIR", "BUZZ_PRIVATE_KEY", "NODE_OPTIONS")}
        with (patch.dict(os.environ, ambient), patch.object(runtime, "check_system_tool"),
              patch.object(runtime, "public", return_value=doc["identity"]), patch.object(runtime, "help_check"),
              patch.object(runtime.subprocess, "Popen", return_value=Mock(wait=lambda: 0)) as child):
            runtime.configure_harness(self.store, doc, tools=self.tools)
            self.assertEqual(child.call_args.args, (login,))
            setup = child.call_args.kwargs
            self.assertEqual(set(setup), {"env", "cwd", "umask"})
            self.assertEqual(setup["umask"], 0o077)
            self.assertNotIn("BUZZ_PRIVATE_KEY", setup["env"])
            for tools in (None, self.tools):
                with patch.object(runtime, "tool", side_effect=lambda name, root: str(self.tools / name)):
                    cmd, env, cwd = runtime.prepare(self.store, doc, tools=tools)
                self.assertEqual(cmd[0], str(self.tools / "buzz-acp"))
                self.assertEqual(cmd[cmd.index("--agent-command") + 1], self.c["harness"]["command"])
                self.assertEqual(cmd[cmd.index("--agent-args") + 1], "")
                self.assertEqual(cmd[cmd.index("--permission-mode") + 1], "dont-ask")
                self.assertEqual(cmd[cmd.index("--respond-to") + 1], "owner-only")
                self.assertEqual(cwd, setup["cwd"])
                self.assertEqual(env["HOME"], setup["env"]["HOME"])
                self.assertNotIn("GOOSE_DISABLE_KEYRING", env)
                if self.c["harness"]["kind"] == "codex":
                    session = json.loads(env["CODEX_CONFIG"])
                    self.assertNotIn("approval_mode", env["CODEX_CONFIG"])
                    self.assertNotIn(env["BUZZ_PRIVATE_KEY"], env["CODEX_CONFIG"])
                    self.assertEqual(session["mcp_servers"]["buzz_thread"], {
                        "command": "/usr/bin/python3", "required": True,
                        "args": ["-I", str((tools or self.store.root.parent) / "worker.pyz"),
                                 "--reply-tool", str(self.store.root), "fixture"]})
                else:
                    self.assertNotIn("CODEX_CONFIG", env)
                self.assertNotIn("SYNTHETIC-PRIVATE", str((cmd, env, setup)))
            return env

    def test_codex_invocation(self):
        env = self.launch(["/usr/local/bin/codex", "login", "--device-auth"])
        self.assertEqual(env["CODEX_PATH"], "/usr/local/bin/codex")
        self.assertEqual(env["CODEX_HOME"], str(self.agent / "home/.codex"))

    @patch.object(runtime, "node_version")
    def test_pi_invocation(self, node):
        self.c["harness"] = {"kind": "pi", "command": "/usr/local/bin/pi-acp"}
        self.c["provider"] = {"kind": "pi-managed"}
        env = self.launch(["/usr/local/bin/pi", "--no-session", "--no-tools", "--no-extensions"])
        self.assertEqual(env["PI_ACP_PI_COMMAND"], "/usr/local/bin/pi")
        self.assertEqual(env["PI_CODING_AGENT_DIR"], str(self.agent / "home/.pi/agent"))
        self.assertEqual(env["PI_SKIP_VERSION_CHECK"], "1")
        self.assertEqual(env["PI_OFFLINE"], "1")
        self.assertEqual(node.call_count, 3)

    def test_pi_refuses_iron_failure_before_publication_or_launch(self):
        self.c["harness"] = {"kind": "pi", "command": "/usr/local/bin/pi-acp"}
        self.c["provider"] = {"kind": "pi-managed"}
        doc = {"version": 1, "id": "fixture", "config": self.c, "identity": "ab" * 32,
               "revision": 1, "desired": "running"}
        self.store.save(doc)
        for code in ("iron_invalid", "iron_trust", "iron_unavailable"):
            with (self.subTest(code=code),
                  patch.object(runtime, "check_harness"), patch.object(runtime, "help_check"),
                  patch.object(runtime, "public", return_value=doc["identity"]),
                  patch.object(runtime.signal, "signal"), patch.object(runtime, "notify_startup"),
                  patch.object(runtime, "publish_profile") as publish,
                  patch.object(runtime.subprocess, "Popen") as launch,
                  patch("buzz_server.iron_route.environment", side_effect=Error(code, "PRIVATE")) as connect):
                self.assertEqual(runtime.worker(self.store, "fixture", dedicated=True, tools=self.tools, iron={}), 80)
                connect.assert_called_once_with({}, "pi")
                launch.assert_not_called()
                publish.assert_not_called()
                self.assertNotIn("PRIVATE", (self.agent / "events.jsonl").read_text())

    def test_pi_refuses_node_shadowed_by_agent_tools(self):
        self.c["harness"] = {"kind": "pi", "command": "/usr/local/bin/pi-acp"}
        (self.tools / "node").symlink_to("/no/such/node")
        with (patch.object(runtime, "check_harness"), self.assertRaises(Error) as caught):
            runtime.harness_context(self.store, {"id": "fixture", "config": self.c}, tools=self.tools)
        self.assertEqual(caught.exception.code, "prerequisite_missing")

    def test_claude_code_invocation(self):
        self.c["harness"] = {"kind": "claude-code", "command": "/usr/local/bin/claude-agent-acp"}
        self.c["provider"] = {"kind": "claude-code-managed"}
        env = self.launch(["/usr/local/bin/claude", "auth", "login", "--console"])
        self.assertEqual(env["CLAUDE_CODE_EXECUTABLE"], "/usr/local/bin/claude")
        self.assertEqual(env["CLAUDE_AGENT_ACP_PROTOCOL"], "v1")
        self.assertEqual(env["CLAUDE_CONFIG_DIR"], str(self.agent / "home/.claude"))
        self.assertEqual(env["DISABLE_AUTOUPDATER"], "1")

    def test_inconsistent_or_custom_command_refused(self):
        for harness in ({"kind": "codex", "command": "/tmp/codex-acp"},
                        {"kind": "codex", "command": "/usr/local/bin/codex-acp", "args": ["extra"]},
                        {"kind": "goose", "command": "/usr/local/bin/codex-acp"},
                        {"kind": [], "command": "/usr/local/bin/codex-acp"}):
            with self.assertRaises(Error):
                config.validate({**self.c, "harness": harness})

    def test_system_tool_permissions(self):
        def info(path):
            return SimpleNamespace(st_uid=0, st_mode=stat.S_IFDIR | 0o755) if path.name != "codex" else tool
        with patch.object(Path, "lstat", info), patch.object(os, "access", return_value=True):
            tool = SimpleNamespace(st_uid=0, st_mode=stat.S_IFREG | 0o755)
            runtime.check_system_tool("/usr/local/bin/codex")
            for uid, mode in ((0, 0o775), (0, 0o4755), (123, 0o755)):
                tool = SimpleNamespace(st_uid=uid, st_mode=stat.S_IFREG | mode)
                with self.assertRaises(Error):
                    runtime.check_system_tool("/usr/local/bin/codex")
