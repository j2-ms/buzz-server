"""Operator CLI routing with synthetic NSS, tools, target and system manager."""
import ast
import contextlib
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import struct
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from buzz_server import cli, dependencies, release
from buzz_server.account_commands import Commands
from buzz_server.account_supervisor import AccountSystemd
from buzz_server.account_lifecycle import Lifecycle, manifest_path
from buzz_server.errors import Error
from buzz_server.storage import atomic, read_json, write_json
import test_accounts
from test_account_supervisor import FakeCommands


OPERATOR_NPUB = "npub14w46h2at4w46h2at4w46h2at4w46h2at4w46h2at4w46h2at4w4scf6zts"


class OperatorPublicKeyTests(unittest.TestCase):
    def test_guided_key_formats(self):
        self.assertEqual(cli.operator_public_key(OPERATOR_NPUB.upper()), "ab" * 32)
        for value in (OPERATOR_NPUB[:-1], OPERATOR_NPUB.upper().replace("N", "n", 1),
                      OPERATOR_NPUB.upper().replace("S", "ſ", 1), "AB" * 32, "g0" * 32, "ab" * 31):
            with self.subTest(value=value):
                self.assertIsNone(cli.operator_public_key(value))


class DedicatedCliTests(unittest.TestCase):
    def setUp(self):
        test_accounts.AccountTests.setUp(self)
        self.units = self.store.root.parent / "units"
        self.prompt = self.store.root.parent / "prompt"
        atomic(self.prompt, b"SYNTHETIC-PRIVATE-PROMPT")
        self.config = self.store.root.parent / "config.json"
        write_json(self.config, {"relay_url": "wss://relay.example.test", "owner": "ab" * 32,
                   "profile": {"name": "Fixture", "about": "", "avatar": ""},
                   "prompt_file": str(self.prompt), "provider": {"kind": "goose-managed"},
                   "harness": {"kind": "goose", "command": "/unused/goose"}})
        self.model = None
        self.target_doc = None
        self.startup_status = b""
        self.private_state = b"SYNTHETIC-PRIVATE-STATE"
        self.requests = []
        self.selection_payloads = []
        self.installs = []
        self.deployment_files = {}
        self.run.side_effect = self.system_run
        self.packages = ({"name": "fixture", "members": {n: (n, len(n)) for n in ("buzz", "buzz-acp", "goose")}},)
        patch("buzz_server.account_lifecycle.dependencies.PACKAGES", self.packages).start()
        tools = self.store.root / "tools/bin"
        tools.mkdir(mode=0o700, parents=True)
        (self.store.root / "tools").chmod(0o700)
        for name in ("buzz", "buzz-acp", "goose"):
            atomic(tools / name, name.encode())
            (tools / name).chmod(0o700)
        self.acquire = patch("buzz_server.account_lifecycle.dependencies.acquire",
                             side_effect=AssertionError("ordinary create must reuse installed private tools")).start()

        def root_file(supervisor, path, *, exact=True, missing=False):
            if self.model is None:
                self.model = FakeCommands(self.bindings.root)
                self.model.binding = supervisor.binding
                self.model.unit_path = supervisor.commands.unit_path
                self.model.stage_path = supervisor.commands.stage_path
            if path not in self.model.files:
                if missing:
                    return False
                raise Error("unit_conflict", "Synthetic missing unit")
            if exact and self.model.files[path] != supervisor.content():
                raise Error("unit_conflict", "Synthetic wrong unit")
            return "notify" if exact else True

        patch("buzz_server.account_supervisor.AccountSystemd.root_file", root_file).start()
        patch.object(AccountSystemd, "replacement_installed", lambda unit: self.model.files[unit.commands.unit_path] == unit.content()).start()
        patch.object(Commands, "stage_deployment", self.stage_deployment).start()
        patch.object(Commands, "deployment_file", self.verify_deployment_file).start()

    def stage_deployment(self, slot, files, *, prompt=False):
        base = Path("/var/lib/buzz-server") / self.model.binding.service
        directory = base / (f"prompt-{slot}" if prompt else f"worker-{slot}")
        for name, path in files.items():
            self.deployment_files[directory / name] = path.read_bytes()

    def verify_deployment_file(self, path, *_):
        self.assertIn(path, self.deployment_files)
        data = self.deployment_files[path]
        return SimpleNamespace(st_dev=1, st_ino=id(data), st_ctime_ns=1, st_size=len(data))

    def system_run(self, argv, **kwargs):
        from types import SimpleNamespace
        output = b""
        if argv == ["/usr/bin/sudo", "--validate"]:
            self.assertIsNone(kwargs["timeout"])
            self.assertFalse(kwargs["capture_output"])
            self.assertIsNone(kwargs["input"])
            return SimpleNamespace(returncode=0, stdout=b"")
        if argv[0] == "/usr/bin/sudo":
            self.assertEqual(argv[1], "--non-interactive")
            argv = [argv[0], *argv[2:]]
        if argv[:2] == ["/usr/bin/systemctl", "--system"]:
            if "--property=StatusText" in argv:
                output = self.startup_status
            else:
                properties = argv[-1].removeprefix("--property=").split(",")
                output = self.model.show(properties) if self.model else FakeCommands.missing(argv[3], properties)
        elif argv[:3] == ["/usr/bin/sudo", "--", "/usr/bin/systemctl"]:
            self.assertEqual(argv[3], "--system")
            if argv[4] == "daemon-reload":
                self.assertEqual(len(argv), 5)
                self.model.reload()
            else:
                if argv[4] == "--no-block":
                    self.assertEqual(argv[5], "start")
                    argv.pop(4)
                self.assertEqual(len(argv), 6)
                self.assertEqual(argv[5], self.model.binding.service)
                self.model.control(argv[4])
        elif argv[:3] == ["/usr/bin/sudo", "--", "/usr/bin/install"]:
            self.assertEqual(argv[3:11], ["-T", "-o", "0", "-g", "0", "-m", "0644", "--"])
            self.assertEqual(argv[-1], str(self.model.stage_path))
            self.model.stage_unit(Path(argv[-2]))
        elif argv[:3] == ["/usr/bin/sudo", "--", "/usr/bin/ln"]:
            self.assertEqual(argv[3:], ["-T", "--", str(self.model.stage_path), str(self.model.unit_path)])
            self.model.publish_unit()
        elif argv[:3] == ["/usr/bin/sudo", "--", "/usr/bin/cmp"]:
            self.assertEqual(argv[3:5], ["--silent", "--"])
            self.assertEqual(len(argv), 7)
            self.assertIsNone(kwargs["input"])
            matches = self.deployment_files[Path(argv[-1])] == Path(argv[-2]).read_bytes()
            return SimpleNamespace(returncode=0 if matches else 1, stdout=b"", stderr=b"")
        elif argv[:3] == ["/usr/bin/sudo", "--", "/usr/bin/mv"]:
            self.assertEqual(argv[3:], ["-T", "--", str(self.model.stage_path), str(self.model.unit_path)])
            self.model.replace_unit()
        elif argv[:3] == ["/usr/bin/sudo", "--", "/usr/bin/sync"]:
            self.assertEqual(argv[3:], ["-f", "--", str(self.model.unit_path.parent)])
        elif argv[:3] == ["/usr/bin/sudo", "--", "/usr/bin/rm"]:
            self.assertEqual(argv[3], "--")
            self.assertIn(argv[4], [str(self.model.stage_path), str(self.model.unit_path)])
            self.model.unlink_unit(stage=argv[4] == str(self.model.stage_path))
        else:
            self.assertEqual(argv[:4], ["/usr/bin/sudo", "--user=#" + str(self.entry.pw_uid),
                                       "--group=#" + str(self.entry.pw_gid), "--"])
            self.assertEqual(argv[4:11], ["/usr/bin/env", "-i", "PATH=/usr/bin:/bin", "LANG=C.UTF-8",
                                         f"HOME={self.entry.pw_dir}", "/usr/bin/python3", "-I"])
            self.assertNotIn("SYNTHETIC-PRIVATE", " ".join(argv))
            assignments = {n.targets[0].id: n.value for n in ast.parse(argv[-1]).body
                           if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)}
            operation = ast.literal_eval(assignments["OPERATION"])
            request = json.loads(kwargs["input"]) if kwargs.get("input") else {}
            self.requests.append((operation, request))
            if operation == "install":
                stream = kwargs["stdin"]
                header = json.loads(stream.read(struct.unpack("!I", stream.read(4))[0]))
                self.assertEqual(set(header), {"worker.pyz", "buzz", "buzz-acp", "goose"})
                worker = stream.read(header["worker.pyz"]["size"])
                with zipfile.ZipFile(io.BytesIO(worker)) as archive:
                    self.assertNotIn("buzz_server/cli.py", archive.namelist())
                    self.assertNotIn("buzz_server/release.py", archive.namelist())
                    self.assertIn("__main__.py", archive.namelist())
                self.installs.append(header)
                result = {"installed": True}
            elif operation == "apply":
                identity = self.target_doc["identity"] if self.target_doc else getattr(self, "initial_identity", "cd" * 32)
                self.target_doc = {"identity": identity, "revision": request["revision"], "desired": "stopped",
                                   "profile": request["config"]["profile"], "owner": request["config"]["owner"],
                                   "sender_policy": cli.config.sender_policy(request["config"])}
                result = {"identity": identity, "revision": request["revision"]}
            elif operation in {"senders-check", "senders-set"}:
                doc = self.target_doc
                self.assertEqual(request["identity"], doc["identity"])
                self.assertNotIn("config", request)
                self.assertNotIn("prompt", request)
                for peer in request["sender_policy"]["allowlist"] + request["previous"]["allowlist"]:
                    self.assertNotIn(peer, " ".join(argv))
                if doc["revision"] == request["revision"]:
                    self.assertEqual(request["sender_policy"], doc["sender_policy"])
                else:
                    self.assertEqual(request["revision"], doc["revision"] + 1)
                    self.assertEqual(request["previous"], doc["sender_policy"])
                if operation == "senders-check":
                    result = ({"owner": doc["owner"], "configuration": "12" * 32}
                              if getattr(self, "selection_supported", True) else {"unsupported_selection": True})
                else:
                    self.assertFalse(self.model.active or self.model.enabled)
                    self.assertEqual(doc["desired"], "stopped")
                    self.assertEqual(request["configuration"], "12" * 32)
                    doc.update(sender_policy=request["sender_policy"], revision=request["revision"])
                    result = {"applied": True}
            elif operation in {"profile-show", "profile-set"}:
                self.assertEqual(request["identity"], self.target_doc["identity"])
                if operation == "profile-show":
                    self.assertEqual(set(request), {"identity", "revision", "pending"})
                    self.assertIn(request["revision"] - self.target_doc["revision"], (0, 1) if request["pending"] else (0,))
                    result = {"profile": self.target_doc["profile"]}
                else:
                    self.assertEqual(set(request), {"identity", "revision", "profile"})
                    self.assertEqual(self.target_doc["desired"], "stopped")
                    if request["revision"] == self.target_doc["revision"]:
                        self.assertEqual(request["profile"], self.target_doc["profile"])
                    else:
                        self.assertEqual(request["revision"], self.target_doc["revision"] + 1)
                    self.target_doc.update(request)
                    result = {"applied": True}
            elif operation == "desired":
                self.target_doc["desired"] = request["desired"]
                result = {"applied": True}
            elif operation == "selection-check":
                self.assertEqual(request["identity"], self.target_doc["identity"])
                payload = assignments["PAYLOAD"]
                self.selection_payloads.append(Path(ast.literal_eval(payload.args[0])).name if isinstance(payload, ast.Call) else None)
                for peer in request["sender_policy"]["allowlist"]:
                    self.assertNotIn(peer, " ".join(argv))
                result = {"applied": True} if getattr(self, "selection_supported", True) else {"unsupported_selection": True}
            elif operation == "principal":
                result = {"owner": read_json(self.config)["owner"]}
            elif operation == "charter-check":
                self.assertEqual(request["identity"], self.target_doc["identity"])
                self.assertEqual(request["revision"], self.target_doc["revision"])
                result = {"configuration": getattr(self, "target_digest", "ac" * 32),
                          "desired": self.target_doc["desired"]}
            elif operation == "enroll":
                if "owner_auth" in request:
                    self.assertNotIn(request["owner_auth"][3], " ".join(argv))
                self.target_doc["revision"] = request["revision"]
                result = {"applied": True}
            elif operation == "delete":
                self.target_doc = None
                result = {"applied": True}
            elif operation == "inference":
                self.assertFalse(kwargs["capture_output"])
                result = None
            else:
                raise AssertionError(operation)
            output = json.dumps(result).encode()
        return SimpleNamespace(returncode=0, stdout=output)

    def call(self, *args, structured=True, success=True):
        out, err = io.StringIO(), io.StringIO()
        if not structured:
            out.isatty = err.isatty = lambda: True
        argv = ["--state-dir", str(self.store.root), "--unit-dir", str(self.units)]
        if structured:
            argv.insert(0, "--json")
        mock_private = (patch("buzz_server.terminal._private_line", side_effect=lambda label: input(label))
                        if args[0] == "create" and not structured else contextlib.nullcontext())
        mock_approval = (patch("buzz_server.terminal._decision_line", side_effect=lambda: (input("") + "\n").encode())
                         if args[0] == "create" and not structured else contextlib.nullcontext())
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock_private, mock_approval:
            code = cli.main([*argv, *args])
        self.assertEqual(code, 0 if success else 1, err.getvalue())
        self.assertNotIn("SYNTHETIC-PRIVATE", out.getvalue() + err.getvalue())
        if structured:
            response = json.loads(out.getvalue() if success else err.getvalue())
            self.assertEqual(response["schema_version"], 1)
            self.assertEqual(response["operation"], args[0])
            if success:
                self.assertEqual(err.getvalue(), "")
            else:
                self.assertEqual(out.getvalue(), "")
            return response["data"] if success else response["error"]
        return out.getvalue()

    def create(self):
        return self.call("create", "assistant", "--account", "fixture", "--config", str(self.config))

    def test_hold_proves_absence_without_trusting_target_and_release_stays_stopped(self):
        original = self.create()
        self.call("start", "assistant")
        self.requests.clear()
        self.model.effects.clear()
        held = self.call("hold", "assistant")
        self.assertEqual(self.model.effects, ["disable", "stop", "unlink-unit", "reload"])
        self.assertFalse(self.model.loaded or self.model.enabled or self.model.active)
        self.assertTrue(held["hold"]["worker_cgroup_empty"])
        self.assertFalse(held["hold"]["access_revoked"])
        self.assertIn("external access remain", self.call("status", "assistant", structured=False))
        self.assertEqual(self.call("hold", "assistant"), held)
        self.assertEqual(self.call("fleet")["agents"][0]["hold"], held["hold"])
        for op in ("start", "restart", "delete", "stop"):
            self.assertEqual(self.call(op, "assistant", success=False)["code"], "agent_held")
        self.assertEqual(self.requests, [])
        self.assertEqual(self.model.effects, ["disable", "stop", "unlink-unit", "reload"])
        # An orphaned wants link can take effect when the service reappears.
        self.model.enabled = True
        released = self.call("release", "assistant")
        self.assertEqual(self.model.effects[-2:], ["disable", "stop"])
        self.assertNotIn("hold", released)
        self.assertTrue(self.model.loaded)
        self.assertFalse(self.model.enabled or self.model.active)
        self.assertEqual(self.target_doc["desired"], "stopped")
        self.assertEqual(self.call("start", "assistant")["identity"], original["identity"])

    def test_hold_and_release_recover_after_interruption_and_refuse_foreign_fragments(self):
        original = self.create()
        self.call("start", "assistant")
        self.model.fail = "unlink-unit"
        self.call("hold", "assistant", success=False)
        self.assertEqual(self.call("start", "assistant", success=False)["code"], "agent_held")
        self.assertEqual(self.call("status", "assistant", success=False)["code"], "hold_unverified")
        self.model.fail = None
        self.assertTrue(self.call("hold", "assistant")["hold"]["managed_restart_blocked"])
        self.model.files[self.model.unit_path] = b"foreign"
        self.call("release", "assistant", success=False)
        self.assertEqual(self.model.files.pop(self.model.unit_path), b"foreign")
        self.model.fail = "publish"
        self.call("release", "assistant", success=False)
        self.assertEqual(self.call("start", "assistant", success=False)["code"], "agent_held")
        self.model.fail = None
        released = self.call("release", "assistant")
        self.assertEqual(released["identity"], original["identity"])
        self.assertEqual(released["desired"], "stopped")

    def test_hold_refuses_remaining_processes_without_removing_the_unit(self):
        self.create()
        self.model.overrides["ControlGroup"] = "/synthetic"
        with patch("buzz_server.account_supervisor.cgroup_empty", return_value=False):
            self.assertEqual(self.call("hold", "assistant", success=False)["code"], "stop_unverified")
        self.assertIn(self.model.unit_path, self.model.files)
        self.assertEqual(self.call("start", "assistant", success=False)["code"], "agent_held")
        self.model.overrides.clear()
        self.assertTrue(self.call("hold", "assistant")["hold"]["managed_restart_blocked"])

    def test_hold_restores_the_original_exec_worker_as_exec(self):
        self.create()
        self.model.overrides.update(Type="exec", NotifyAccess="none")
        unit = AccountSystemd(self.model).content(legacy=True)
        self.model.files[self.model.unit_path] = self.model.loaded_definition = unit
        original = AccountSystemd.root_file

        def legacy(supervisor, path, **options):
            if self.model.files.get(path) == unit and options.get("exact", True):
                return "exec"
            return original(supervisor, path, **options)

        with patch.object(AccountSystemd, "root_file", legacy):
            self.call("hold", "assistant")
            self.call("release", "assistant")
        self.assertEqual(self.model.loaded_definition, unit)

    def test_profile_is_public_only_and_preserves_runtime_and_policy(self):
        original = read_json(self.config)
        write_json(self.config, {**original, "sender_policy": {"mode": "allowlist", "allowlist": ["ef" * 32]}})
        created = self.create()
        ref = {key: created[key] for key in ("id", "identity", "revision")}
        self.assertEqual(self.call("profile", "show", "assistant"), {**ref, "profile": original["profile"]})
        self.prompt.unlink()
        self.config.unlink()
        self.requests.clear()
        profile = {"name": "Renamed", "about": "Synthetic\nprofile", "avatar": "https://example.test/a.png"}
        write_json(self.config, profile)
        edited = self.call("profile", "set", "assistant", "--file", str(self.config))
        self.assertEqual(edited["identity"], created["identity"])
        self.assertEqual(edited["revision"], created["revision"] + 1)
        self.assertEqual(edited["configuration"], created["configuration"])
        self.assertEqual(edited["desired"], "stopped")
        self.assertEqual(json.loads(self.call("profile", "show", "assistant", structured=False)), profile)
        self.call("start", "assistant")
        updated = {**profile, "name": "Updated"}
        write_json(self.config, updated)
        restarted = self.call("profile", "set", "assistant", "--file", str(self.config))
        self.assertTrue(restarted["runtime_started"])
        self.assertEqual(restarted["identity"], ref["identity"])
        self.assertEqual(self.call("profile", "show", "assistant"),
                         {**ref, "revision": ref["revision"] + 2, "profile": updated})
        self.assertNotIn("apply", [op for op, _ in self.requests])
        self.assertNotIn("Renamed", manifest_path(self.bindings, "assistant").read_text())

    def test_profile_rejects_unsafe_input_and_untrusted_target_reports(self):
        original = read_json(self.config)["profile"]
        self.assertEqual(self.call("profile", "show", "assistant", success=False)["code"], "dedicated_required")
        self.create()
        self.call("start", "assistant")
        self.requests.clear()
        for bad in (None, {}, {**original, "prompt": "SYNTHETIC-PRIVATE"}, {**original, "name": ""},
                    {**original, "about": "\ud800"}, {**original, "avatar": "http://example.test/a.png"}):
            write_json(self.config, bad)
            self.assertEqual(self.call("profile", "set", "assistant", "--file", str(self.config),
                                       success=False)["code"], "invalid_config")
        write_json(self.config, original)
        self.config.chmod(0o644)
        self.assertEqual(self.call("profile", "set", "assistant", "--file", str(self.config),
                                   success=False)["code"], "invalid_config")
        self.assertFalse(self.requests)
        for report in ({"profile": {**original, "prompt": "SYNTHETIC-PRIVATE"}},
                       {"profile": original, "secret": "SYNTHETIC-PRIVATE"}, {"profile": {"name": 1}}):
            with patch.object(Commands, "target", return_value=json.dumps(report).encode()):
                self.assertEqual(self.call("profile", "show", "assistant", success=False)["code"], "target_report")
        self.assertTrue(self.call("status", "assistant")["runtime_started"])

    def interrupt_profile_before_save(self):
        original = read_json(self.config)["profile"]
        self.create()
        profile_file = self.config.parent / "profile.json"
        proposed = {**original, "name": "Pending"}
        write_json(profile_file, proposed)
        command = ("profile", "set", "assistant", "--file", str(profile_file))
        with patch("buzz_server.account_lifecycle.Lifecycle.target",
                   side_effect=[{"applied": True}, Error("account_command_failed", "Synthetic write failure")]):
            self.assertEqual(self.call(*command, success=False)["code"], "account_command_failed")
        status = self.call("status", "assistant")
        self.assertEqual(status["revision"], 2)
        self.assertEqual(status["desired"], "stopped")
        self.assertIs(status["configuration"]["profile_change_pending"], True)
        for flags in ([], ["--verbose"]):
            output = self.call("status", "assistant", *flags, structured=False)
            self.assertIn("buzz-server profile set assistant", output)
            self.assertNotIn("buzz-server start assistant", output)
        self.assertEqual(self.call("profile", "show", "assistant")["profile"], original)
        self.assertEqual(self.target_doc["revision"], 1)
        return command, proposed

    def test_interrupted_profile_before_save_preserves_intent_and_allows_readback_and_retry(self):
        command, proposed = self.interrupt_profile_before_save()
        write_json(command[-1], {**proposed, "name": "Different"})
        self.run.reset_mock()
        for args in (command, ("owner", "clear", "assistant"), ("start", "assistant")):
            self.assertEqual(self.call(*args, success=False)["code"], "configuration_incomplete")
        self.run.assert_not_called()
        write_json(command[-1], proposed)
        result = self.call(*command)
        self.assertEqual(result["revision"], 2)
        self.assertNotIn("profile_change_pending", result["configuration"])
        self.assertEqual(self.call("profile", "show", "assistant")["profile"], proposed)
        self.assertTrue(self.call("start", "assistant")["runtime_started"])

    def test_interrupted_profile_then_full_replacement_still_allows_grant_repair(self):
        command, _ = self.interrupt_profile_before_save()
        replace = ("configure", "assistant", "--config", str(self.config))
        with patch("buzz_server.account_lifecycle.Lifecycle.apply",
                   side_effect=Error("account_command_failed", "Synthetic expired grant")):
            self.assertEqual(self.call(*replace, success=False)["code"], "account_command_failed")
        status = self.call("status", "assistant")
        self.assertNotIn("profile_change_pending", status["configuration"])
        self.assertIsNone(status["configuration"]["sender_policy"])
        self.assertFalse(self.call("owner", "clear", "assistant")["grant_installed"])
        for args in (command, ("start", "assistant")):
            self.assertEqual(self.call(*args, success=False)["code"], "configuration_incomplete")
        self.assertEqual(self.call(*replace)["desired"], "stopped")
        self.assertTrue(self.call("start", "assistant")["runtime_started"])

    def test_lost_profile_acknowledgment_blocks_start_and_permits_retry(self):
        profile = read_json(self.config)["profile"]
        self.create()
        self.call("start", "assistant")
        write_json(self.config, {**profile, "name": "Updated"})
        command = ("profile", "set", "assistant", "--file", str(self.config))

        def lose_ack(argv, **kwargs):
            result = self.system_run(argv, **kwargs)
            if self.requests[-1][0] == "profile-set":
                result.stdout = b'{"applied":true,"extra":"SYNTHETIC-PRIVATE"}'
            return result

        with patch("buzz_server.account_commands.run", side_effect=lose_ack):
            self.assertEqual(self.call(*command, success=False)["code"], "target_report")
        self.assertEqual(self.call("profile", "show", "assistant")["profile"]["name"], "Updated")
        self.assertEqual(self.call("start", "assistant", success=False)["code"], "configuration_incomplete")
        self.assertEqual(self.call("status", "assistant")["desired"], "stopped")
        self.assertEqual(self.call(*command)["revision"], 2)
        self.assertEqual(self.call("profile", "show", "assistant")["profile"]["name"], "Updated")
        self.assertTrue(self.call("start", "assistant")["runtime_started"])

    def upgrade_fixture(self):
        packages = ({"name": "buzz", "version": "desktop-v1.2.3", "sha256": "ab" * 32},
                    {"name": "goose", "version": "v4.5.6", "sha256": "cd" * 32})

        def stage(directory, **kwargs):
            for name in dependencies.NAMES:
                (directory / name).write_bytes(name.encode())

        return (patch.object(dependencies, "PACKAGES", packages), patch.object(dependencies, "stage_pins", side_effect=stage))

    def test_dedicated_codex_lifecycle_preserves_harness_and_identity(self):
        self.check_harness_lifecycle("codex", "Codex", "codex", "codex-acp")

    @patch("buzz_server.runtime.node_version")
    def test_dedicated_pi_lifecycle_preserves_harness_and_identity(self, node):
        self.check_harness_lifecycle("pi", "Pi", "pi", "pi-acp")
        node.assert_called()

    def test_dedicated_claude_lifecycle_preserves_harness_and_identity(self):
        self.check_harness_lifecycle("claude-code", "Claude Code", "claude", "claude-agent-acp")

    @patch("buzz_server.runtime.check_system_tool")
    def check_harness_lifecycle(self, kind, display, cli_name, adapter, check):
        alternate_command = "/usr/local/bin/" + adapter
        original = read_json(self.config)
        alternate = {**original, "harness": {"kind": kind, "command": alternate_command},
                     "provider": {"kind": kind + "-managed"}}
        write_json(self.config, alternate)
        created = self.create()
        self.assertEqual(created["configuration"]["harness"], kind)
        self.assertEqual(created["configuration"]["provider"], kind + "-managed")
        if kind == "pi":
            self.assertEqual(created["configuration"]["tool_permissions"], cli.pi.permissions())
            status = self.call("status", "assistant", "--verbose", structured=False)
            self.assertIn(cli.pi.WARNING, " ".join(status.split()))
        self.assertEqual(self.requests[-1][1]["config"]["harness"], alternate["harness"])
        self.assertEqual({entry.args[0] for entry in check.call_args_list},
                         {"/usr/local/bin/" + cli_name, alternate_command})
        with patch("sys.stdin.isatty", return_value=True):
            self.assertIn(display + " setup closed", self.call("inference", "configure", "assistant", structured=False))
        self.assertEqual(self.requests[-1][0], "inference")
        self.call("start", "assistant")
        write_json(self.config, original)
        effects = list(self.model.effects)
        refusal = self.call("configure", "assistant", "--config", str(self.config), success=False)
        self.assertEqual(refusal["code"], "harness_mismatch")
        self.assertEqual(self.model.effects, effects)
        write_json(self.config, alternate)
        configured = self.call("configure", "assistant", "--config", str(self.config))
        self.assertEqual(configured["identity"], created["identity"])
        self.assertTrue(configured["runtime_started"])
        packages, staging = self.upgrade_fixture()
        with packages, staging:
            self.call("worker", "upgrade", "assistant")
        self.assertEqual(self.call("worker", "rollback", "assistant")["configuration"]["harness"], kind)
        self.assertEqual(self.call("list")["agents"][0]["configuration"]["harness"], kind)
        self.call("stop", "assistant")
        with patch("sys.stdin.isatty", return_value=True):
            self.assertIn(display + " setup closed", self.call("inference", "configure", "assistant", structured=False))
        self.assertEqual(self.call("start", "assistant")["identity"], created["identity"])
        self.assertTrue(self.call("delete", "assistant")["data_retained"])

    def test_missing_adapter_refuses_before_binding(self):
        with (patch("builtins.input", side_effect=["", "", "", OPERATOR_NPUB, "wss://relay.example.test", "Test instructions", "yes"]),
              patch("sys.stdin.isatty", return_value=True),
              patch("buzz_server.runtime.check_system_tool", side_effect=Error("prerequisite_missing", "synthetic")) as check):
            self.call("create", "assistant", "--account", "fixture", "--harness", "codex", structured=False, success=False)
        check.assert_called_once_with("/usr/local/bin/codex-acp")
        self.assertFalse(self.bindings.path("assistant").exists())
        self.assertFalse(self.requests)

    def test_named_worker_upgrade_reports_selection_and_rolls_back_after_failed_startup(self):
        created = self.create()
        self.call("start", "assistant")
        before_revision = self.target_doc["revision"]
        packages, staging = self.upgrade_fixture()
        original_control = self.model.control

        def control(operation):
            original_control(operation)
            if operation == "start":
                self.model.overrides.update(ActiveState="failed", MainPID="0", ExecMainCode="1", ExecMainStatus="76")

        with packages, staging as fetch, patch.object(self.model, "control", side_effect=control):
            failed = self.call("worker", "upgrade", "assistant", success=False)
            fetch.assert_called_once()
        self.assertEqual(failed["code"], "local_runtime")
        self.assertIn("worker rollback assistant", failed["message"])
        status = self.call("status", "assistant")
        self.assertEqual(status["deployment"]["selected_worker"]["tools"]["goose"]["version"], "v4.5.6")
        self.assertTrue(status["deployment"]["worker_rollback_available"])
        self.assertIsNone(status["deployment"]["running_worker"])
        self.model.overrides.clear()
        rolled_back = self.call("worker", "rollback", "assistant")
        self.assertEqual(rolled_back["identity"], created["identity"])
        self.assertEqual(rolled_back["revision"], before_revision)
        self.assertEqual(self.target_doc["desired"], "running")
        self.assertTrue(rolled_back["runtime_started"])
        self.assertIsNone(rolled_back["deployment"]["selected_worker"])
        self.assertEqual(rolled_back["deployment"]["previous_worker"], status["deployment"]["selected_worker"])
        self.assertEqual(len(self.installs), 1)
        self.assertEqual(self.private_state, b"SYNTHETIC-PRIVATE-STATE")

    def test_prompt_revisions_are_snapshots_and_survive_configure_and_rollback(self):
        created = self.create()
        self.assertIn("prompt source: agent configuration", self.call("status", "assistant", structured=False))
        self.assertEqual(self.call("prompt", "activate", "assistant", "--file", str(self.prompt), success=False)["code"],
                         "worker_upgrade_required")
        packages, staging = self.upgrade_fixture()
        with packages, staging as fetch:
            selected = self.call("worker", "upgrade", "assistant")
            self.assertEqual(self.call("worker", "upgrade", "assistant"), selected)
            fetch.assert_called_once()
        self.assertFalse(self.model.enabled)
        self.assertIsNone(selected["deployment"]["running_worker"])
        initial = b"SYNTHETIC-PRIVATE-PROMPT"
        first = self.call("prompt", "activate", "assistant", "--file", str(self.prompt))
        self.assertEqual(first["configuration"]["prompt_source"], "approved_snapshot")
        summary = self.call("show", "assistant", structured=False)
        self.assertIn("approved snapshot revision " + first["deployment"]["prompt_revision"], " ".join(summary.split()))
        self.assertNotIn(str(self.prompt), summary)
        unit = self.model.files[self.model.unit_path]
        credential = Path(next(line.split(":", 1)[1] for line in unit.decode().splitlines() if line.startswith("LoadCredential=")))
        self.assertEqual(self.deployment_files[credential], initial)
        self.assertNotIn(initial, unit)
        self.assertNotIn(str(self.prompt).encode(), unit)
        atomic(self.prompt, b"SYNTHETIC-PRIVATE-NEXT-PROMPT")
        started = self.call("start", "assistant")
        self.assertEqual(started["deployment"]["running_worker"], selected["deployment"]["selected_worker"])
        self.assertEqual(self.deployment_files[credential], initial)
        second = self.call("prompt", "activate", "assistant", "--file", str(self.prompt))
        self.assertEqual(second["deployment"]["previous_prompt_revision"], first["deployment"]["prompt_revision"])
        self.assertTrue(second["runtime_started"])
        self.assertNotEqual(self.model.files[self.model.unit_path], unit)
        configured = self.call("configure", "assistant", "--config", str(self.config))
        self.assertEqual(configured["identity"], created["identity"])
        self.assertEqual(configured["deployment"]["prompt_revision"], second["deployment"]["prompt_revision"])
        profile_file = self.config.parent / "profile.json"
        write_json(profile_file, {"name": "Public edit", "about": "", "avatar": ""})
        renamed = self.call("profile", "set", "assistant", "--file", str(profile_file))
        self.assertEqual(renamed["deployment"], configured["deployment"])
        rolled_back = self.call("prompt", "rollback", "assistant")
        self.assertEqual(rolled_back["deployment"]["prompt_revision"], first["deployment"]["prompt_revision"])
        self.assertIn(first["deployment"]["prompt_revision"], self.call("status", "assistant", structured=False))
        self.assertEqual(self.model.files[self.model.unit_path], unit)
        self.assertEqual(self.deployment_files[credential], initial)
        self.assertEqual(self.call("worker", "rollback", "assistant", success=False)["code"], "prompt_active")
        cleared = self.call("prompt", "clear", "assistant")
        self.assertEqual(cleared["configuration"]["prompt_source"], "agent_configuration")
        self.assertIn("prompt source: agent configuration", self.call("status", "assistant", structured=False))
        self.call("worker", "rollback", "assistant")
        self.call("delete", "assistant")
        self.assertEqual(self.call("list")["agents"], [])

    def test_session_and_memory_options_survive_restart_and_partial_changes(self):
        original = read_json(self.config)
        write_json(self.config, {**original, "session_policy": "thread", "memory_enabled": False})
        created = self.create()
        self.call("start", "assistant")
        self.call("stop", "assistant")
        restarted = self.call("start", "assistant")
        self.assertEqual(restarted["configuration"]["session_policy"], "thread")
        self.assertIs(restarted["configuration"]["memory_enabled"], False)
        for changes, scope, enabled in (({}, "thread", False), ({"session_policy": "channel"}, "channel", False),
                                        ({"memory_enabled": True}, "channel", True)):
            write_json(self.config, {**original, **changes})
            result = self.call("configure", "assistant", "--config", str(self.config))
            self.assertEqual(result["identity"], created["identity"])
            self.assertEqual(result["configuration"]["session_policy"], scope)
            self.assertIs(result["configuration"]["memory_enabled"], enabled)
            request = next(data for action, data in reversed(self.requests) if action == "apply")
            self.assertEqual(request["config"].get("session_policy", "channel"), scope)
            self.assertIs(request["config"].get("memory_enabled", True), enabled)

    def test_bridge_options_require_compatible_worker(self):
        self.create()
        manifest = manifest_path(self.bindings, "assistant")
        original = read_json(manifest)
        del original["initial_bridge_options_supported"]
        write_json(manifest, original)
        write_json(self.config, {**read_json(self.config), "memory_enabled": False})
        args = ("configure", "assistant", "--config", str(self.config))
        self.assertEqual(self.call(*args, success=False)["code"], "worker_upgrade_required")
        packages, staging = self.upgrade_fixture()
        with packages, staging:
            self.call("worker", "upgrade", "assistant")
        self.call(*args)
        self.assertEqual(self.call("worker", "rollback", "assistant", success=False)["code"], "bridge_options_active")

    def test_sender_policy_reconfigure_preserves_identity_and_requires_explicit_change(self):
        created = self.create()
        self.assertEqual(created["configuration"]["sender_policy"]["mode"], "owner-only")
        original = read_json(self.config)
        peer = "ef" * 32
        write_json(self.config, {**original, "sender_policy": {"mode": "allowlist", "allowlist": [peer]}})
        configured = self.call("configure", "assistant", "--config", str(self.config))
        self.assertEqual(configured["configuration"]["sender_policy"], {"mode": "allowlist", "allowlist_count": 1})
        self.assertEqual(configured["identity"], created["identity"])
        self.assertEqual(configured["desired"], "stopped")
        self.assertNotIn(peer, self.call("status", "assistant", structured=False))
        write_json(self.config, original)
        rerun = self.call("configure", "assistant", "--config", str(self.config))
        self.assertEqual(rerun["configuration"]["sender_policy"]["mode"], "allowlist")
        write_json(self.config, {**original, "sender_policy": {"mode": "owner-only", "allowlist": []}})
        reset = self.call("configure", "assistant", "--config", str(self.config))
        self.assertEqual(reset["configuration"]["sender_policy"]["mode"], "owner-only")
        self.assertNotIn("sender_policy", self.requests[-1][1]["config"])

    def test_full_grant_requires_worker_upgrade_and_explicit_replacement(self):
        from buzz_server.identity import public, schnorr_sign
        from buzz_server.profile import owner_digest
        key = "02" * 32
        write_json(self.config, {**read_json(self.config), "owner": public(key)})
        created = self.create()
        path = manifest_path(self.bindings, "assistant")
        legacy = read_json(path)
        del legacy["initial_full_ownership_supported"]
        write_json(path, legacy)
        proof = self.prompt.parent / "tag"

        def make(scope):
            sig = schnorr_sign(key, owner_digest(created["identity"], scope)).hex()
            write_json(proof, ["auth", public(key), scope, sig])
            return sig

        cmd = ("owner", "enroll", "assistant", "--file", str(proof))
        make("kind=0")
        self.call(*cmd)
        sig = make("")
        self.assertEqual(self.call(*cmd, "--full", success=False)["code"], "worker_upgrade_required")
        packages, staging = self.upgrade_fixture()
        with packages, staging:
            self.call("worker", "upgrade", "assistant")
        self.assertEqual(self.call(*cmd, success=False)["code"], "owner_scope")
        self.assertNotIn("owner_change_pending", read_json(path))
        self.assertTrue(self.call(*cmd, "--full")["full"])
        status = self.call("status", "assistant")
        self.assertNotIn(sig, str(status) + path.read_text())
        self.assertEqual(status["configuration"]["owner_grant"], {"state": "permanent", "scope": "full"})
        self.assertEqual(self.call("worker", "rollback", "assistant", success=False)["code"], "owner_enrolled")
        self.call("start", "assistant")
        make("kind=0")
        self.assertEqual(self.call(*cmd, success=False)["code"], "stop_required")
        self.call("stop", "assistant")
        self.assertEqual(self.call(*cmd, "--full", success=False)["code"], "owner_scope")
        self.assertEqual(self.call(*cmd)["identity"], created["identity"])
        self.assertNotIn("owner_full", read_json(path))
        result = self.call("worker", "rollback", "assistant")
        self.assertFalse(result["configuration"]["full_ownership_supported"])
        self.assertEqual(result["configuration"]["owner_grant"]["scope"], "profile")

    def test_replace_temporary_grant_on_upgraded_worker(self):
        from buzz_server.identity import public, schnorr_sign
        key = "0" * 63 + "1"
        write_json(self.config, {**read_json(self.config), "owner": public(key)})
        created = self.create()
        proof = self.prompt.parent / "tag"
        manifest = manifest_path(self.bindings, "assistant")

        def grant():
            return self.call("status", "assistant")["configuration"].get("owner_grant")

        def install(*args):
            request = self.call("owner", "request", "assistant", *args)
            sig = schnorr_sign(key, bytes.fromhex(request["digest"])).hex()
            write_json(proof, ["auth", public(key), request["conditions"], sig])
            result = self.call("owner", "enroll", "assistant", "--file", str(proof))
            self.assertEqual(result["identity"], created["identity"])
            self.assertNotIn(sig, manifest.read_text() + str(self.call("status", "assistant")))

        install("--expires", "4294967295")
        self.assertEqual(grant(), {"state": "temporary", "scope": "profile", "expires": 4294967295})
        # v0.8.1 kept the cutoff only with the service account's signature.
        prior = read_json(manifest)
        del prior["initial_owner_lifetime_supported"], prior["owner_expires"]
        write_json(manifest, prior)
        self.assertEqual(grant(), {"state": "upgrade_required"})
        self.assertEqual(self.call("owner", "request", "assistant", success=False)["code"], "worker_upgrade_required")
        packages, staging = self.upgrade_fixture()
        with packages, staging:
            self.call("worker", "upgrade", "assistant")
        self.assertEqual(grant(), {"state": "legacy"})
        install()
        self.assertEqual(grant(), {"state": "permanent", "scope": "profile"})
        self.assertEqual(self.call("worker", "rollback", "assistant", success=False)["code"], "owner_enrolled")
        self.call("owner", "clear", "assistant")
        self.assertIsNone(grant())
        self.assertEqual(self.call("worker", "rollback", "assistant")["identity"], created["identity"])

    def test_owner_enrollment_retries_and_blocks_rollback_to_unsupported_worker(self):
        from buzz_server.identity import public, schnorr_sign
        key = "0" * 63 + "1"
        write_json(self.config, {**read_json(self.config), "owner": public(key)})
        created = self.create()
        manifest = manifest_path(self.bindings, "assistant")
        original = read_json(manifest)
        del original["initial_enrollment_supported"]
        write_json(manifest, original)
        self.assertEqual(self.call("owner", "request", "assistant", success=False)["code"], "worker_upgrade_required")
        packages, staging = self.upgrade_fixture()
        with packages, staging:
            self.call("worker", "upgrade", "assistant")
        request = self.call("owner", "request", "assistant")
        self.assertEqual(request["identity"], created["identity"])
        proof = self.prompt.parent / "tag"
        sig = schnorr_sign(key, bytes.fromhex(request["digest"])).hex()
        write_json(proof, ["auth", public(key), request["conditions"], sig])
        install = ("owner", "enroll", "assistant", "--file", str(proof))
        self.call("start", "assistant")
        self.assertEqual(self.call(*install, success=False)["code"], "stop_required")
        self.call("stop", "assistant")
        with patch("buzz_server.account_lifecycle.Lifecycle.target",
                   side_effect=[{"owner": public(key)}, Error("target_report", "Synthetic lost response")]):
            self.assertEqual(self.call(*install, success=False)["code"], "target_report")
        self.assertEqual(self.call("start", "assistant", success=False)["code"], "enrollment_incomplete")
        output = self.call("status", "assistant", structured=False)
        self.assertIn("buzz-server owner enroll assistant", output)
        self.assertNotIn("buzz-server start assistant", output)
        result = self.call(*install)
        self.assertEqual(result["revision"], created["revision"] + 1)
        self.assertEqual(result["revision"], self.target_doc["revision"])
        self.assertTrue(result["grant_installed"])
        self.assertFalse(result["profile_published"])
        self.assertNotIn(sig, str(result) + str(self.call("status", "assistant")) + manifest.read_text())
        self.assertEqual(self.call("worker", "rollback", "assistant", success=False)["code"], "owner_enrolled")
        cleared = self.call("owner", "clear", "assistant")
        self.assertFalse(cleared["grant_installed"])
        self.assertEqual(cleared["revision"], created["revision"] + 2)
        self.assertEqual(self.call("worker", "rollback", "assistant")["identity"], created["identity"])

    def test_custom_sender_policy_blocks_rollback_to_an_older_worker(self):
        self.create()
        manifest = manifest_path(self.bindings, "assistant")
        original = read_json(manifest)
        del original["initial_sender_policy_supported"]
        write_json(manifest, original)
        packages, staging = self.upgrade_fixture()
        with packages, staging:
            upgraded = self.call("worker", "upgrade", "assistant")

        config = read_json(self.config)
        write_json(self.config, {**config, "sender_policy": {"mode": "allowlist", "allowlist": ["ef" * 32]}})
        self.call("configure", "assistant", "--config", str(self.config))
        self.call("start", "assistant")
        effects = list(self.model.effects)
        error = self.call("worker", "rollback", "assistant", success=False)
        self.assertEqual(error["code"], "sender_policy_active")
        self.assertEqual(self.model.effects, effects)
        status = self.call("status", "assistant")
        self.assertEqual(status["deployment"]["running_worker"], upgraded["deployment"]["selected_worker"])
        self.assertEqual(status["configuration"]["sender_policy"]["mode"], "allowlist")

        write_json(self.config, {**config, "sender_policy": {"mode": "owner-only", "allowlist": []}})
        self.call("configure", "assistant", "--config", str(self.config))
        self.assertIsNone(self.call("worker", "rollback", "assistant")["deployment"]["selected_worker"])

    def test_selected_senders_survive_restart_and_block_older_policy_workers(self):
        created = self.create()
        manifest = manifest_path(self.bindings, "assistant")
        original = read_json(manifest)
        del original["initial_selected_senders_supported"]
        write_json(manifest, original)
        self.call("start", "assistant")
        settings = read_json(self.config)
        peer = "ef" * 32
        selection = {"mode": "selected", "allowlist": [peer]}
        write_json(self.config, {**settings, "sender_policy": selection})
        configure = ("configure", "assistant", "--config", str(self.config))
        effects = list(self.model.effects)
        self.assertEqual(self.call(*configure, success=False)["code"], "worker_upgrade_required")
        self.assertEqual(self.model.effects, effects)
        packages, staging = self.upgrade_fixture()
        with packages, staging:
            self.call("worker", "upgrade", "assistant")
        self.selection_supported = False
        effects = list(self.model.effects)
        error = self.call(*configure, success=False)
        self.assertEqual(error["code"], "unsupported_runtime")
        self.assertIn("buzz-acp", error["message"])
        self.assertNotIn(peer, str(error))
        self.assertEqual(self.model.effects, effects)
        self.assertNotIn("sender_policy_pending", read_json(manifest))
        self.selection_supported = True
        self.call(*configure)
        write_json(self.config, settings)
        retained = self.call(*configure)
        self.assertEqual(retained["configuration"]["sender_policy"], {"mode": "selected", "allowlist_count": 1})
        restarted = self.call("restart", "assistant")
        self.assertEqual(restarted["identity"], created["identity"])
        expected = {"identity": created["identity"], "desired": "running", "owner": settings["owner"],
                    "sender_policy": selection, "revision": restarted["revision"]}
        self.assertEqual(self.requests[-1], ("desired", expected))
        effects = list(self.model.effects)
        self.selection_supported = False
        self.assertEqual(self.call("restart", "assistant", success=False)["code"], "unsupported_runtime")
        self.selection_supported = True
        self.assertEqual(self.call("worker", "rollback", "assistant", success=False)["code"], "sender_policy_active")
        self.assertEqual(self.model.effects, effects)
        self.assertFalse(self.call("status", "assistant")["deployment"]["worker_rollback_available"])
        human = self.call("status", "assistant", structured=False)
        self.assertIn("selected", human)
        self.assertIn("1 explicit", human)
        self.assertNotIn(peer, human + str(retained) + str(restarted) + str(self.call("status", "assistant")))
        write_json(self.config, {**settings, "sender_policy": {"mode": "selected", "allowlist": []}})
        self.assertEqual(self.call(*configure)["configuration"]["sender_policy"],
                         {"mode": "selected", "allowlist_count": 0})

    def test_selected_switch_verifies_the_candidate_and_rechecks_interrupted_rollback(self):
        policy = {"mode": "selected", "allowlist": []}
        write_json(self.config, {**read_json(self.config), "sender_policy": policy})
        created = self.create()
        self.call("start", "assistant")
        self.assertIsNone(self.selection_payloads[-1])
        packages, staging = self.upgrade_fixture()
        with packages, staging:
            upgraded = self.call("worker", "upgrade", "assistant")
        self.assertEqual(self.selection_payloads[-1], "worker-0")
        self.assertTrue(upgraded["deployment"]["worker_rollback_available"])
        effects = list(self.model.effects)
        rollback = ("worker", "rollback", "assistant")
        self.selection_supported = False
        self.assertEqual(self.call(*rollback, success=False)["code"], "unsupported_runtime")
        self.assertIsNone(self.selection_payloads[-1])
        self.assertEqual(self.model.effects, effects)
        self.assertTrue(self.call("status", "assistant")["runtime_started"])
        self.selection_supported = True
        with patch("buzz_server.account_deployment.Deployment.finish", side_effect=Error("interrupted", "Synthetic")):
            self.assertEqual(self.call(*rollback, success=False)["code"], "interrupted")
        manifest = manifest_path(self.bindings, "assistant")
        record = read_json(manifest)
        del record["initial_selected_senders_supported"]
        write_json(manifest, record)
        self.assertEqual(self.call(*rollback, success=False)["code"], "sender_policy_active")
        self.assertEqual(self.model.effects, effects)
        self.call("stop", "assistant")
        resumed = self.call("start", "assistant")
        self.assertEqual(resumed["identity"], created["identity"])
        self.assertEqual(resumed["deployment"]["running_worker"], upgraded["deployment"]["selected_worker"])
        self.assertEqual(resumed["configuration"]["sender_policy"], {"mode": "selected", "allowlist_count": 0})

    def test_selected_retry_without_the_optional_field_never_broadens_access(self):
        self.create()
        settings = read_json(self.config)
        policy = {"mode": "selected", "allowlist": ["ef" * 32]}
        write_json(self.config, {**settings, "sender_policy": policy})
        configure = ("configure", "assistant", "--config", str(self.config))
        with patch("buzz_server.account_lifecycle.Lifecycle.apply", side_effect=Error("target_report", "Synthetic")):
            self.assertEqual(self.call(*configure, success=False)["code"], "target_report")
        self.assertIsNone(self.call("status", "assistant")["configuration"]["sender_policy"])
        self.assertEqual(self.call("start", "assistant", success=False)["code"], "configuration_incomplete")
        write_json(self.config, settings)
        self.assertEqual(self.call(*configure)["configuration"]["sender_policy"],
                         {"mode": "selected", "allowlist_count": 1})
        self.assertEqual(self.requests[-1][1]["config"]["sender_policy"], policy)

    def test_interrupted_prompt_edit_with_unchanged_selected_senders_requires_retry(self):
        settings = read_json(self.config)
        policy = {"mode": "selected", "allowlist": ["ef" * 32]}
        write_json(self.config, {**settings, "sender_policy": policy})
        original = self.create()
        write_json(self.config, settings)  # Keep the existing policy by omission.
        atomic(self.prompt, b"SYNTHETIC-PRIVATE-REPLACEMENT")
        configure = ("configure", "assistant", "--config", str(self.config))
        with patch.object(Lifecycle, "apply", side_effect=Error("target_report", "Synthetic interrupted apply")):
            self.assertEqual(self.call(*configure, success=False)["code"], "target_report")
        pending = self.call("status", "assistant")
        self.assertGreater(pending["revision"], self.target_doc["revision"])
        self.assertIsNone(pending["configuration"]["sender_policy"])
        self.assertIn("buzz-server configure assistant", self.call("status", "assistant", structured=False))
        self.run.reset_mock()
        for command in (("start", "assistant"), ("restart", "assistant"), ("worker", "upgrade", "assistant")):
            self.assertEqual(self.call(*command, success=False)["code"], "configuration_incomplete")
        self.run.assert_not_called()
        self.call(*configure)
        started = self.call("start", "assistant")
        self.assertEqual(started["identity"], original["identity"])
        self.assertEqual(started["configuration"]["sender_policy"], {"mode": "selected", "allowlist_count": 1})
        self.assertEqual(self.requests[-1][1]["sender_policy"], policy)
        self.assertEqual(self.requests[-1][1]["revision"], self.target_doc["revision"])

    def test_interrupted_bridge_change_reports_unconfirmed_options_until_retry(self):
        self.create()
        write_json(self.config, {**read_json(self.config), "session_policy": "thread", "memory_enabled": False})
        args = ("configure", "assistant", "--config", str(self.config))
        with patch("buzz_server.account_lifecycle.Lifecycle.apply",
                   side_effect=Error("target_report", "Synthetic interrupted apply")):
            self.assertEqual(self.call(*args, success=False)["code"], "target_report")
        pending = self.call("status", "assistant")["configuration"]
        for key in ("session_policy", "memory_enabled", "sender_policy"):
            self.assertIsNone(pending[key])
        self.assertEqual(self.call("start", "assistant", success=False)["code"], "configuration_incomplete")
        confirmed = self.call(*args)["configuration"]
        self.assertEqual(confirmed["session_policy"], "thread")
        self.assertIs(confirmed["memory_enabled"], False)
        self.assertEqual(confirmed["sender_policy"]["mode"], "owner-only")

    def test_interrupted_sender_policy_change_blocks_start_until_retry(self):
        self.create()
        self.call("start", "assistant")
        config = read_json(self.config)
        write_json(self.config, {**config, "sender_policy": {"mode": "allowlist", "allowlist": ["ef" * 32]}})
        with patch("buzz_server.account_lifecycle.Lifecycle.apply",
                   side_effect=Error("target_report", "Synthetic interrupted apply")):
            error = self.call("configure", "assistant", "--config", str(self.config), success=False)
        self.assertEqual(error["code"], "target_report")
        status = self.call("status", "assistant")
        self.assertEqual(status["service_state"], "inactive")
        self.assertIsNone(status["configuration"]["sender_policy"])
        # An expired profile grant may have prevented the target apply.
        # Repair must be possible without bypassing the pending policy.
        self.assertFalse(self.call("owner", "clear", "assistant")["grant_installed"])
        self.assertIsNone(self.call("status", "assistant")["configuration"]["sender_policy"])
        self.run.reset_mock()
        for command in (("start", "assistant"), ("worker", "upgrade", "assistant"), ("prompt", "clear", "assistant")):
            with self.subTest(command=command):
                self.assertEqual(self.call(*command, success=False)["code"], "configuration_incomplete")
        self.run.assert_not_called()

        self.call("configure", "assistant", "--config", str(self.config))
        started = self.call("start", "assistant")
        self.assertTrue(started["runtime_started"])
        self.assertEqual(started["configuration"]["sender_policy"]["mode"], "allowlist")

    def test_diagnostics_are_advisory_bounded_and_mark_old_replies(self):
        self.create()
        before = self.call("status", "assistant")
        self.assertEqual(before["diagnostics"]["worker"]["outcome"], "unknown")
        self.assertEqual(self.call("diagnostics", "confirm-reply", "assistant", success=False)["code"], "reply_unrecorded")
        self.call("start", "assistant")
        self.model.overrides["InvocationID"] = "ab" * 16
        now = int(time.time())
        self.startup_status = f"buzz-server:observations-v1|ready:{now}|connected:{now}|failed:{now}".encode()
        status = self.call("status", "assistant")
        self.assertTrue(status["runtime_started"])
        self.assertEqual(status["diagnostics"]["harness"], {"outcome": "failed", "observed_at": now, "stale": False})
        self.assertIn("Check the harness and provider setup", self.call("status", "assistant", structured=False))
        confirmed = self.call("diagnostics", "confirm-reply", "assistant")
        self.assertEqual(confirmed["diagnostics"]["reply"]["outcome"], "operator_confirmed")
        self.assertFalse(confirmed["diagnostics"]["reply"]["stale"])
        self.assertFalse(confirmed["buzz_response_verified"])
        self.model.overrides["InvocationID"] = "cd" * 16
        self.startup_status = b"SYNTHETIC-PRIVATE-RAW-OUTPUT"
        stale = self.call("status", "assistant")
        self.assertTrue(stale["diagnostics"]["reply"]["stale"])
        self.assertEqual(stale["diagnostics"]["relay"]["outcome"], "unknown")

    def test_interrupted_switch_retries_without_fetching_and_requires_stopped_manager(self):
        self.create()
        self.call("start", "assistant")
        packages, staging = self.upgrade_fixture()
        with packages, staging as fetch:
            self.model.fail = "reload"
            self.call("worker", "upgrade", "assistant", success=False)
            self.assertEqual(self.call("status", "assistant", success=False)["code"], "deployment_incomplete")
            self.model.fail = None
            self.model.overrides["ControlGroup"] = "/synthetic"
            with patch("buzz_server.account_supervisor.cgroup_empty", return_value=False):
                self.assertEqual(self.call("worker", "upgrade", "assistant", success=False)["code"], "stop_unverified")
            self.model.overrides.clear()
            finished = self.call("worker", "upgrade", "assistant")
            fetch.assert_called_once()
        self.assertTrue(finished["runtime_started"])
        self.assertEqual(self.model.effects.count("replace"), 1)

    def test_interrupted_prompt_activation_requires_matching_bytes(self):
        self.create()
        packages, staging = self.upgrade_fixture()
        with packages, staging:
            self.call("worker", "upgrade", "assistant")
        self.call("start", "assistant")
        original = self.prompt.read_bytes()
        command = ("prompt", "activate", "assistant", "--file", str(self.prompt))
        self.model.fail = "reload"
        self.call(*command, success=False)
        self.model.fail = None
        effects = self.model.effects[:]
        atomic(self.prompt, b"SYNTHETIC-PRIVATE-EDITED")
        error = self.call(*command, success=False)
        self.assertEqual(error["code"], "deployment_incomplete")
        self.assertIn("stop assistant", error["message"])
        self.assertEqual(self.model.effects, effects)
        self.assertFalse(self.model.active)
        atomic(self.prompt, original)
        finished = self.call(*command)
        self.assertTrue(finished["runtime_started"])
        self.assertIsNotNone(finished["deployment"]["prompt_revision"])
        self.assertEqual(self.model.effects.count("replace"), 2)

    def test_interrupted_worker_upgrade_refuses_different_cli_payload(self):
        self.create()
        packages, staging = self.upgrade_fixture()
        with packages, staging as fetch:
            self.model.fail = "replace"
            self.call("worker", "upgrade", "assistant", success=False)
            self.model.fail = None
            effects = self.model.effects[:]
            with patch("buzz_server.account_deployment.__version__", "2.0.0"):
                error = self.call("worker", "upgrade", "assistant", success=False)
            self.assertEqual(error["code"], "deployment_incomplete")
            self.assertEqual(self.model.effects, effects)
            self.call("worker", "upgrade", "assistant")
            fetch.assert_called_once()

    def test_explicit_stop_cancels_an_unpublished_switch(self):
        self.create()
        self.call("start", "assistant")
        unit = self.model.files[self.model.unit_path]
        packages, staging = self.upgrade_fixture()
        with packages, staging:
            self.model.fail = "replace"
            self.call("worker", "upgrade", "assistant", success=False)
        self.model.fail = None
        stopped = self.call("stop", "assistant")
        self.assertFalse(self.model.active)
        self.assertFalse(self.model.enabled)
        self.assertEqual(self.model.files, {self.model.unit_path: unit})
        self.assertIsNone(stopped["deployment"]["selected_worker"])

    def test_json_on_terminal_never_validates_and_sudo_failure_stays_structured(self):
        with patch("sys.stdin.isatty", return_value=True), \
             patch("sys.stdout.isatty", return_value=True), \
             patch("sys.stderr.isatty", return_value=True):
            self.create()
            self.assertNotIn(["/usr/bin/sudo", "--validate"],
                             [call.args[0] for call in self.run.call_args_list])
            self.run.reset_mock()
            original = self.system_run
            def denied(argv, **kwargs):
                if argv[0] == "/usr/bin/sudo":
                    self.assertEqual(argv[1], "--non-interactive")
                    return SimpleNamespace(returncode=1, stdout=b"")
                return original(argv, **kwargs)
            self.run.side_effect = denied
            error = self.call("start", "assistant", success=False)
        self.assertEqual(error["code"], "account_command_failed")
        self.assertFalse(self.model.active)

    def test_inference_checks_stopped_state_after_authentication(self):
        self.create()
        self.requests.clear()
        self.run.reset_mock()

        def started_while_waiting(argv, **kwargs):
            if argv == ["/usr/bin/sudo", "--validate"]:
                self.model.active = True
            return self.system_run(argv, **kwargs)

        self.run.side_effect = started_while_waiting
        with patch("sys.stdin.isatty", return_value=True):
            self.call("inference", "configure", "assistant", structured=False, success=False)
        self.assertEqual(self.run.call_args_list[0].args[0], ["/usr/bin/sudo", "--validate"])
        self.assertFalse(self.requests)

    def test_guided_dedicated_create_collects_without_mutation_lock_and_paths(self):
        answers = ["", "", "", "nsec1secret", OPERATOR_NPUB[:-1] + "q", OPERATOR_NPUB, "wss://relay.example.test", "SYNTHETIC-PRIVATE-PROMPT", "yes"]
        prompts = []
        def answer(prompt):
            self.assertFalse((self.store.root / ".lock").exists())
            self.assertFalse(self.bindings.path("assistant").exists())
            prompts.append(prompt)
            return answers.pop(0)
        with patch("builtins.input", side_effect=answer), patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True), patch("sys.stderr.isatty", return_value=True):
            output = self.call("create", "assistant", "--account", "fixture", "--harness", "goose", structured=False)
        self.assertIn("Buzz identity", output)
        self.assertIn("cd" * 32, output.splitlines())
        self.assertIn("created and left stopped", output)
        self.assertIn("inference configure assistant", output)
        self.assertEqual(prompts[3:6], [prompts[3]] * 3)
        self.assertIn("hidden", prompts[3])
        self.assertNotIn("nsec1secret", output)
        applied = next(r for op, r in self.requests if op == "apply")
        self.assertEqual(applied["config"]["owner"], cli.operator_public_key("ab" * 32))
        self.assertEqual(applied["prompt"], "SYNTHETIC-PRIVATE-PROMPT")
        self.assertTrue(applied["config"]["harness"]["command"].startswith("/home/fixture/"))
        self.assertFalse(answers)
        self.acquire.assert_not_called()

    def test_default_dedicated_pi_is_verified_before_questions_and_never_silently_substituted(self):
        with (patch("sys.stdin.isatty", return_value=True),
              patch.object(cli.pi, "preflight", side_effect=Error("prerequisite_missing", "Pi unavailable")),
              patch("builtins.input") as ask):
            self.call("create", "assistant", "--account", "fixture", structured=False, success=False)
            ask.assert_not_called()
            self.assertFalse(self.bindings.path("assistant").exists())
        report = {"pi": "1.10.0", "pi_acp": "0.0.36", "node": "24.24.0"}
        with (patch("sys.stdin.isatty", return_value=True), patch.object(cli.pi, "preflight", return_value=report),
              patch("buzz_server.runtime.node_version"), patch("buzz_server.runtime.check_system_tool"),
              patch("builtins.input", side_effect=["", "", "", OPERATOR_NPUB, "wss://relay.example.test", "Test instructions", "yes"])):
            output = self.call("create", "assistant", "--account", "fixture", structured=False)
        self.assertIn("Pi 1.10.0", output)
        self.assertIn(cli.pi.WARNING, " ".join(output.split()))
        self.assertEqual(self.call("status", "assistant")["configuration"]["harness"], "pi")

    def test_implicit_goose_retry_keeps_original_harness(self):
        self.bindings.reserve("assistant", "fixture")
        write_json(manifest_path(self.bindings, "assistant"), {"version": 1, "id": "assistant", "phase": "creating",
                   "identity": None, "revision": 1, "desired": "stopped"})
        with (patch("sys.stdin.isatty", return_value=True), patch.object(cli.pi, "preflight") as preflight,
              patch("builtins.input", side_effect=["", "", "", OPERATOR_NPUB, "wss://relay.example.test", "Test instructions", "yes"])):
            self.call("create", "assistant", "--account", "fixture", structured=False)
        preflight.assert_not_called()
        self.assertEqual(self.call("status", "assistant")["configuration"]["harness"], "goose")

    def test_login_reminders_are_explicit_private_and_preserve_other_entries(self):
        self.create()
        path = self.store.root / "login-deadlines.json"
        self.run.reset_mock()
        write_json(path, {"other": "2027-01-08T23:59:59Z"})
        command = ("inference", "remind", "assistant")
        with patch.object(release, "before_command", side_effect=AssertionError("no update offer")):
            self.assertIn("2027-01-08 00:00 UTC", self.call(*command, "2027-01-08", structured=False))
            self.assertEqual(read_json(path)["assistant"], "2027-01-08T00:00:00Z")
            saved = self.call(*command, "2027-01-08T09:00:00Z")
            self.assertEqual(saved["login_deadline"], 1799398800)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(self.call(*command, "2027-02-30", success=False)["code"], "usage")
            self.assertIsNone(self.call(*command, "--clear")["login_deadline"])
            self.assertEqual(read_json(path), {"other": "2027-01-08T23:59:59Z"})
            atomic(path, b"SYNTHETIC-PRIVATE")
            self.assertEqual(self.call(*command, "--clear", success=False)["code"], "unsafe_state")
            self.assertEqual(path.read_bytes(), b"SYNTHETIC-PRIVATE")
        self.run.assert_not_called()

    def test_cancel_at_operator_key_leaves_no_agent_state(self):
        with patch("builtins.input", side_effect=["", "", "", "wrong", EOFError]), patch("sys.stdin.isatty", return_value=True):
            self.call("create", "assistant", "--account", "fixture", "--harness", "goose", structured=False, success=False)
        self.assertFalse(self.bindings.path("assistant").exists())
        self.run.assert_not_called()

    def test_account_remap_at_reservation_refuses_without_writing_binding(self):
        # Change NSS after the CLI rechecks selection but before reserve resolves it.
        def remap(kind):
            self.entry.pw_uid += 1

        with patch.object(cli, "check_harness", side_effect=remap):
            error = self.call("create", "assistant", "--account", "fixture", "--config", str(self.config),
                              success=False)
        self.assertEqual(error["code"], "account_binding")
        self.assertFalse(self.bindings.path("assistant").exists())
        self.run.assert_not_called()

    def test_guided_account_remap_before_commit_refuses_without_subprocess(self):
        answers = iter(["", "", "", "ab" * 32, "wss://relay.example.test", "prompt", "yes"])
        def answer(_):
            value = next(answers)
            if value == "yes":
                self.entry.pw_uid += 1
            return value
        with patch("builtins.input", side_effect=answer), patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True), patch("sys.stderr.isatty", return_value=True):
            self.call("create", "assistant", "--account", "fixture", "--harness", "goose", structured=False, success=False)
        self.run.assert_not_called()
        self.assertFalse(self.bindings.path("assistant").exists())

    def test_first_operator_lifecycle_and_retention_from_installed_cli(self):
        archive = self.store.root.parent / "app.pyz"
        prefix = self.store.root.parent / "prefix"
        release.build(Path(__file__).resolve().parents[1], archive, "1.0.0")
        release.install(archive, prefix, self.store.root, self.units)
        with patch("buzz_server.release.location", return_value=prefix), patch("buzz_server.release.before_command"):
            created = self.create()
            self.assertEqual(self.call("list")["agents"][0]["identity"], created["identity"])
            started = self.call("start", "assistant")
            self.assertEqual(started["service_state"], "active")
            self.assertIs(started["runtime_started"], True)
            self.assertEqual(started["startup"]["profile"], "confirmed")
            self.assertIs(started["buzz_response_verified"], False)
            self.assertIn("buzz-server check assistant", self.call("start", "assistant", structured=False))
            self.assertEqual(self.call("status", "assistant")["identity"], created["identity"])
            with self.assertRaises(Error) as failure:
                release.uninstall(prefix)
            self.assertEqual(failure.exception.code, "dedicated_attached")
            self.assertTrue(self.model.active)
            self.assertTrue((prefix / "bin/buzz-server").exists())
            configured = self.call("configure", "assistant", "--config", str(self.config))
            self.assertEqual(configured["identity"], created["identity"])
            self.assertEqual(configured["revision"], 2)
            self.call("stop", "assistant")
            with patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True), patch("sys.stderr.isatty", return_value=True):
                result = self.call("inference", "configure", "assistant", structured=False)
                self.assertIn("If you cancelled, rerun", result)
                self.assertIn("Provider access and Buzz replies remain unverified", result)
            self.call("delete", "assistant")
            self.assertEqual(self.private_state, b"SYNTHETIC-PRIVATE-STATE")
            self.assertTrue(self.bindings.path("assistant").exists())
        release.uninstall(prefix)
        self.assertFalse((prefix / "bin/buzz-server").exists())

    def test_dedicated_start_refusal_uses_only_safe_stage(self):
        self.create()
        self.model.overrides.update(ActiveState="failed", SubState="failed", MainPID="0",
                                    Result="exit-code", ExecMainCode="1", ExecMainStatus="79")
        self.startup_status = b"rejected: SYNTHETIC-PRIVATE-RESPONSE\n"
        error = self.call("start", "assistant", success=False)
        self.assertEqual(error["code"], "profile_refused")
        self.assertIn("Automatic retries ended", error["message"])
        status = self.call("status", "assistant", structured=False)
        self.assertIn("Profile publication unconfirmed", status)
        self.assertIn("Local runtime readiness unobserved", status)
        self.assertNotIn("SYNTHETIC-PRIVATE-RESPONSE", status)

    def test_dedicated_status_separates_profile_from_pending_runtime(self):
        self.create()
        self.assertIn("stopped by request", self.call("status", "assistant", structured=False))
        self.assertIn("Profile publication unobserved", self.call("status", "assistant", "--verbose", structured=False))
        self.model.overrides.update(ActiveState="activating", SubState="start", MainPID="23")
        self.startup_status = b"buzz-server:local_runtime\n"
        pending = self.call("status", "assistant")
        self.assertEqual(pending["startup"], {"profile": "confirmed", "local_runtime": "unobserved",
                                              "failure_stage": None, "retry": "waiting"})
        self.assertFalse(pending["runtime_started"])

    def test_incomplete_and_corrupt_bindings_block_uninstall_before_services(self):
        from buzz_server.account_lifecycle import require_detached
        self.bindings.reserve("assistant", "fixture")
        for doc in (None, {"version": True}, {"phase": "deleted"}):
            if doc is not None:
                write_json(manifest_path(self.bindings, "assistant"), doc)
            with self.store.lock(), self.assertRaises(Error) as failure:
                require_detached(self.store)
            self.assertEqual(failure.exception.code, "dedicated_attached")
        self.run.assert_not_called()

    def test_target_report_cannot_select_privileged_operation_or_fake_ack(self):
        self.create()
        self.model.effects.clear()
        original = self.system_run
        for response in ({"applied": 1}, {"applied": True, "unit": "sshd.service", "operation": "start"},
                         b'{"applied":false,"applied":true}'):
            def forged(argv, **kwargs):
                result = original(argv, **kwargs)
                if argv[0] == "/usr/bin/sudo" and argv[1:2] == ["--non-interactive"] and argv[2].startswith("--user="):
                    result.stdout = response if isinstance(response, bytes) else json.dumps(response).encode()
                return result
            self.run.side_effect = forged
            self.assertEqual(self.call("start", "assistant", success=False)["code"], "target_report")
            self.assertEqual(self.model.effects, [])
            self.assertFalse(self.model.active)

    def test_dedicated_doctor_needs_no_operator_user_manager_or_sudo(self):
        out, err = io.StringIO(), io.StringIO()

        def system_version(*args, **kwargs):
            if terminal_run:
                self.assertIn("Checking the dedicated account layout", err.getvalue())
                self.assertIn("Checking the systemd system manager", err.getvalue())
            return SimpleNamespace(returncode=0, stdout=b"fixture-systemd\n")

        terminal_run = False
        with (patch("buzz_server.account_process.run", side_effect=system_version) as query,
              patch("buzz_server.cli.Systemd.check", side_effect=AssertionError("user manager must not be checked")),
              patch("buzz_server.release.before_command") as update_offer,
              patch("buzz_server.dependencies.interactive", return_value=True)):
            result = self.call("doctor", "--account", "fixture")
            terminal_run = True
            argv = ["--state-dir", str(self.store.root), "--unit-dir", str(self.units), "doctor", "--account", "fixture"]
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(cli.main(argv), 0)
        plain = out.getvalue()
        update_offer.assert_not_called()
        self.assertIn("Dedicated-account preflight passed for fixture", plain)
        self.assertIn("Account layout and system manager reachability verified", plain)
        self.assertIn("Runtime tools were not checked", plain)
        self.assertIn("relay access and Buzz replies were not checked", plain)
        self.assertIn("buzz-server create AGENT --account fixture", plain)
        self.assertEqual(query.call_args.args[0], ["/usr/bin/systemctl", "--system", "show", "--property=Version", "--value"])
        self.assertIs(result["buzz_response_verified"], False)
        self.run.assert_not_called()

    def test_pi_preflight_is_explicit_and_keeps_credentials_private(self):
        from buzz_server import pi_tools
        checks = ("doctor", "--account", "fixture", "--harness", "pi")
        with (patch("buzz_server.account_process.run", return_value=SimpleNamespace(returncode=0, stdout=b"systemd")),
              patch.object(pi_tools, "present", side_effect=lambda path: path.parent == pi_tools.BIN),
              patch.object(pi_tools, "unverified_link", return_value=False),
              patch.object(cli.pi, "package_version", side_effect=lambda *args: args[-1]),
              patch("buzz_server.runtime.node_version", return_value=(24, 10, 0)),
              patch("buzz_server.release.before_command") as offer):
            data = self.call(*checks)
            self.assertEqual(data["pi"]["node"], "24.10.0")
            self.assertFalse(data["credentials_checked"])
            self.assertFalse(data["buzz_response_verified"])
            self.assertFalse(data["pi"]["account_access_checked"])
            self.assertEqual(data["pi"]["tool_permissions"]["approval"], "unattended")
            self.assertIsNone(data["pi"]["tool_permissions"]["active_tools"])
            plain = self.call(*checks, structured=False)
            self.assertIn("Pi 1.10.0, pi-acp 0.0.36, Node.js 24.10.0", plain)
            self.assertIn("without asking", plain)
            self.assertIn("buzz-server doctor --account fixture --harness pi --check-access", plain)
            self.assertIn("buzz-server setup --account fixture", plain)
            offer.assert_not_called()
        self.run.assert_not_called()
        self.assertEqual(self.call("doctor", "--harness", "pi", success=False)["code"], "usage")

    def test_retired_management_unit_warning_is_read_only_and_plain_text_only(self):
        self.create()
        self.units.mkdir(exist_ok=True)
        old = self.units / "buzz-remote-agents.service"
        old.write_bytes(b"fixture")
        with patch("buzz_server.account_process.run", return_value=SimpleNamespace(returncode=0, stdout=b"systemd")):
            for command in (["status", "assistant"], ["doctor", "--account", "fixture"]):
                self.call(*command)  # JSON success must keep stderr empty.
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    self.assertEqual(cli.main(["--state-dir", str(self.store.root), "--unit-dir", str(self.units),
                                               *command]), 0)
                self.assertIn(old.name, err.getvalue())
                self.assertIn("desktop.md#already-upgraded", err.getvalue())
        self.assertEqual(old.read_bytes(), b"fixture")

    def test_dedicated_doctor_plain_failure_preserves_guidance(self):
        out, err = io.StringIO(), io.StringIO()
        argv = ["--state-dir", str(self.store.root), "--unit-dir", str(self.units), "doctor", "--account", "fixture"]
        with (contextlib.redirect_stdout(out), contextlib.redirect_stderr(err),
              patch("buzz_server.account_process.run", return_value=SimpleNamespace(returncode=1, stdout=b""))):
            self.assertEqual(cli.main(argv), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("Dedicated-account preflight failed [supervisor_unavailable]", err.getvalue())
        self.assertIn("inspect systemctl --system locally", err.getvalue())
        self.assertIn("relay access and Buzz replies were not checked", err.getvalue())

    def test_dedicated_doctor_explains_home_prerequisite_without_repair(self):
        original = Path.lstat
        for path, mode, uid, expected in (
            (self.entry.pw_dir, stat.S_IFDIR | 0o750, self.entry.pw_uid, "has mode 0750; required mode is 0700"),
            (self.entry.pw_dir, stat.S_IFDIR | 0o700, 0, "must be owned by fixture"),
            (self.entry.pw_dir, stat.S_IFLNK | 0o777, self.entry.pw_uid, "real directory"),
            ("/home", stat.S_IFDIR | 0o775, 0, "not writable by group or others"),
        ):
            def layout(candidate):
                if candidate == Path(path):
                    return SimpleNamespace(st_mode=mode, st_uid=uid)
                return original(candidate)

            with self.subTest(path=path, mode=mode, uid=uid), patch("buzz_server.accounts.Path.lstat", layout):
                result = self.call("doctor", "--account", "fixture", success=False)
                assert isinstance(result, dict)
                self.assertEqual(result["code"], "account_binding")
                self.assertIn(expected, result["message"])
                self.assertIn("administrator", result["message"])
                self.assertIn(path, result["message"])
                if stat.S_IMODE(mode) == 0o750:
                    self.assertIn("chmod 0700 -- /home/fixture", result["message"])
                else:
                    self.assertNotIn("chmod", result["message"])
                self.assertNotIn("binding", result["message"])
                self.assertFalse(self.bindings.path("assistant").exists())
        self.run.assert_not_called()

    def test_uninstall_checks_dedicated_inventory_under_both_exclusive_locks(self):
        from buzz_server.account_lifecycle import require_detached
        archive = self.store.root.parent / "app.pyz"
        prefix = self.store.root.parent / "prefix"
        release.build(Path(__file__).resolve().parents[1], archive, "1.0.0")
        release.install(archive, prefix, self.store.root, self.units)
        self.bindings.reserve("assistant", "fixture")
        def check(store):
            for path, kind in ((prefix / ".release.lock", fcntl.LOCK_SH), (store.root / ".lock", fcntl.LOCK_EX)):
                with path.open("rb") as probe:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(probe.fileno(), kind | fcntl.LOCK_NB)
            return require_detached(store)
        with patch("buzz_server.account_lifecycle.require_detached", side_effect=check) as checked:
            with self.assertRaises(Error) as failure:
                release.uninstall(prefix)
            self.assertEqual(failure.exception.code, "dedicated_attached")
            checked.assert_called_once()
        self.assertTrue((prefix / "bin/buzz-server").exists())
        self.run.assert_not_called()

    def test_corrupt_private_tool_is_not_redownloaded_or_sent_to_target(self):
        atomic(self.store.root / "tools/bin/goose", b"wrong size")
        (self.store.root / "tools/bin/goose").chmod(0o700)
        self.call("create", "assistant", "--account", "fixture", "--config", str(self.config), success=False)
        self.acquire.assert_not_called()
        self.run.assert_not_called()

    def test_missing_tool_acquisition_keeps_json_stdout_stderr_contract(self):
        (self.store.root / "tools/bin/goose").unlink()
        def acquire(package, directory):
            for name, _ in package["members"].values():
                (directory / name).write_bytes(name.encode())
        self.acquire.side_effect = acquire
        created = self.create()
        self.assertEqual(created["tools_acquired"], ["goose"])
        self.acquire.assert_called_once()

    def test_guided_collision_at_commit_refuses_without_target_or_root_effect(self):
        answers = iter(["", "", "", "ab" * 32, "wss://relay.example.test", "prompt", "yes"])
        def answer(_):
            value = next(answers)
            if value == "yes":
                self.bindings.reserve("assistant", "fixture")
                write_json(manifest_path(self.bindings, "assistant"), {
                    "version": 1, "id": "assistant", "phase": "ready", "identity": "ef" * 32,
                    "revision": 1, "desired": "stopped"})
            return value
        with patch("builtins.input", side_effect=answer), patch("sys.stdin.isatty", return_value=True):
            self.call("create", "assistant", "--account", "fixture", "--harness", "goose", structured=False, success=False)
        self.run.assert_not_called()
        self.assertEqual(read_json(manifest_path(self.bindings, "assistant"))["identity"], "ef" * 32)

    def test_interrupted_create_retries_owned_stage_without_redownload(self):
        original = self.system_run
        def fail_publish(argv, **kwargs):
            if argv[:4] == ["/usr/bin/sudo", "--non-interactive", "--", "/usr/bin/ln"]:
                raise OSError("synthetic interrupted publication")
            return original(argv, **kwargs)
        self.run.side_effect = fail_publish
        self.call("create", "assistant", "--account", "fixture", "--config", str(self.config), success=False)
        self.assertIn(self.model.stage_path, self.model.files)
        self.assertNotIn(self.model.unit_path, self.model.files)
        self.run.side_effect = original
        created = self.create()
        self.assertEqual(created["identity"], "cd" * 32)
        self.assertEqual(set(self.model.files), {self.model.unit_path})
        self.acquire.assert_not_called()

    def test_fresh_create_reuses_attempt_after_target_interruption(self):
        with patch("buzz_server.account_lifecycle.Lifecycle.apply",
                   side_effect=Error("target_report", "Synthetic interrupted apply")):
            self.call("create", "assistant", "--account", "fixture", "--config", str(self.config), success=False)
        manifest = manifest_path(self.bindings, "assistant")
        attempt = read_json(manifest)["creation_id"]
        self.assertRegex(attempt, "^[a-f0-9]{32}$")
        self.create()
        self.assertEqual(self.requests[-1][1]["creation_id"], attempt)
        self.assertNotIn("creation_id", read_json(manifest))
        marker = hashlib.sha256((attempt + ":" + self.target_doc["identity"]).encode()).digest()
        self.assertEqual(read_json(manifest)["goose_creation"], hashlib.sha256(marker).hexdigest())

    def test_explicit_restore_never_creates_local_goose_proof(self):
        self.call("create", "assistant", "--account", "fixture", "--config", str(self.config),
                  "--expect-identity", "cd" * 32)
        manifest = manifest_path(self.bindings, "assistant")
        self.assertNotIn("goose_creation", read_json(manifest))
        write_json(manifest, {**read_json(manifest), "goose_creation": "invalid"})
        self.assertEqual(self.call("status", "assistant", success=False)["code"], "unsafe_state")

    def lose_apply_reply(self):
        target = Lifecycle.target

        def lose_reply(lifecycle, operation, *args, **kwargs):
            result = target(lifecycle, operation, *args, **kwargs)
            if operation == "apply":
                raise Error("target_report", "Synthetic lost reply after applying the definition")
            return result

        return patch.object(Lifecycle, "target", lose_reply)

    def test_wrong_expected_identity_preserves_interrupted_fresh_attempt(self):
        create = ("create", "assistant", "--account", "fixture", "--config", str(self.config))
        with self.lose_apply_reply():
            self.assertEqual(self.call(*create, success=False)["code"], "target_report")
        manifest = manifest_path(self.bindings, "assistant")
        before = manifest.read_bytes()
        attempt = read_json(manifest)["creation_id"]
        self.assertIsNone(read_json(manifest)["identity"])
        original = self.target_doc["identity"]
        wrong = self.call(*create, "--expect-identity", "ef" * 32, success=False)
        self.assertEqual(wrong["code"], "target_report")
        self.assertEqual(manifest.read_bytes(), before)
        self.assertEqual(self.create()["identity"], original)
        self.assertEqual(self.requests[-1][1]["creation_id"], attempt)
        self.assertNotIn("creation_id", read_json(manifest))

    def check_selected_create_retry(self, *restore):
        create = ("create", "assistant", "--account", "fixture", "--config", str(self.config))
        settings = read_json(self.config)
        policy = {"mode": "selected", "allowlist": ["ef" * 32]}
        write_json(self.config, {**settings, "sender_policy": policy})
        with self.lose_apply_reply():
            self.assertEqual(self.call(*create, *restore, success=False)["code"], "target_report")
        manifest = manifest_path(self.bindings, "assistant")
        pending = read_json(manifest)
        self.assertEqual(pending["phase"], "creating")
        self.assertEqual(pending["sender_policy"], policy)
        self.assertEqual(pending["selected_owner"], settings["owner"])
        self.assertNotIn(b"SYNTHETIC-PRIVATE", manifest.read_bytes())
        for change in ({"owner": "de" * 32}, {"sender_policy": {"mode": "owner-only", "allowlist": []}}):
            write_json(self.config, {**settings, **change})
            self.assertEqual(self.call(*create, *restore, success=False)["code"], "configuration_incomplete")
            self.assertEqual(read_json(manifest), pending)
        with self.assertRaisesRegex(Error, "original --config"):
            cli.guided_harness(SimpleNamespace(id="assistant", harness=None), self.bindings)
        write_json(self.config, settings)
        if restore:
            self.assertEqual(pending["identity"], "cd" * 32)
            self.assertNotIn("creation_id", pending)
            self.assertEqual(self.call(*create, success=False)["code"], "identity_mismatch")
        else:
            self.assertIsNone(pending["identity"])
            self.assertEqual(pending["creation_id"], self.requests[-1][1]["creation_id"])
        created = self.call(*create, *restore)
        self.assertEqual(created["identity"], "cd" * 32)
        self.assertEqual(created["configuration"]["sender_policy"], {"mode": "selected", "allowlist_count": 1})
        self.assertEqual(self.requests[-1][1]["config"]["sender_policy"], policy)
        self.assertNotIn(policy["allowlist"][0], str(created))
        self.assertNotIn("creation_id", read_json(manifest))

    def test_fresh_create_retains_selection_after_lost_apply_reply(self):
        self.check_selected_create_retry()

    def test_restore_retains_selection_after_lost_apply_reply(self):
        self.check_selected_create_retry("--expect-identity", "cd" * 32)

    def test_interrupted_conversion_preserves_selection_and_fresh_witness(self):
        create = ("create", "assistant", "--account", "fixture", "--config", str(self.config))
        manifest = manifest_path(self.bindings, "assistant")
        settings = read_json(self.config)
        policy = {"mode": "selected", "allowlist": []}
        with self.lose_apply_reply():
            self.assertEqual(self.call(*create, success=False)["code"], "target_report")
            attempt = read_json(manifest)["creation_id"]
            write_json(self.config, {**settings, "sender_policy": policy})
            error = self.call(*create, "--expect-identity", self.target_doc["identity"], success=False)
            self.assertEqual(error["code"], "target_report")
        self.assertNotIn("creation_id", self.requests[-1][1])
        pending = read_json(manifest)
        self.assertIsNone(pending["identity"])
        self.assertEqual(pending["creation_id"], attempt)
        write_json(self.config, settings)
        self.assertEqual(self.create()["configuration"]["sender_policy"], {"mode": "selected", "allowlist_count": 0})
        self.assertEqual(self.requests[-1][1]["creation_id"], attempt)

    def check_disabled_before_commit_and_retry(self, *restore):
        create = ("create", "assistant", "--account", "fixture", "--config", str(self.config), *restore)
        install = AccountSystemd.install

        def enabled_at_commit(supervisor):
            install(supervisor)
            self.model.enabled = True

        with patch.object(AccountSystemd, "install", enabled_at_commit):
            self.assertEqual(self.call(*create, success=False)["code"], "stop_unverified")
        manifest = manifest_path(self.bindings, "assistant")
        pending = read_json(manifest)
        self.assertEqual(pending["phase"], "creating")
        self.assertEqual(pending["identity"], "cd" * 32)
        self.assertEqual("creation_id" in pending, not restore)
        self.requests.clear()
        self.model.effects.clear()
        for active, enabled in ((True, False), (False, True)):
            self.model.active, self.model.enabled = active, enabled
            self.assertEqual(self.call(*create, success=False)["code"], "stop_unverified")
            self.assertFalse(self.requests or self.model.effects)
            self.assertEqual(read_json(manifest), pending)
        self.model.active = self.model.enabled = False
        self.assertEqual(self.call(*create)["service_state"], "inactive")

    def test_fresh_create_proves_disabled_before_commit_and_before_retry(self):
        self.check_disabled_before_commit_and_retry()

    def test_restore_proves_disabled_before_commit_and_before_retry(self):
        self.check_disabled_before_commit_and_retry("--expect-identity", "cd" * 32)

    def test_interrupted_restore_refuses_different_expected_identity(self):
        create = ("create", "assistant", "--account", "fixture", "--config", str(self.config), "--expect-identity")
        identity = "cd" * 32
        with patch("buzz_server.account_lifecycle.Lifecycle.apply",
                   side_effect=Error("target_report", "Synthetic interrupted apply")):
            self.assertEqual(self.call(*create, identity, success=False)["code"], "target_report")
        manifest = manifest_path(self.bindings, "assistant")
        interrupted = read_json(manifest)
        self.assertEqual(interrupted["phase"], "creating")
        self.assertEqual(interrupted["identity"], identity)
        self.run.reset_mock()
        self.assertEqual(self.call(*create, "ef" * 32, success=False)["code"], "identity_mismatch")
        self.assertEqual(self.call(*create[:-1], success=False)["code"], "identity_mismatch")
        self.assertEqual(read_json(manifest), interrupted)
        self.run.assert_not_called()

        restored = self.call(*create, identity)
        self.assertEqual(restored["identity"], identity)
        self.assertEqual(restored["service_state"], "inactive")


if __name__ == "__main__":
    unittest.main()
